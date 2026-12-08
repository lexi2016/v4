"""Read exact original-owner BACKFILL evidence without publishing or copying the panel."""
from argparse import ArgumentParser
from datetime import datetime
from hashlib import file_digest, sha256
from io import BytesIO
import json
from math import isfinite
import os
from pathlib import Path
from urllib.parse import urlparse
import re
import struct
import sys
from zipfile import ZipFile

from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import SessionCalendar
from v4_core.contracts.workflows import SAFE, SHA256, ZONE, aware_timestamp, safe_record
from v4_core.runner.native_capture import _read_local

VENUES = {0: "sz", 1: "sh", 2: "bj"}
BACKFILL_ROLE = "verified_a_daily_backfill"
# Independently audited original-owner evidence for this bounded recovery.
# The pins cover the audited receipt, sealed calendar, and managed input.
_TRUSTED_BACKFILLS = {
    "2026-12-03": ("7f8cd4d5120ac2ce76133f27765fb7513bea771b38bcd62464aa469a9db845ae",
                   "601cd78e386a3695b1b2eed33fc1f0033d6c6461fc7ad9a58bdc9bdbe06fbf6e",
                   "c7c191f8396ba1cecd9f4e55237d1d44917f51c8c80321ebb16fb87595f6be25"),
    "2026-12-07": ("ba911f087276662200051fe0378011ca4f3f41a602d29128ea2caf09653b89dc",
                   "601cd78e386a3695b1b2eed33fc1f0033d6c6461fc7ad9a58bdc9bdbe06fbf6e",
                   "21a3a1fec1f049d6b1c2d434d70cd9100a2998be34d7fd33d5af90bff2abdd2d"),
}
# Display revisions keep the same independently audited source and calendar.
_TRUSTED_DISPLAY_REVISIONS = {
    "2026-12-07": frozenset({
        "4e2009341fee913bf9c2e946a18a800729fd34a89edc630c9d3fa07a3869b590",
        "4df3b9a0192382e1a84442d8c17e70d339f5152e0efe0966509551ed7f4f5112",
    }),
}
CLOSED_GAP_REASONS = {"TARGET_DATE_MISSING", "SUSPENSION_SOURCE_STALE_REVERIFY_REQUIRED",
                      "VERIFIED_DELISTED_NO_CURRENT_BARS"}
ALIAS_REASON = "VERIFIED_BSE_OLD_CODE_REPLACED"
ALIAS_DISPOSITION = "VERIFIED_REPLACED_IDENTITY_ALIAS"
DELISTING_PROOF_SCHEMA = "v4.a_daily_backfill_delisting_proof.v1"
ALIAS_FACT_ASSET_SHA = "d784dc18e6b24607c56166ff178d85d9a61d31fbc452d36fecc656d5a988253f"
ALIAS_FACT_REVIEW_SHA = "35622075458a82878581a175266cd95409be1e21305ce70aa8c86fef7c96b855"
# Independently read original G4DAY bytes for the one hostless dated receipt.
_HOSTLESS_G4DAY = (
    20261207,
    "b64a9256e5d601dbe45421b7b66e0c28f4856a9126c4f4348f0d2094fb320fe1",
    "9be2834a3a62ff924d42541ccfa50f588ee7fe8569473a9c2862ea7d59aa6a6e",
    "184b73882a582bec7460a5e7494fbe2538ecfd8cce23a3bdc2f36e345cdb5b8f",
)
_HOSTLESS_G4DAY_SYNC_BYTES = 161_406_985


def _read(path, limit, expected=None):
    first = path.lstat()
    if path.resolve(strict=True) != path or not path.is_file() or first.st_size > limit:
        raise ValueError("A_BACKFILL_EVIDENCE_PATH_INVALID")
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
        current = os.fstat(handle.fileno())
    if (len(data) > limit or (first.st_ino, first.st_dev, first.st_size, first.st_mtime_ns)
            != (current.st_ino, current.st_dev, current.st_size, current.st_mtime_ns)):
        raise ValueError("A_BACKFILL_EVIDENCE_CHANGED")
    digest = sha256(data).hexdigest()
    if expected is not None and digest != expected:
        raise ValueError("A_BACKFILL_EVIDENCE_SHA_MISMATCH")
    return data, digest


