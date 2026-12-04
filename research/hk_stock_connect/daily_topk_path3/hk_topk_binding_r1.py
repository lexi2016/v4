from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MANIFEST_SCHEMA = "hk_daily_topk_input_manifest.r1"
RECEIPT_SCHEMA = "hk_daily_topk_source_receipt.r1"
ROWS_SCHEMA = "hk_daily_topk_normalized_source.r1"
WITNESS_SCHEMA = "hk_daily_topk_freeze_witness.r1"
WITNESS_PIN_VAR = "HK_TOPK_R1_APPROVED_WITNESS_KEY_SHA256"
OFFICIAL_SOURCES = {"www.hkex.com.hk", "query.sse.com.cn", "www.sse.com.cn",
                    "www.szse.cn", "www.hkexnews.hk", "www3.hkexnews.hk", "www.sfc.hk"}
SSE_BUYABLE_SQL = "COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def is_sha(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def canonical(document):
    return json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf8")


def parse_canonical(blob):
    document = json.loads(blob)
    require(isinstance(document, dict) and canonical(document) == blob,
            "expected standalone canonical JSON object bytes")
    return document


def official_url(value):
    p = urlsplit(value)
    return p.scheme == "https" and p.netloc.lower() in OFFICIAL_SOURCES and not p.fragment


def path_inside(root, path):
    require("2024_plus" not in path.parts, "sealed path forbidden")
    physical = path.resolve(strict=True)
    require(physical.is_relative_to(root) and "2024_plus" not in physical.parts and physical.is_file(),
            "evidence path outside bundle")
    return physical