def _owned_rows(sync, formula):
    actual = {}
    for row in sync["authority"]["symbol_reconciliation"]:
        key = row["market"], row["symbol"]
        if (type(key[0]) is not int or key[0] not in VENUES or not isinstance(key[1], str)
                or not re.fullmatch(r"[0-9]{6}", key[1]) or key in actual):
            raise ValueError("A_BACKFILL_RECONCILIATION_IDENTITY_UNBOUND")
        actual[key] = row
    accepted = {row["path"]: row["source_sha256_after"] for row in actual.values()
                if row["classification"] == "ACCEPTED"}
    manifest = {row["path"]: row["sha256"] for row in formula["files"]}
    if (accepted != manifest or len(accepted) != len(formula["files"]) or len(accepted) != sync["accepted_count"]
            or any(not SHA256.fullmatch(digest) for digest in manifest.values())):
        raise ValueError("A_BACKFILL_ACCEPTED_FORMULA_FILE_SET_UNBOUND")
    gaps = {}
    for row in sync["scope_eligibility"]["unresolved_eligible"]:
        key = row["market"], row["symbol"]
        saved = actual[key]
        if (key in gaps or saved["classification"] != "QUARANTINED" or saved.get("path") != row["path"]
                or saved.get("reason_code") != row["reason_code"]):
            raise ValueError("A_BACKFILL_GAP_RECONCILIATION_UNBOUND")
        gaps[key] = saved
    if len(gaps) != sync["scope_eligibility"]["unresolved_eligible_count"]:
        raise ValueError("A_BACKFILL_GAP_COUNT_UNBOUND")
    if len(gaps) > 64:
        raise ValueError("A_BACKFILL_GAP_PROJECTION_LIMIT")
    return gaps


def _official_gap_members(payload, target, keys):
    """The original official parser omits no-price rows; read only their exact indexed positions."""
    results = {}
    with ZipFile(BytesIO(payload)) as archive:
        for venue, prefix in VENUES.items():
            wanted = {symbol for market, symbol in keys if market == venue}
            if not wanted:
                continue
            stem = prefix + str(target)[2:]
            cod, md = archive.read(stem + ".cod"), archive.read(stem + ".md1")
            for offset in range(0, len(cod), 150):
                code = cod[offset:offset + 6].rstrip(b"\0 ").decode("ascii", errors="replace")
                if code not in wanted:
                    continue
                key = venue, code
                if key in results:
                    raise ValueError("A_BACKFILL_OFFICIAL_DUPLICATE_GAP_MEMBER")
                position = struct.unpack_from("<H", cod, offset + 32)[0] * 512
                prices = struct.unpack_from("<4d", md, position + 12)
                volume = struct.unpack_from("<Q", md, position + 56)[0]
                amount = struct.unpack_from("<d", md, position + 72)[0]
                results[key] = {"cod_member": stem + ".cod", "md1_member": stem + ".md1",
                                "cod_record_index": offset // 150, "md1_byte_offset": position,
                                "ohlc": prices, "volume_shares": volume, "amount_cny": amount}
    return results


def _gap_disposition(row, official, lifecycle=None):
    reason = row["reason_code"]
    if reason not in CLOSED_GAP_REASONS and not (
            reason == "INVALID_BAR" and row.get("failure_type") == "invalid_bar:non_positive_ohlc"):
        return "UNRESOLVED_OWNER_REASON"
    if official is not None:
        if official["volume_shares"] > 0 or official["amount_cny"] > 0:
            return "UNRESOLVED_POSITIVE_TRADING"
        open_, high, low, close = official["ohlc"]
        if (official["volume_shares"] == official["amount_cny"] == open_ == high == low == 0
                and isfinite(close) and close >= 0):
            return "OFFICIAL_SAME_DAY_ZERO_TRADE_PLACEHOLDER"
        return "UNRESOLVED_OFFICIAL_RECORD"
    return "VERIFIED_LIFECYCLE_DELISTED" if lifecycle else "UNRESOLVED_OFFICIAL_MEMBER_ABSENT"


def _delisting_proof(value, day):
    notice = value.get("notice", {})
    parsed = urlparse(notice.get("url", ""))
    symbol = value.get("symbol")
    effective = value.get("delisting_effective_date")
    if (value.get("schema") != DELISTING_PROOF_SCHEMA or value.get("source_date") != day
            or not isinstance(symbol, str) or not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", symbol)
            or not isinstance(effective, str) or not re.fullmatch(r"[0-9]{8}", effective)
            or trade_date(f"{effective[:4]}-{effective[4:6]}-{effective[6:]}") > day
            or parsed.scheme != "https" or parsed.hostname not in {
                "www.sse.com.cn", "static.sse.com.cn", "www.szse.cn", "www.bse.cn",
                "www.hkexnews.hk", "www.hkex.com.hk", "static.cninfo.com.cn"}
            or not isinstance(notice.get("path"), str) or not Path(notice["path"]).is_absolute()
            or not SHA256.fullmatch(str(notice.get("sha256", "")))):
        raise ValueError("A_BACKFILL_DELISTING_SUPPLEMENT_UNBOUND")
    return notice


def _verified_alias(row, market, code, target, actual, official_rows, alias_facts):
    from ops.a_share_daily_sync import _bse_alias_fact_for_target, _bse_alias_scope_index

    scope_index = _bse_alias_scope_index(alias_facts, ((symbol, venue) for venue, symbol in actual))
    original = _bse_alias_fact_for_target(alias_facts, code, market, target, scope_index=scope_index)
    if (market != 2 or original is None or original != row.get("alias_fact")
            or row.get("alias_asset_sha256") != ALIAS_FACT_ASSET_SHA
            or row.get("alias_review_sha256") != ALIAS_FACT_REVIEW_SHA
            or row.get("alias_skip") is not True or row.get("target_date_ready") is not False
            or row.get("records_written") != 0 or row.get("replacement_target_in_scope") is not True
            or row.get("replacement_missing_does_not_add_target") is not True
            or row.get("source_sha256_before") != row.get("source_sha256_after")
            or not SHA256.fullmatch(str(row.get("source_sha256_after", "")))
            or row.get("replacement_ts_code") != original["new_ts_code"]
            or (market, code) in official_rows):
        return None
    replacement = market, original["new_code"]
    # It is not enough to know the alias. The replacement must be counted
    # exactly once, with verified positive data or independently proven no trade.
    existing = actual.get(replacement)
    if existing is None:
        return None
    if (existing.get("classification"), existing.get("target_date_ready")) == ("ACCEPTED", True):
        replacement_status = "ACCEPTED"
    elif (existing.get("classification") == "QUARANTINED"
          and _gap_disposition(existing, official_rows.get(replacement)) == "OFFICIAL_SAME_DAY_ZERO_TRADE_PLACEHOLDER"):
        replacement_status = "OFFICIAL_SAME_DAY_ZERO_TRADE_PLACEHOLDER"
    else:
        return None
    return {"replacement_symbol": original["new_ts_code"], "replacement_status": replacement_status,
            "effective_date": original["code_change_effective_date"],
            "crosswalk_sha256": ALIAS_FACT_ASSET_SHA, "review_sha256": ALIAS_FACT_REVIEW_SHA}


def _legacy_provider_input(sync, target, sync_sha, source_kind):
    raw = sync["authority"]
    official = raw.get("official_daily_source", {})
    identity = (target, sync_sha, official.get("input_ref", {}).get("sha256"),
                official.get("package", {}).get("sha256"))
    if raw.get("host") is None and official.get("source_kind") == source_kind and identity == _HOSTLESS_G4DAY:
        # The legacy validator's “host” in this branch is the transport kind
        # string. Supply only that derived classification in its local view;
        # receipts, physical summary equality, and findings retain original null.
        return {**sync, "authority": {**raw, "host": source_kind}}, {
            "original_host": None, "verified_transport": source_kind,
            "descriptor_sha256": identity[2], "package_sha256": identity[3],
        }
    return sync, None