class Bundle:
    def __init__(self, root, path, pin, signal_date, input_path, input_pin):
        self.root = root.resolve(strict=True)
        require(self.root.is_dir() and "2024_plus" not in self.root.parts, "invalid bundle root")
        path = path_inside(self.root, path)
        require(path.stat().st_size <= 1_000_000, "manifest exceeds byte limit")
        blob = path.read_bytes()
        self.sha256 = digest(blob)
        require(is_sha(pin) and self.sha256 == pin, "manifest bytes do not match independent pin")
        self.manifest = parse_canonical(blob)
        require(self.manifest["schema"] == MANIFEST_SCHEMA
                and self.manifest["signal_date"] == signal_date.isoformat(), "manifest schema/date mismatch")
        self.entries = self.unique_index(self.manifest["artifacts"])
        self.datasets = self.unique_index(self.manifest["datasets"])
        self.contents, self.asset_cache, self.row_cache = {}, {}, {}
        self.input_id = self.manifest["rank_input_id"]
        entry = self.entries[self.input_id]
        require(entry["sha256"] == input_pin and self.entry_path(entry) == path_inside(self.root, input_path),
                "manifest does not identify independently pinned rank payload")
        for artifact_id, artifact in self.entries.items():
            self.read(artifact_id, artifact["role"])
        used = {self.input_id}
        for dataset_id, dataset in self.datasets.items():
            self.validated_rows(dataset_id)
            used.update(dataset[field] for field in ("raw_id", "receipt_id", "normalized_id"))
        require(all(artifact_id in used or artifact["role"] == "RAW_ASSET_AUTHORITY"
                    for artifact_id, artifact in self.entries.items()), "unbound artifact in manifest")

    @staticmethod
    def unique_index(entries):
        require(isinstance(entries, list), "manifest index must be a list")
        index = {}
        for entry in entries:
            key = entry["id"]
            require(isinstance(key, str) and key and key not in index, "duplicate or invalid manifest ID")
            index[key] = entry
        return index

    def entry_path(self, entry):
        path = Path(entry["path"])
        require(not path.is_absolute() and ".." not in path.parts and path.as_posix() == entry["path"],
                "noncanonical manifest artifact path")
        return path_inside(self.root, self.root / path)

    def read(self, artifact_id, role):
        entry = self.entries[artifact_id]
        require(entry["role"] == role, "manifest artifact role mismatch")
        if artifact_id not in self.contents:
            path = self.entry_path(entry)
            size = entry["bytes"]
            require(type(size) is int and 0 < size <= 35_000_000 and path.stat().st_size == size,
                    "manifest artifact size mismatch or out of budget")
            content = path.read_bytes()
            require(len(content) == size and digest(content) == entry["sha256"], "manifest artifact bytes mismatch")
            self.contents[artifact_id] = content
        return self.contents[artifact_id]

    def validated_rows(self, dataset_id):
        if dataset_id not in self.row_cache:
            dataset = self.datasets[dataset_id]
            raw_id, receipt_id, normalized_id = (dataset[key] for key in ("raw_id", "receipt_id", "normalized_id"))
            raw = self.read(raw_id, "RAW_SOURCE")
            receipt = parse_canonical(self.read(receipt_id, "SOURCE_RECEIPT"))
            normalized = self.read(normalized_id, "NORMALIZED_ROWS")
            records = parse_canonical(normalized)
            raw_url = self.entries[raw_id]["source_url"]
            require(receipt["schema"] == RECEIPT_SCHEMA and records["schema"] == ROWS_SCHEMA
                    and receipt["dataset_id"] == records["dataset_id"] == dataset_id
                    and receipt["raw_sha256"] == digest(raw)
                    and receipt["normalized_sha256"] == digest(normalized)
                    and receipt["source_url"] == raw_url and official_url(raw_url),
                    "raw source, normalized rows and acquisition receipt are not linked")
            require(dataset["kind"] in {"CALENDAR", "UNIVERSE", "BAR", "RETURN", "DIAGNOSTIC"}
                    and receipt["kind"] == records["kind"] == dataset["kind"], "normalized source kind mismatch")
            rows = {digest(canonical(row)): row for row in records["rows"]}
            require(len(rows) == len(records["rows"]) == receipt["row_count"], "normalized receipt row count/uniqueness mismatch")
            self.row_cache[dataset_id] = dataset["kind"], receipt, rows
        return self.row_cache[dataset_id]

    def bind(self, projection, kind, projected_row):
        binding = projection["source_binding"]
        bound_kind, receipt, rows = self.validated_rows(binding["dataset_id"])
        row = rows.get(binding["row_sha256"])
        require(bound_kind == kind and row is not None and canonical(row) == canonical(projected_row),
                f"{kind} projected row does not match normalized evidence")
        if "times" in projected_row:
            require(projected_row["times"] == receipt["times"], f"{kind} source timing disagrees with receipt")
        if "source" in projected_row:
            require(projected_row["source"] == receipt["source_url"], f"{kind} source disagrees with receipt")
        return receipt

    def asset_class(self, session, row, formal=False, eligible_time=None, cutoff=None):
        proof = row.get("asset_evidence")
        if not proof:
            return None
        try:
            key = proof["artifact_id"]
            authority = self.entries[key]
            claimed = row["instrument_class"]
            if authority["effective_date"] != session.isoformat():
                return None
            if formal and not eligible_time(authority, cutoff(session)):
                return None
            if key not in self.asset_cache:
                self.asset_cache[key] = self.class_rows(authority, self.read(key, "RAW_ASSET_AUTHORITY"))
            actual = self.asset_cache[key].get(proof["raw_row_sha256"])
            return claimed if claimed is not None and actual == (row["ticker"], claimed) else None
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def class_rows(entry, blob):
        url = entry["source_url"]
        require(official_url(url), "asset authority has nonofficial URL")
        resource = urlsplit(url)
        effective = entry["effective_date"]
        if entry["format"] == "SSE_HK_BUYABLE_JSON":
            query = parse_qs(resource.query)
            require(resource.hostname == "query.sse.com.cn" and resource.path == "/commonQuery.do"
                    and query.get("sqlId") == [SSE_BUYABLE_SQL], "SSE buyable authority route mismatch")
            records = json.loads(blob)["result"]
            return {digest(canonical(row)): (str(row["SECURITY_CODE"]).zfill(5), "ETF")
                    for row in records if row["UPDATE_DATE"] == effective and row["SECURITY_TYPE"] == "ETF"}
        require(entry["format"] == "HKEX_SECURITIES_MASTER_DATED_CSV"
                and resource.hostname == "www.hkex.com.hk"
                and resource.path.startswith(("/Market-Data/Securities-Prices/Equities/",
                                              "/-/media/HKEX-Market/Market-Data/Securities-Prices/")),
                "unsupported dated class authority")
        records = csv.DictReader(io.StringIO(blob.decode("utf-8-sig")))
        labels = {"Ordinary Shares": "ORDINARY_EQUITY", "Exchange Traded Fund": "ETF",
                  "Real Estate Investment Trust": "REIT", "Stapled Securities": "STAPLED_SECURITY",
                  "Depositary Receipt": "DEPOSITARY_RECEIPT", "Preference Shares": "PREFERENCE_SHARE"}
        effective_day = dt.date.fromisoformat(effective)
        index, seen = {}, set()
        for row in records:
            if row["As Of Date"] != effective:
                continue
            ticker = row["Stock Code"].zfill(5)
            start = dt.date.fromisoformat(row["Effective From"])
            end = dt.date.fromisoformat(row["Effective To"]) if row["Effective To"] else None
            if start <= effective_day and (end is None or effective_day < end):
                require(ticker not in seen, "duplicate live asset-class record")
                seen.add(ticker)
                label = labels.get(row["Instrument Type"])
                if label is not None:
                    index[digest(canonical(row))] = ticker, label
        return index


def authenticate_witness(blob, public_key, script, contract, manifest, approved_pin=None):
    pin = os.environ.get(WITNESS_PIN_VAR) if approved_pin is None else approved_pin
    require(is_sha(pin) and len(public_key) == 32 and digest(public_key) == pin,
            "no approved independent witness key")
    proof = parse_canonical(blob)
    statement = proof["statement"]
    require(set(proof) == {"statement", "signature_hex"}
            and set(statement) == {"schema", "script_sha256", "contract_sha256", "input_manifest_sha256",
                                    "formed_at", "witnessed_at", "t0"}
            and statement["schema"] == WITNESS_SCHEMA
            and (statement["script_sha256"], statement["contract_sha256"], statement["input_manifest_sha256"])
            == (script, contract, manifest),
            "witness does not bind actual rank script, contract and manifest")
    try:
        signature = bytes.fromhex(proof["signature_hex"])
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, canonical(statement))
    except (TypeError, ValueError, InvalidSignature) as exc:
        raise ValueError("independent freeze witness signature invalid") from exc
    return statement