def audit_backfill(day, receipt_root, sync_sha, qfq_path, qfq_sha, *, delisting_proof_ref=None):
    """The caller supplies exact owner pins and imports the already approved original owner."""
    from ops.a_share_daily_sync import (_lifecycle_fact_for_target, _load_verified_lifecycle_facts,
                                       _load_verified_bse_alias_facts)
    from ops._a_share_daily_sync_parts.official_daily_package import OfficialDailyPackage, SOURCE_KIND
    from ops.research_a_daily_physical import accepted_partial_provider, ready_receipts

    day = trade_date(day)
    target = int(day.replace("-", ""))
    sync_limit = (_HOSTLESS_G4DAY_SYNC_BYTES if (target, sync_sha) == _HOSTLESS_G4DAY[:2]
                  else 128 * 1024**2)
    sync = json.loads(_read(receipt_root / "a_sync_authority.json", sync_limit, sync_sha)[0])
    provider_input, transport_proof = _legacy_provider_input(sync, target, sync_sha, SOURCE_KIND)
    typed = accepted_partial_provider(provider_input, target, receipt_root)
    official = OfficialDailyPackage(typed["input_ref"], target)
    if official.package_ref != typed["package"]:
        raise ValueError("A_BACKFILL_OFFICIAL_PACKAGE_UNBOUND")
    summary_path = receipt_root / "a_sync_authority" / str(target) / "summary.json"
    summary_raw, summary_sha = _read(summary_path, 128 * 1024**2)
    if json.loads(summary_raw) != sync["authority"]:
        raise ValueError("A_BACKFILL_DATED_OWNER_SUMMARY_UNBOUND")
    del summary_raw
    manifest = Path(sync["formula_input_manifest"])
    if not manifest.is_relative_to(receipt_root / "formula_inputs" / str(target)):
        raise ValueError("A_BACKFILL_FORMULA_MANIFEST_PATH_UNBOUND")
    formula_raw, formula_sha = _read(manifest, 16 * 1024**2)
    formula = json.loads(formula_raw)
    if (formula["schema_version"] != "v3_5.a_sync.accepted_formula_input.v1" or formula["target_date"] != target
            or formula["source_run_dir"] != str(summary_path.parent) or not safe_record(formula)):
        raise ValueError("A_BACKFILL_ACCEPTED_FORMULA_MANIFEST_UNBOUND")
    gaps = _owned_rows(sync, formula)
    actual = {(row["market"], row["symbol"]): row for row in sync["authority"]["symbol_reconciliation"]}
    supplemental = None
    if delisting_proof_ref is not None:
        supplemental = json.loads(_read(Path(delisting_proof_ref["path"]), 8 * 1024,
                                         delisting_proof_ref["sha256"])[0])
        notice = _delisting_proof(supplemental, day)
        _read(Path(notice["path"]), 16 * 1024**2, notice["sha256"])
        symbol, suffix = supplemental["symbol"].split(".")
        key = next((venue for venue, name in VENUES.items() if name.upper() == suffix), None), symbol
        if key not in gaps:
            raise ValueError("A_BACKFILL_DELISTING_SUPPLEMENT_OUTSIDE_OWNER_GAPS")
    qfq = json.loads(_read(qfq_path, 8 * 1024**2, qfq_sha)[0])
    authority = qfq["authority"]
    generation, input_sha = qfq["generation_id"], qfq["input_sha256"]
    binding = qfq["turnover_input"]["binding"]
    if (qfq.get("status") != "READY" or qfq.get("RESEARCH_ONLY") is not True or not safe_record(qfq)
            or qfq.get("asof_date") != target or qfq.get("target_date") != target
            or qfq.get("storage_layout") != "ARROW_BLOCKS_V1" or authority.get("final_status") != "PASS_QFQ_FULL_HISTORY"
            or authority.get("generation_id") != generation or authority.get("source_sha256") != input_sha
            or not all(SHA256.fullmatch(x) for x in (generation, input_sha))
            or binding.get("sync") != {"path": str(summary_path), "sha256": summary_sha}
            or binding.get("input_ref") != typed["input_ref"] or binding.get("package") != typed["package"]):
        raise ValueError("A_BACKFILL_PHYSICAL_QFQ_SOURCE_UNBOUND")
    paths = qfq["candidates"]
    if set(paths) != {"selector", "backtest"}:
        raise ValueError("A_BACKFILL_QFQ_ROLES_UNBOUND")
    receipts = ready_receipts(qfq_path.parent.parent, str(qfq_path.parent), generation, target, input_sha, paths)
    if receipts["ready_receipt"] != {"path": str(qfq_path), "sha256": qfq_sha}:
        raise ValueError("A_BACKFILL_QFQ_READY_RECEIPT_MOVED")
    for role, value in paths.items():
        path = Path(value)
        if (not path.is_relative_to(receipt_root.parent.parent) or path.resolve(strict=True) != path
                or not path.is_file() or path.stat().st_size > 64 * 1024**2
                or qfq["counts"][role]["target_date_symbols"] != typed["accepted_count"]):
            raise ValueError("A_BACKFILL_QFQ_ARTIFACT_UNBOUND")
        with path.open("rb") as handle:
            if file_digest(handle, "sha256").hexdigest() != qfq["candidate_sha256"][role]:
                raise ValueError("A_BACKFILL_QFQ_ARTIFACT_SHA_MISMATCH")

    package = Path(typed["package"]["path"])
    official_rows = _official_gap_members(_read(package, 32 * 1024**2, typed["package"]["sha256"])[0], target, gaps)
    lifecycle = None
    records = []
    alias_facts = None
    for (market, code), row in sorted(gaps.items()):
        member = official_rows.get((market, code))
        symbol = f"{code}.{VENUES[market].upper()}"
        fact = None
        alias = None
        supplemental_fact = None
        if row["reason_code"] == ALIAS_REASON:
            if alias_facts is None:
                alias_facts = _load_verified_bse_alias_facts()
            alias = _verified_alias(row, market, code, target, actual, official_rows, alias_facts)
        elif member is None and row["reason_code"] in CLOSED_GAP_REASONS:
            if lifecycle is None:
                try:
                    lifecycle = _load_verified_lifecycle_facts()
                except (OSError, ValueError, RuntimeError):
                    lifecycle = {}
            fact = _lifecycle_fact_for_target(lifecycle, code, market, target)
            if fact is None and supplemental is not None and supplemental["symbol"] == symbol:
                if row["reason_code"] != "TARGET_DATE_MISSING":
                    raise ValueError("A_BACKFILL_DELISTING_SUPPLEMENT_REASON_MISMATCH")
                fact = supplemental_fact = supplemental
        disposition = ALIAS_DISPOSITION if alias is not None else _gap_disposition(row, member, fact)
        exempt = not disposition.startswith("UNRESOLVED_")
        records.append({"symbol": symbol, "owner_classification": row["classification"], "owner_reason": row["reason_code"],
                        "owner_failure_type": row.get("failure_type"),
                        "native_sha256": row.get("source_sha256_after"), "disposition": disposition,
                        "business_status": ("SUPERSEDED_IDENTITY" if alias else "SUSPENDED_OR_DELISTED")
                                           if exempt else "CANNOT_CONFIRM",
                        "evidence_code": ("BSE_ALIAS_EXCLUDED" if alias else "NO_TRADE_EXEMPT")
                                         if exempt else "NO_EXEMPTION",
                        **({"official_member": member} if member is not None else {}),
                        **({"alias_proof": alias} if alias is not None else {}),
                        **({"delisting_proof": supplemental_fact} if supplemental_fact is not None else {}),
                        **({"lifecycle_effective_date": fact["delisting_effective_date"]} if fact and
                           disposition == "VERIFIED_LIFECYCLE_DELISTED" else {})})
    unresolved = sum(row["disposition"].startswith("UNRESOLVED_") for row in records)
    aliases = sum(row["disposition"] == ALIAS_DISPOSITION for row in records)
    return {"schema": "v4.a_daily_verified_backfill.v1", "source_date": day,
            "observed_at": datetime.now(ZONE).isoformat(timespec="seconds"), "execution_mode": "BACKFILL",
            "status": "READY_ACCEPTED_ONLY" if unresolved == 0 else "CANNOT_CONFIRM",
            "owner_authority_status": sync["authority_status"], "run_id": sync["authority"]["run_id"],
            "accepted_count": typed["accepted_count"], "eligible_target_count": sync["scope_eligibility"]["eligible_target_count"],
            "verified_no_trade_or_delisted_count": len(records) - unresolved - aliases, "unresolved_count": unresolved,
            **({"verified_identity_alias_count": aliases,
                "security_eligible_count": sync["scope_eligibility"]["eligible_target_count"] - aliases} if aliases else {}),
            "gap_rows": records, **({"official_transport": transport_proof} if transport_proof else {}),
            "identity": {"sync_sha256": sync_sha, "dated_summary_sha256": summary_sha,
                "accepted_manifest_sha256": formula_sha, "official_input_sha256": typed["input_ref"]["sha256"],
                "official_package_sha256": typed["package"]["sha256"], "qfq_ready_sha256": qfq_sha,
                "qfq_generation": generation, "qfq_input_sha256": input_sha, "artifact_sha256": qfq["candidate_sha256"],
                **({"supplemental_delisting_sha256": delisting_proof_ref["sha256"]} if supplemental is not None else {})},
            "RESEARCH_ONLY": True, "production_switch": "NO_GO", "historical_PIT": False, **SAFE}


def backfill_source_reference(raw):
    """Return the small managed-role reference from a successful physical preflight."""
    if len(raw) > 16 * 1024:
        raise ValueError("A_BACKFILL_MANAGED_RECEIPT_TOO_LARGE")
    receipt = json.loads(raw)
    gaps = receipt["gap_rows"]
    day = trade_date(receipt["source_date"])
    alias_count = receipt.get("verified_identity_alias_count", 0)
    if (receipt.get("schema") != "v4.a_daily_verified_backfill.v1"
            or receipt.get("status") != "READY_ACCEPTED_ONLY" or receipt.get("execution_mode") != "BACKFILL"
            or receipt.get("RESEARCH_ONLY") is not True or receipt.get("production_switch") != "NO_GO"
            or receipt.get("historical_PIT") is not False or any(receipt.get(key) is not False for key in SAFE)
            or type(receipt["accepted_count"]) is not int or receipt["accepted_count"] <= 0
            or type(receipt["eligible_target_count"]) is not int or not isinstance(gaps, list) or len(gaps) > 64
            or type(alias_count) is not int or not 0 <= alias_count <= len(gaps)
            or receipt["unresolved_count"] != 0 or receipt["verified_no_trade_or_delisted_count"] != len(gaps) - alias_count
            or receipt["accepted_count"] + len(gaps) != receipt["eligible_target_count"]
            or (alias_count and receipt.get("security_eligible_count") != receipt["eligible_target_count"] - alias_count)):
        raise ValueError("A_BACKFILL_MANAGED_RECEIPT_UNQUALIFIED")
    symbols = set()
    alias_rows = []
    for row in gaps:
        symbol = row["symbol"]
        if (not isinstance(symbol, str) or not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", symbol)
                or symbol in symbols or row.get("owner_classification") != "QUARANTINED"):
            raise ValueError("A_BACKFILL_MANAGED_GAPS_UNBOUND")
        symbols.add(symbol)
        alias = row.get("alias_proof")
        if row["disposition"] == ALIAS_DISPOSITION:
            replacement = (alias or {}).get("replacement_symbol")
            if (not isinstance(alias, dict) or not symbol.endswith(".BJ") or row.get("official_member") is not None
                    or row.get("owner_reason") != ALIAS_REASON or row.get("business_status") != "SUPERSEDED_IDENTITY"
                    or row.get("evidence_code") != "BSE_ALIAS_EXCLUDED"
                    or alias.get("crosswalk_sha256") != ALIAS_FACT_ASSET_SHA or alias.get("review_sha256") != ALIAS_FACT_REVIEW_SHA
                    or not isinstance(replacement, str) or not re.fullmatch(r"920[0-9]{3}\.BJ", replacement)
                    or trade_date(alias["effective_date"]) > day):
                raise ValueError("A_BACKFILL_MANAGED_ALIAS_PROOF_MISMATCH")
            alias_rows.append(dict(symbol=symbol, **alias))
            continue
        if row.get("business_status") != "SUSPENDED_OR_DELISTED" or row.get("evidence_code") != "NO_TRADE_EXEMPT":
            raise ValueError("A_BACKFILL_MANAGED_GAPS_UNBOUND")
        proof_row = {"reason_code": row["owner_reason"], "failure_type": row.get("owner_failure_type")}
        lifecycle = row.get("lifecycle_effective_date")
        if lifecycle is not None and (not isinstance(lifecycle, str) or not re.fullmatch(r"[0-9]{8}", lifecycle)
                                      or trade_date(f"{lifecycle[:4]}-{lifecycle[4:6]}-{lifecycle[6:]}") > day):
            raise ValueError("A_BACKFILL_MANAGED_LIFECYCLE_DATE_UNBOUND")
        if (row["disposition"] not in {"OFFICIAL_SAME_DAY_ZERO_TRADE_PLACEHOLDER", "VERIFIED_LIFECYCLE_DELISTED"}
                or row["disposition"] != _gap_disposition(proof_row, row.get("official_member"), lifecycle)):
            raise ValueError("A_BACKFILL_MANAGED_GAP_PROOF_MISMATCH")
        supplement = row.get("delisting_proof")
        if supplement is not None:
            _delisting_proof(supplement, day)
            if (supplement["symbol"] != symbol or supplement["delisting_effective_date"] != lifecycle
                    or row["disposition"] != "VERIFIED_LIFECYCLE_DELISTED" or row.get("official_member") is not None
                    or not SHA256.fullmatch(str(receipt["identity"].get("supplemental_delisting_sha256", "")))):
                raise ValueError("A_BACKFILL_MANAGED_DELISTING_PROOF_MISMATCH")
    indexed = {row["symbol"]: row for row in gaps}
    if len(alias_rows) != alias_count:
        raise ValueError("A_BACKFILL_MANAGED_ALIAS_COUNT_MISMATCH")
    for row in alias_rows:
        replacement = indexed.get(row["replacement_symbol"])
        if ((row["replacement_status"] == "ACCEPTED" and replacement is None)
                or (row["replacement_status"] == "OFFICIAL_SAME_DAY_ZERO_TRADE_PLACEHOLDER"
                    and replacement is not None and replacement["disposition"] == row["replacement_status"])):
            continue
        raise ValueError("A_BACKFILL_MANAGED_ALIAS_REPLACEMENT_MISMATCH")
    return {"sha256": sha256(raw).hexdigest(), "provenance": "Exact original A owner physical backfill and G4DAY",
            "source_date": day, "execution_mode": "BACKFILL",
            "observed_at": aware_timestamp(receipt["observed_at"]).isoformat(),
            "accepted_count": receipt["accepted_count"], "eligible_target_count": receipt["eligible_target_count"],
            "no_trade_exemptions": [{k: row[k] for k in ("symbol", "business_status", "evidence_code", "owner_reason")}
                                    for row in gaps if row["disposition"] != ALIAS_DISPOSITION],
            **({"excluded_identity_aliases": alias_rows, "security_eligible_count": receipt["security_eligible_count"]}
               if alias_rows else {})}


def verify_managed_backfill_reference(data_root, day, manifest, refs):
    reference = refs.get(BACKFILL_ROLE)
    if reference is None:
        return
    digest = reference.get("sha256")
    require_trusted_backfill_pin(day, digest)
    generation = manifest["generation"]
    raw = _read_local(data_root, f"native_inputs/{day}/authority/{generation}/{digest}.json", digest)
    expected = backfill_source_reference(raw)
    identity = json.loads(raw)["identity"]
    if (expected != reference or expected["source_date"] != day
            or aware_timestamp(expected["observed_at"]).date().isoformat() < day
            or identity.get("qfq_generation") != generation or identity.get("qfq_input_sha256") != manifest["input_sha256"]
            or identity.get("artifact_sha256", {}).get("selector") != manifest["selector_sha256"]
            or identity.get("official_input_sha256") != refs.get("top200_owner", {}).get("official_input_sha256")
            or not SHA256.fullmatch(str(identity.get("official_input_sha256", "")))):
        raise ValueError("A_BACKFILL_MANAGED_AUTHORITY_BINDING_MISMATCH")


def require_trusted_backfill_pin(day, digest, *, calendar=None, source_sha=None):
    trusted = _TRUSTED_BACKFILLS.get(day)
    if trusted is None or trusted[0] != digest:
        raise ValueError("A_BACKFILL_INDEPENDENT_RECEIPT_PIN_MISMATCH")
    if (source_sha is not None and source_sha != trusted[2]
            and source_sha not in _TRUSTED_DISPLAY_REVISIONS.get(day, ())):
        raise ValueError("A_BACKFILL_INDEPENDENT_STAGED_PIN_MISMATCH")
    if calendar is not None:
        if not isinstance(calendar, SessionCalendar) or calendar.sha256 != trusted[1]:
            raise ValueError("A_BACKFILL_INDEPENDENT_CALENDAR_PIN_MISMATCH")
        return SessionCalendar.from_bytes(calendar.raw, trusted[1], require_v2=True)
    return None


def _deny_effects(event, args):
    if (event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC)
            or event.startswith(("socket.", "subprocess.", "os.exec"))
            or event in {"os.mkdir", "os.remove", "os.rmdir", "os.rename", "os.link", "os.symlink",
                         "os.chmod", "os.chown", "os.truncate", "os.system", "os.posix_spawn", "os.fork"}):
        raise PermissionError("A_BACKFILL_AUDIT_READ_ONLY")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--day", required=True)
    parser.add_argument("--owner-app", type=Path, required=True)
    parser.add_argument("--receipt-root", type=Path, required=True)
    parser.add_argument("--sync-sha", required=True)
    parser.add_argument("--qfq-ready", type=Path, required=True)
    parser.add_argument("--qfq-sha", required=True)
    parser.add_argument("--delisting-proof", type=Path)
    parser.add_argument("--delisting-proof-sha")
    args = parser.parse_args()
    if (not all(SHA256.fullmatch(x) for x in (args.sync_sha, args.qfq_sha))
            or not args.owner_app.is_absolute() or args.owner_app.resolve(strict=True) != args.owner_app
            or not (args.owner_app / "ops/research_a_daily_physical.py").is_file()):
        raise ValueError("A_BACKFILL_OPERATOR_PINS_UNBOUND")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(args.owner_app))
    sys.addaudithook(_deny_effects)
    if (args.delisting_proof is None) != (args.delisting_proof_sha is None):
        parser.error("--delisting-proof and --delisting-proof-sha must be paired")
    supplement = ({"path": str(args.delisting_proof), "sha256": args.delisting_proof_sha}
                  if args.delisting_proof is not None else None)
    print(json.dumps(audit_backfill(args.day, args.receipt_root, args.sync_sha, args.qfq_ready, args.qfq_sha,
                                    delisting_proof_ref=supplement),
                     ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
