"""Internal full-history QFQ stage of the existing daily A-share authority.

There is deliberately no CLI, collector, default raw fallback or own CURRENT.
The original daily adapter supplies the two original pointers and authorities.
An adjustment snapshot is an immutable input, not an authority price panel.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
import multiprocessing
from contextlib import contextmanager
import base64
import ast
from datetime import datetime, timezone
import fcntl
from functools import lru_cache
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import zlib
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
from ops.research_panel_logical import parquet as pq

DRIVER_SHA = "1b5f4caa099add5f0c369b72e0c6b9d8d80c964fe245a662290971e5142dcdae"
FORMULA_SHA = "074a038699eae84d093602ee6df551b5279368c5800ad78067902a496c990258"
USER_FORMULA_SHA = "924ab78f0adb0ee0705e41d7824282f40ec275a97da532ffee5b61e29d2925e6"
META_KEY = b"a_share_qfq_contract_v1"
INPUT_NAME = "qfq_adjustment_input.json"
FLAGS = dict(RESEARCH_ONLY=True, production_allowed=False, buy_gate_updated=False, orders_sent=False)
CODE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")


from ops.research_panel_factor_cache import QfqGateError


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _json(path: Path, value: Any) -> None:
    _write(path, (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode())


def input_path(data_root: Path) -> Path:
    return data_root / "runtime/cache/data_layer_daily_formula_increment_update_v1" / INPUT_NAME


def _source(ref: dict, *, owner: str) -> Path:
    path = Path(ref["path"])
    if not path.is_absolute() or not path.is_file() or sha(path) != ref["sha256"]:
        raise QfqGateError(f"SOURCE_BINDING_FAILED:{owner}:{path}")
    return path


# This exception is the controller-reviewed D23 source gap, not a general
# permission to quarantine symbols outside the current universe.
EXACT_LEGACY_POLICY_SHA = "1cd95f23d7ce35a45348da5c939c61c2460fb5bb950d1b55be3d25c46cd5280d"


def legacy_preservation(ref: dict | None) -> dict:
    if not ref:
        return {}
    if ref.get("sha256") != EXACT_LEGACY_POLICY_SHA:
        raise QfqGateError("LEGACY_PRESERVATION_POLICY_NOT_APPROVED")
    policy = json.loads(_source(ref, owner="exact legacy preservation policy").read_text())
    if policy.get("schema") != "qfq_exact_legacy_preservation_v1":
        raise QfqGateError("LEGACY_PRESERVATION_POLICY_SCHEMA_INVALID")
    # Frozen projection of the SHA-bound original summary. Its live path can
    # legitimately be refreshed by a later daily sync; do not reread that path
    # as if it were the old receipt. The exact approved policy hash binds this
    # complete membership projection and every permitted old key hash.
    present = set(policy["original_membership_codes"])
    if canonical_sha(sorted(present)) != policy["original_membership_sha256"]:
        raise QfqGateError("LEGACY_ORIGINAL_MEMBERSHIP_PROJECTION_INVALID")
    if present.intersection(policy["codes"]):
        raise QfqGateError("LEGACY_PRESERVATION_OVERLAPS_ORIGINAL_UNIVERSE")
    return policy


def required_a_history(pointers: dict[str, Path]) -> dict[str, int]:
    """The shared files also contain HK rows, which this A lane must copy."""
    result = {}
    for pointer in pointers.values():
        path = Path(pointer.read_text(encoding="utf-8-sig").strip())
        for batch in pq.ParquetFile(path).iter_batches(columns=["ts_code", "trade_date"]):
            for code, date in zip(batch.column(0).to_pylist(), batch.column(1).to_pylist()):
                if CODE.fullmatch(code):
                    result[code] = min(result.get(code, int(date)), int(date))
    return result


def _research_cache_semantics(snapshot: dict, target: int) -> str:
    """Verify typed proof without relabelling an old provider observation."""
    from ops.research_panel_factor_cache import RESEARCH_CARRY_SCHEMA, RESEARCH_CARRY_LABEL
    metadata = snapshot.get("research_factor_receipts", {})
    config_ref = snapshot.get("research_cache_configuration")
    if (snapshot.get("schema") != "a_share_qfq_adjustment_input_research_cache_v1"
            or snapshot.get("label") != RESEARCH_CARRY_LABEL
            or snapshot.get("provider_revision_coverage") != "CANNOT_CONFIRM"
            or snapshot.get("historical_PIT") is not False or snapshot.get("RESEARCH_ONLY") is not True
            or any(snapshot.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))
            or metadata.get("schema") != RESEARCH_CARRY_SCHEMA or metadata.get("status") != "READY_RESEARCH_CACHE"
            or metadata.get("asof_date") != target or metadata.get("configuration") != config_ref
            or metadata.get("provider_revision_coverage") != "CANNOT_CONFIRM"
            or metadata.get("historical_PIT") is not False or metadata.get("RESEARCH_ONLY") is not True
            or any(metadata.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))
            or metadata.get("requested_count") != len(metadata.get("symbols", {}))
            or sorted(metadata.get("symbols", {})) != metadata.get("requested_codes")
            or sum(metadata.get("counts", {}).values()) != metadata.get("requested_count")):
        raise QfqGateError("RESEARCH_CACHE_TYPED_PROOF_UNBOUND")
    config = json.loads(_source(config_ref, owner="typed research cache configuration").read_text())
    if config.get("target_date") != target or metadata.get("detector_binding") != canonical_sha(config["current_detector"]):
        raise QfqGateError("RESEARCH_CACHE_TYPED_DETECTOR_CONFLICT")
    for name in ("previous_metadata", "previous_identities", "current_identities", "prequery_sync_ref"):
        _source(config[name], owner="typed research cache " + name)
    for descriptor in (config["prior_detector"], config["current_detector"]):
        for name in ("capture", "raw", "archive", "parser", "category_policy", "derived_parquet", "derived_receipt"):
            _source(descriptor[name], owner="typed research detector " + name)
    if metadata.get("same_asof_metadata_reuse") is not None:
        from ops.research_panel_factor_cache import _same_asof_metadata_records
        provenance = metadata["same_asof_metadata_reuse"]
        rows, expected_provenance = _same_asof_metadata_records(provenance["input"], metadata["requested_codes"], target, config_ref)
        if provenance != expected_provenance or any(metadata["symbols"].get(code) != row for code, row in rows.items()):
            raise QfqGateError("SAME_ASOF_METADATA_TYPED_RECORD_DRIFT")
    source_hashes = {r["sha256"] for r in snapshot["source_files"]}
    semantic = {}
    for code, item in snapshot["symbols"].items():
        receipt = metadata.get("symbols", {}).get(code, {})
        if item.get("source_method") == RESEARCH_CARRY_LABEL:
            if (receipt.get("status") != RESEARCH_CARRY_LABEL or receipt.get("target_date") != target
                    or receipt.get("configuration") != config_ref
                    or receipt.get("provider_queried_for_this_record") is not False
                    or receipt.get("verification", {}).get("current_detector_binding") != metadata["detector_binding"]
                    or receipt.get("provider_revision_coverage") != "CANNOT_CONFIRM"
                    or receipt.get("historical_PIT") is not False):
                raise QfqGateError("RESEARCH_CACHE_SYMBOL_PROOF_UNBOUND:" + code)
            ref = receipt["original_provider_response"]
        elif receipt.get("status") in {"OK", "EMPTY"}:
            ref = receipt["response"]
        elif receipt.get("status") == "UNSUPPORTED_MARKET" and item.get("source_method") == "TDX_OFFICIAL_TERMS_BOUND_CONVERSION":
            # Original capability may be a typed prequery exclusion rather
            # than a fresh error response; all its original refs stay bound.
            semantic[code] = dict(status="UNSUPPORTED_MARKET", proof=canonical_sha(receipt), events=canonical_sha(item["events"]))
            continue
        else:
            raise QfqGateError("RESEARCH_CACHE_SYMBOL_ROUTE_INVALID:" + code)
        _source(ref, owner="typed research provider response " + code)
        if ref["sha256"] not in source_hashes:
            raise QfqGateError("RESEARCH_CACHE_RESPONSE_NOT_IN_INPUT:" + code)
        semantic[code] = dict(status=receipt["status"], response_sha256=ref["sha256"], proof=canonical_sha(receipt))
    return canonical_sha(dict(metadata=metadata, semantic=semantic))


_GENERATION_TUPLE_KEYS = ("driver_sha256", "formula_sha256", "adapter_sha256", "input_adapter_sha256",
    "factor_cache_sha256", "tdx_adapter_sha256", "user_formula_sha256", "field_contract_sha256")


def _release_tuple_bound() -> bool:
    """Exact release inventory binds current modules/policies without a self-SHA cycle."""
    manifest = json.loads(_source(dict(path=os.environ["V4_RELEASE_MANIFEST_PATH"],
        sha256=os.environ["V4_RELEASE_MANIFEST_SHA256"]), owner="Main release inventory").read_text())
    root = Path(__file__).resolve().parents[1]
    if Path(manifest["app_root"]).resolve() != root:
        return False
    inventory = {r["path"]: r["sha256"] for r in manifest["application_inventory"]["entries"] if r.get("kind", "file") == "file"}
    paths = ["ops/research_panel_qfq.py", "ops/research_panel_turnover.py", "ops/research_panel_factor_cache.py",
        "ops/research_panel_adjustment_inputs.py", "ops/research_panel_tdx_adjustment_inputs.py",
        "ops/research_panel_daily_source.py", "ops/research_panel_logical.py", "ops/research_panel_delta.py", "contracts/a_share_generation_compatibility.json",
        "contracts/a_share_daily_source_policy.json"]
    return all(inventory.get(p) == sha(root / p) for p in paths)


def _generation_tuple_compatible(contract: dict, snapshot_path: Path) -> bool:
    readiness = json.loads(snapshot_path.with_name("qfq_readiness.json").read_text())
    refs = readiness["code_refs"]
    if len(refs) not in (3,5):
        return False
    helpers=(('research_panel_logical.py','logical_reader_sha256'),('research_panel_delta.py','delta_owner_sha256'))
    if len(refs)==3:
        # Old ordinary-Parquet generations have the original three refs. A
        # logical generation cannot drop its extra source identities.
        if any(key in contract for _,key in helpers):return False
    else:
        for ref,(name,key) in zip(refs[3:],helpers):
            expected=Path(__file__).with_name(name)
            if ref.get('path')!=str(expected) or contract.get(key)!=ref.get('sha256'):
                return False
    for ref in refs:
        _source(ref, owner="generation original code reference")
    current = dict(driver_sha256=DRIVER_SHA, formula_sha256=FORMULA_SHA,
        adapter_sha256=sha(Path(__file__)), input_adapter_sha256=sha(Path(__file__).with_name("research_panel_adjustment_inputs.py")),
        factor_cache_sha256=sha(Path(__file__).with_name("research_panel_factor_cache.py")),
        tdx_adapter_sha256=sha(Path(__file__).with_name("research_panel_tdx_adjustment_inputs.py")),
        user_formula_sha256=USER_FORMULA_SHA, field_contract_sha256=refs[2]["sha256"])
    actual = {key: contract.get(key) for key in _GENERATION_TUPLE_KEYS}
    if (refs[0]["sha256"] != DRIVER_SHA or refs[1]["sha256"] != FORMULA_SHA
            or actual["field_contract_sha256"] != refs[2]["sha256"]):
        return False
    if actual == current:
        return _release_tuple_bound()
    policy_path = Path(__file__).resolve().parents[1] / "contracts/a_share_generation_compatibility.json"
    policy = json.loads(policy_path.read_text())
    if policy.get("schema") != "a_daily_generation_compatibility.v1" or not _release_tuple_bound():
        return False
    for old in policy["accepted_old_generations"]:
        if (actual == old["module_tuple"] and contract.get("generation_id") == old["generation_id"]
                and contract.get("asof_date") == old["target"] and sha(snapshot_path) == old["snapshot_sha256"]
                and contract.get("input_sha256") == old["input_sha256"]):
            for ref in old["immutable_old_modules"]:
                _source(ref, owner="accepted old generation module")
            return True
    return False


def load_snapshot(path: Path, target: int) -> dict:
    """Require explicit complete event coverage, including no-action symbols.

    events use a positive affine transform on prices STRICTLY BEFORE ex_date.
    They must be derived from a bound source (not a fitted chart offset).
    Volume uses the provider's independent backwardA, turnover stays actual.
    """
    if not path.is_file():
        raise QfqGateError(f"ADJUSTMENT_INPUT_MISSING:{path}")
    value = json.loads(path.read_text())
    if value.get("schema") not in {"a_share_qfq_adjustment_input_v1", "a_share_qfq_adjustment_input_research_cache_v1"}:
        raise QfqGateError("ADJUSTMENT_SCHEMA_INVALID")
    if value.get("schema") == "a_share_qfq_adjustment_input_v1" and (
            "research_factor_receipts" in value or any(x.get("source_method") == "RESEARCH_CACHE_CARRY_FORWARD"
                                                       for x in value.get("symbols", {}).values())):
        raise QfqGateError("RESEARCH_CACHE_REQUIRES_TYPED_SCHEMA")
    if value.get("schema") == "a_share_qfq_adjustment_input_research_cache_v1":
        _research_cache_semantics(value, target)
    if value.get("asof_date") != target or value.get("coverage_end_date") != target:
        raise QfqGateError("ADJUSTMENT_ASOF_OR_COVERAGE_STALE")
    if value.get("price_basis") != "QFQ_ASOF" or value.get("volume_basis") != "QFQ_EVENT_VOLUME" or value.get("amount_basis") != "RAW_TURNOVER":
        raise QfqGateError("ADJUSTMENT_BASIS_CONFLICT")
    if not value.get("convention") or not value.get("revision") or not value.get("observed_at"):
        raise QfqGateError("ADJUSTMENT_PROVENANCE_MISSING")
    if not value.get("source_files") or not value.get("symbols"):
        raise QfqGateError("ADJUSTMENT_SOURCE_OR_SYMBOLS_EMPTY")
    for ref in value["source_files"]:
        _source(ref, owner="adjustment")
    legacy = legacy_preservation(value.get("legacy_preservation_policy"))
    legacy_codes = set(value.get("legacy_preservation_codes", []))
    if (not legacy_codes.issubset(legacy.get("codes", []))
            or legacy_codes & (set(value["symbols"]) | set(value.get("original_target_codes", []))
                               | set(value.get("quarantine_symbols", {})))):
        raise QfqGateError("LEGACY_PRESERVATION_OUTSIDE_EXACT_NON_TARGET_POLICY")
    for code, item in value.get("quarantine_symbols", {}).items():
        status = item.get("original_status", {})
        if (not CODE.fullmatch(code) or not item.get("reason") or status.get("classification") != "QUARANTINED"
                or status.get("quarantine") is not True or status.get("target_date_ready") is not False):
            raise QfqGateError(f"QUARANTINE_OUTSIDE_ORIGINAL_SOURCE_POLICY:{code}")
    for code, item in value["symbols"].items():
        if not CODE.fullmatch(code) or item.get("event_coverage_complete") is not True or "events" not in item:
            raise QfqGateError(f"ADJUSTMENT_SYMBOL_COVERAGE_UNCONFIRMED:{code}")
        start = item.get("history_start_date")
        if not isinstance(start, int) or start > target or not item.get("raw_files"):
            raise QfqGateError(f"RAW_HISTORY_BINDING_MISSING:{code}")
        if not isinstance(item.get("publish_roles"), list) or not set(item["publish_roles"]).issubset({"selector", "backtest"}):
            raise QfqGateError(f"PUBLISH_ROLE_BINDING_MISSING:{code}")
        if item.get("history_extension") and (not (value.get("history_extension") or value.get("history_retention_binding")) or item.get("raw_resolution") != HISTORY_RESOLUTION):
            raise QfqGateError(f"HISTORY_SNAPSHOT_POLICY_UNBOUND:{code}")
        dates = []
        for event in item["events"]:
            date, a, b, volume_a = int(event["ex_date"]), float(event["a"]), float(event["b"]), float(event["volume_a"])
            if not np.isfinite([a, b, volume_a]).all() or min(a, volume_a) <= 0 or date > target or date <= start:
                raise QfqGateError(f"ADJUSTMENT_EVENT_INVALID:{code}:{date}")
            dates.append(date)
        if dates != sorted(set(dates)):
            raise QfqGateError(f"ADJUSTMENT_EVENT_ORDER_OR_DUPLICATE:{code}")
        for ref in item["raw_files"]:
            _source(ref, owner=code)
            for component in raw32_segments(ref):
                if "path" in component:
                    _source(component, owner=code)
    return value


def apply_adjustments(raw: pd.DataFrame, events: list[dict], target: int) -> pd.DataFrame:
    out = raw.loc[raw.trade_date.le(target)].copy().sort_values("trade_date").reset_index(drop=True)
    if out.empty or out.trade_date.duplicated().any():
        raise QfqGateError("RAW_HISTORY_EMPTY_OR_DUPLICATED")
    if raw[["open", "high", "low", "close"]].le(0).any().any():
        raise QfqGateError("RAW_PRICE_INVALID")
    out[["vol", "volume"]] = out[["vol", "volume"]].astype(float)
    for event in events:  # chronological composition: the newest event applies last
        before = out.trade_date.lt(int(event["ex_date"]))
        out.loc[before, ["open", "high", "low", "close"]] = (
            out.loc[before, ["open", "high", "low", "close"]] * float(event["a"]) + float(event["b"])
        )
        # Futu supplies its own backwardA for volume. It is not reconstructed
        # as 1/forwardA (the supplied values have independent precision).
        out.loc[before, ["vol", "volume"]] *= float(event["volume_a"])
    prices = out[["open", "high", "low", "close"]]
    if not np.isfinite(prices.to_numpy()).all():
        raise QfqGateError("ADJUSTED_PRICE_INVALID")
    if (out.high.lt(out[["open", "close", "low"]].max(axis=1)) | out.low.gt(out[["open", "close", "high"]].min(axis=1))).any():
        raise QfqGateError("ADJUSTED_OHLC_INVALID")
    return out


def _load(path: Path, expected: str, name: str):
    if sha(path) != expected:
        raise QfqGateError(f"AUTHORITY_SOURCE_DRIFT:{path}")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def authorities(driver_path: Path, formula_path: Path):
    formula = _load(formula_path, FORMULA_SHA, "qfq_original_canonical_formula")
    driver = _load(driver_path, DRIVER_SHA, "qfq_original_daily_driver")
    driver._CANONICAL_FORMULA_MODULE = formula
    return driver, formula


HISTORY_RESOLUTION = "ARCHIVE_PRIMARY_NATIVE_MISSING_AND_TAIL_V2"


def raw32_segments(ref: dict) -> list[dict]:
    """Explicit byte components; physical SHA and concatenated byte SHA differ."""
    if ref.get("kind") != "raw32_components_v1":
        if str(ref.get("kind", "")).startswith("raw32_") or "raw32_segments" in ref or "raw32_sha256" in ref:
            raise QfqGateError("RAW32_COMPONENT_SCHEMA_INVALID")
        return [dict(path=ref["path"], sha256=ref["sha256"])]
    parts = ref.get("raw32_segments")
    if (ref.get("source_role") != "native" or not isinstance(parts, list) or not parts
            or parts[0] != dict(path=ref["path"], sha256=ref["sha256"])
            or not re.fullmatch("[0-9a-f]{64}", str(ref.get("raw32_sha256", "")))):
        raise QfqGateError("RAW32_COMPONENT_SCHEMA_INVALID")
    for part in parts:
        if set(part) == {"path", "sha256"}:
            continue
        if set(part) != {"raw32_hex", "sha256"}:
            raise QfqGateError("RAW32_COMPONENT_SCHEMA_INVALID")
        try:
            payload = bytes.fromhex(part["raw32_hex"])
        except (TypeError, ValueError) as exc:
            raise QfqGateError("RAW32_COMPONENT_HEX_INVALID") from exc
        if len(payload) != 32 or hashlib.sha256(payload).hexdigest() != part["sha256"]:
            raise QfqGateError("RAW32_COMPONENT_INLINE_IDENTITY")
    return parts


def raw32_source_sha(ref: dict) -> str:
    return ref["raw32_sha256"] if ref.get("kind") == "raw32_components_v1" else ref["sha256"]


def raw32_payloads(ref: dict, *, owner: str):
    for part in raw32_segments(ref):
        if "path" in part:
            payload = _source(part, owner=owner).read_bytes()
            if hashlib.sha256(payload).hexdigest() != part["sha256"]:
                raise QfqGateError("RAW32_COMPONENT_CHANGED_DURING_READ:" + owner)
        else:
            payload = bytes.fromhex(part["raw32_hex"])
        if not payload or len(payload) % 32:
            raise QfqGateError("RAW32_COMPONENT_BOUNDARY:" + owner)
        yield payload


def _native_proof_stamp(path: str) -> tuple:
    stat = Path(path).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=8)
def _native_proof_json(path: str, digest: str, observed: tuple) -> dict:
    raw = _source(dict(path=path, sha256=digest), owner="native shared proof").read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest or _native_proof_stamp(path) != observed:
        raise QfqGateError("NATIVE_SHARED_PROOF_CHANGED")
    return json.loads(raw)


def native_proof_json(ref: dict) -> dict:
    return _native_proof_json(ref["path"], ref["sha256"], _native_proof_stamp(ref["path"]))


@lru_cache(maxsize=8)
def _native_sync_rows(path: str, digest: str, observed: tuple) -> dict:
    rows = {}
    for row in _native_proof_json(path, digest, observed)["symbol_reconciliation"]:
        key = int(row["market"]), str(row["symbol"]).zfill(6)
        if key in rows:
            raise QfqGateError("NATIVE_SYNC_DUPLICATE_IDENTITY")
        rows[key] = row
    return rows


@lru_cache(maxsize=4)
def _native_official_package(path: str, digest: str, date: int, observed: tuple):
    from ops._a_share_daily_sync_parts.official_daily_package import OfficialDailyPackage
    package = OfficialDailyPackage(dict(path=path, sha256=digest), date)
    refs = [dict(path=path, sha256=digest), package.package_ref, package.calendar_ref, package.calendar_adapter_ref]
    if tuple(_native_proof_stamp(r["path"]) for r in refs) != observed:
        raise QfqGateError("NATIVE_OFFICIAL_PACKAGE_CHANGED")
    return package


def native_official_package(ref: dict, date: int):
    descriptor = native_proof_json(ref)
    refs = [ref, descriptor["package"], descriptor["calendar"], descriptor["calendar_adapter"]]
    observed = tuple(_native_proof_stamp(r["path"]) for r in refs)
    return _native_official_package(ref["path"], ref["sha256"], date, observed)


def retained_native_source(ref: dict, code: str, previous_snapshot: dict, target: int) -> dict:
    """One skipped official session between a committed source and reactivation.

    No stock/date exception is inferred. The explicit input must bind the
    retained generation's direct parent and its original no-bar source proof.
    """
    try:
        value = native_proof_json(ref)
        previous = native_proof_json(previous_snapshot)
        entry = value["symbols"][code]
        parent = native_proof_json(value["previous_generation"])
        source = native_proof_json(entry["source_generation"])
        original = native_proof_json(entry["source_snapshot"])
        keys = set(_GENERATION_TUPLE_KEYS) | {"input_sha256", "logical_reader_sha256", "delta_owner_sha256", "turnover_input_sha256"}
        for generation, snapshot, snapshot_ref in ((parent, previous, previous_snapshot), (source, original, entry["source_snapshot"])):
            identity = {k: generation[k] for k in keys}
            if "computation_dependency_sha256" in generation:
                identity["computation_dependency_sha256"] = generation["computation_dependency_sha256"]
            if (generation.get("status") != "READY" or generation["adjustment_snapshot"] != snapshot_ref
                    or generation["asof_date"] != snapshot["asof_date"] or generation["input_sha256"] != canonical_sha(snapshot)
                    or generation["generation_id"] != canonical_sha(dict(target=snapshot["asof_date"],
                        baseline_panel_sha256=generation["baseline_panel_sha256"], **identity))):
                raise QfqGateError("RETAINED_NATIVE_GENERATION_CONFLICT:" + code)
        if (value.get("schema") != "qfq_retained_native_recovery_v1" or value.get("target_date") != target
                or value["previous_snapshot"] != previous_snapshot or code not in previous.get("retained_history_codes", [])
                or code in previous.get("symbols", {}) or code in previous.get("quarantine_symbols", {})
                or set(source["candidate_sha256"]) != {"selector", "backtest"}
                or parent["baseline_panel_sha256"] != source["candidate_sha256"]
                or previous["history_retention_binding"] != original["history_retention_binding"]
                or entry["retained_sync_ref"] not in previous["source_files"]):
            raise QfqGateError("RETAINED_NATIVE_SCOPE_CONFLICT:" + code)
        sync_ref = entry["retained_sync_ref"]
        sync = native_proof_json(sync_ref)
        official = sync["official_daily_source"]
        skipped = native_official_package(official["input_ref"], previous["asof_date"])
        # The caller additionally binds this retained date and calendar to
        # the current package's previous session.
        old = original["symbols"][code]
        native = [r for r in old["raw_files"] if r.get("source_role") == "native"]
        market = {"SZ": 0, "SH": 1, "BJ": 2}[code[-2:]]
        row = _native_sync_rows(sync_ref["path"], sync_ref["sha256"], _native_proof_stamp(sync_ref["path"])).get((market, code[:6]), {})
        absent = skipped.rows.get((market, code[:6]))
        no_bar = absent is None or (all(absent[0][k] == 0 for k in ("open", "high", "low"))
                                  and absent[0]["vol"] == 0 and absent[0]["amount"] == 0)
        if (len(native) != 1 or skipped.previous != original["asof_date"]
                or str(sync["target_date"]) != str(previous["asof_date"]) or official["package"] != skipped.package_ref
                or official["previous_session"] != skipped.previous or not no_bar
                or row.get("reason_code") != "TARGET_DATE_MISSING" or row.get("classification") != "QUARANTINED"
                or row.get("quarantine") is not True or row.get("target_date_ready") is not False
                or row.get("last_date_before") != original["asof_date"] or row.get("last_date_after") != original["asof_date"]
                or row.get("source_sha256_before") != raw32_source_sha(native[0]) or row.get("source_sha256_after") != raw32_source_sha(native[0])):
            raise QfqGateError("RETAINED_NATIVE_SKIPPED_SESSION_UNPROVED:" + code)
        return dict(item=old, source_snapshot=entry["source_snapshot"], source_asof=original["asof_date"],
                    retained_asof=previous["asof_date"], calendar=skipped.calendar_ref, calendar_adapter=skipped.calendar_adapter_ref)
    except (KeyError, TypeError, ValueError, StopIteration) as exc:
        raise QfqGateError("RETAINED_NATIVE_BINDING_UNBOUND:" + code) from exc


def validate_native_tail(code: str, item: dict, target: int, driver) -> None:
    """Bind inline suffixes to the original accepted official whole bar."""
    native = [r for r in item["raw_files"] if r.get("source_role") == "native"]
    if not any(r.get("kind") == "raw32_components_v1" for r in native):
        return
    proof = item.get("native_tail_proof", {})
    try:
        previous = native_proof_json(proof["previous_snapshot"])
        old = previous["symbols"][code]
        old_native = next(r for r in old["raw_files"] if r.get("source_role") == "native")
        sync = native_proof_json(proof["sync_ref"])
        package = native_official_package(proof["official_input"], proof["added_dates"][0])
        retained = None
        if proof.get("retained_native_recovery") is not None:
            recovery = native_proof_json(proof["retained_native_recovery"])
            retained = retained_native_source(proof["retained_native_recovery"], code, recovery["previous_snapshot"], package.target)
            if (retained["source_snapshot"] != proof["previous_snapshot"] or retained["item"] != old
                    or retained["retained_asof"] != package.previous or retained["calendar"] != package.calendar_ref
                    or retained["calendar_adapter"] != package.calendar_adapter_ref):
                raise QfqGateError("RETAINED_NATIVE_CURRENT_SESSION_CONFLICT:" + code)
        market = {"SZ": 0, "SH": 1, "BJ": 2}[code[-2:]]
        sync_ref = proof["sync_ref"]
        row = _native_sync_rows(sync_ref["path"], sync_ref["sha256"], _native_proof_stamp(sync_ref["path"])).get((market, code[:6]), {})
        bar, _, shares = package.rows[(market, code[:6])]
        date = package.target
        suffix = driver.DAY_STRUCT.pack(date, *(int(round(float(bar[k]) * 100)) for k in ("open", "high", "low", "close")), float(bar["amount"]), shares, 0)
        expected = raw32_segments(old_native) + [dict(raw32_hex=suffix.hex(), sha256=hashlib.sha256(suffix).hexdigest())]
        if (len(native) != 1 or proof["previous_native_sha256"] != raw32_source_sha(old_native) or proof["previous_asof"] != previous["asof_date"]
                or (retained is None and previous["asof_date"] != package.previous) or proof["added_dates"] != [date] or date > target
                or str(sync["target_date"]) != str(date)
                or row.get("classification") != "ACCEPTED" or row.get("target_date_ready") is not True
                or sync["official_daily_source"]["input_ref"] != package.input_ref
                or sync["official_daily_source"]["package"] != package.package_ref
                or proof["official_package"] != package.package_ref or raw32_segments(native[0]) != expected
                or [r for r in old["raw_files"] if r.get("source_role") != "native"] != [r for r in item["raw_files"] if r.get("source_role") != "native"]):
            raise QfqGateError("NATIVE_TAIL_AUTHORITY_CONFLICT:" + code)
    except (KeyError, TypeError, ValueError, StopIteration, OverflowError) as exc:
        raise QfqGateError("NATIVE_TAIL_AUTHORITY_UNBOUND:" + code) from exc


def resolved_raw_history(code: str, item: dict, target: int, driver) -> pd.DataFrame:
    """Read original whole rows, using the frozen archive-first key policy."""
    parts = []
    history = item.get("raw_resolution") == HISTORY_RESOLUTION
    if item.get("raw_resolution") and not history:
        raise QfqGateError(f"RAW_RESOLUTION_UNSUPPORTED:{code}")
    validate_native_tail(code, item, target, driver)
    for ref in item["raw_files"]:
        path = _source(ref, owner=code)
        if ref.get("kind") == "raw32_components_v1":
            if not history or driver.DAY_STRUCT.size != 32:
                raise QfqGateError("RAW32_COMPONENT_POLICY_CONFLICT:" + code)
            from io import BytesIO
            from types import SimpleNamespace
            payload = b"".join(raw32_payloads(ref, owner=code))
            if hashlib.sha256(payload).hexdigest() != raw32_source_sha(ref):
                raise QfqGateError("RAW32_COMPONENT_LOGICAL_SHA:" + code)
            path = SimpleNamespace(stat=lambda: SimpleNamespace(st_size=len(payload)),
                open=lambda mode: BytesIO(payload), _raw32_cache_key=raw32_source_sha(ref))
        if path.stat().st_size % driver.DAY_STRUCT.size:
            raise QfqGateError(f"RAW_TRAILING_BYTES:{code}:{path}")
        part = driver.read_day_tail(code, path, tail_records=path.stat().st_size // driver.DAY_STRUCT.size)
        if history:
            if ref.get("source_role") not in {"archive", "native"} or ref.get("from_date_exclusive") is not None:
                raise QfqGateError(f"HISTORY_WHOLE_ROW_POLICY_CONFLICT:{code}")
            if part.trade_date.duplicated().any():
                raise QfqGateError(f"HISTORY_SOURCE_DUPLICATE_DATE:{code}")
            part["raw_source_role"] = ref["source_role"]
            part["raw_source_ref_sha256"] = raw32_source_sha(ref)
            part["raw_source_record_index"] = np.arange(len(part))
        elif ref.get("from_date_exclusive") is not None:
            part = part.loc[part.trade_date.gt(int(ref["from_date_exclusive"]))].copy()
        parts.append(part)
    raw = pd.concat(parts, ignore_index=True)
    if history:
        for role in ("archive", "native"):
            if raw.loc[raw.raw_source_role.eq(role), "trade_date"].duplicated().any():
                raise QfqGateError(f"HISTORY_AMBIGUOUS_SOURCE_ROLE:{code}:{role}")
        # Priority chooses a whole row. Native internal gaps and tails both
        # survive; no field-level reconciliation or max-archive-date clipping.
        raw["_priority"] = raw.raw_source_role.map({"archive": 0, "native": 1})
        raw = raw.sort_values(["trade_date", "_priority"], kind="stable").drop_duplicates("trade_date").drop(columns="_priority")
        raw = raw.loc[raw.trade_date.le(target)]
    else:
        fields = ["trade_date", "open", "high", "low", "close", "vol", "amount"]
        if raw[fields].drop_duplicates().trade_date.duplicated().any():
            raise QfqGateError(f"RAW_SOURCE_OVERLAP_CONFLICT:{code}")
        raw = raw.drop_duplicates("trade_date")
    return raw.sort_values("trade_date").reset_index(drop=True)



USER_FORMULA_VERSION = "ACTIVE_MA_USER_20261021_V1"
LEGACY_FORMULA_VERSION = "CANONICAL_V192_BRICK_B3_DOUBLE_BREAKOUT_V1"
USER_FORMULA_COMPONENTS = {
    "B1": "B1", "B2": "B2", "B3": "B3", "breakout": "breakout",
    "breakout_cross_star": "breakout_cross_star", "three_quarter_yin_volume_line": "three_quarter_yin_volume_line",
    "single_needle_under20": "single_needle_under20", "break_prev_low": "didi_break_prev_low",
    "under_yellow": "under_yellow_not_break", "first_fly": "first_fly", "second_fly": "second_fly",
    "white_yellow_death_cross": "white_yellow_death_cross",
}
USER_FORMULA_SIGNAL_FIELDS = tuple("user_v1_" + name for name in (
    *USER_FORMULA_COMPONENTS, "macd_golden_cross", "macd_below_zero_second_gold",
    "macd_above_zero_second_gold", "level1_buy_signal", "level2_buy_signal",
    "hold_yesterday_keyline_daily", "break_yesterday_keyline_daily", "hold_yesterday_keyline_display_asof",
    "break_yesterday_keyline_display_asof", "sell_signal_daily", "sell_signal_display_asof"))


def _user_count_since_reset(golden: pd.Series, reset: pd.Series) -> pd.Series:
    """COUNT(golden, BARSLAST(reset)); COUNT(X,0) counts the whole prefix."""
    cumulative = np.cumsum(golden.fillna(False).to_numpy(dtype=np.int64))
    values, last = [], None
    for i, flag in enumerate(reset.fillna(False).to_numpy(dtype=bool)):
        if flag:
            last = i
        # BARSLAST has no known reset before the first reset; do not invent one.
        if last is None:
            values.append(np.nan)
        elif i == last:
            values.append(int(cumulative[i]))
        else:
            values.append(int(cumulative[i] - cumulative[last]))
    return pd.Series(values, index=golden.index)


def append_user_formula_v1(features: pd.DataFrame, target: int) -> pd.DataFrame:
    """Version the supplied user's labels without changing legacy model fields.

    Price/BBI/white/yellow/J/B123 and equivalent component expressions use the
    pinned original engine's full-prefix numerical convention. The original
    canonical single-cross M2 fields and brick-based primary remain unchanged.
    """
    out = features.copy()
    for name, original in USER_FORMULA_COMPONENTS.items():
        out["user_v1_" + name] = out[original].astype("int8")
    dif, dea = out.macd_dif, out.macd_dea
    golden = dif.gt(dea) & dif.shift(1).le(dea.shift(1))
    above_count = _user_count_since_reset(golden, dea.le(0))
    below_count = _user_count_since_reset(golden, dea.ge(0))
    above = golden & dea.gt(0) & above_count.ge(2)
    below = golden & dea.lt(0) & below_count.eq(2).rolling(21, min_periods=1).sum().eq(1)
    out["user_v1_macd_golden_cross"] = golden.astype("int8")
    out["user_v1_macd_above_zero_second_gold"] = above.astype("int8")
    out["user_v1_macd_below_zero_second_gold"] = below.astype("int8")
    level1 = out.B3.eq(1) | above
    out["user_v1_level1_buy_signal"] = level1.astype("int8")
    out["user_v1_level2_buy_signal"] = ((out.B1.eq(1) | out.B2.eq(1) | out.breakout.eq(1)
        | out.breakout_cross_star.eq(1) | below) & ~level1).astype("int8")
    today = pd.to_numeric(out.trade_date).eq(target)
    hold, broken = out.hold_yesterday_keyline.eq(1), out.break_yesterday_keyline.eq(1)
    out["user_v1_hold_yesterday_keyline_daily"] = hold.astype("int8")
    out["user_v1_break_yesterday_keyline_daily"] = broken.astype("int8")
    out["user_v1_hold_yesterday_keyline_display_asof"] = (today & hold).astype("int8")
    out["user_v1_break_yesterday_keyline_display_asof"] = (today & broken).astype("int8")
    timeless_sell = out.white_yellow_death_cross.eq(1) | out.didi_break_prev_low.eq(1)
    out["user_v1_sell_signal_daily"] = (broken | timeless_sell).astype("int8")
    out["user_v1_sell_signal_display_asof"] = ((today & broken) | timeless_sell).astype("int8")
    return out


def user_formula_schema(schema: pa.Schema) -> pa.Schema:
    """Add nullable versioned labels; retained foreign-market rows remain null."""
    fields = list(schema)
    for name in USER_FORMULA_SIGNAL_FIELDS:
        if name not in schema.names:
            fields.append(pa.field(name, pa.int8(), nullable=True))
    return pa.schema(fields, metadata=schema.metadata)


def rebuild_symbol(code: str, item: dict, target: int, driver) -> pd.DataFrame:
    raw = resolved_raw_history(code, item, target, driver)
    if raw.empty or int(raw.trade_date.min()) != item["history_start_date"]:
        raise QfqGateError(f"RAW_HISTORY_START_MISMATCH:{code}")
    if item.get("compute_start_date") is not None:
        raw = raw.loc[raw.trade_date.ge(item["compute_start_date"])].reset_index(drop=True)
    amount_bits = raw.amount.to_numpy(dtype=np.float32).view(np.uint32)
    malformed = (amount_bits == 0x00400000) & raw.vol.eq(0).to_numpy()
    if malformed.any():
        dates = raw.loc[malformed, "trade_date"].astype(int).tolist()
        raise QfqGateError(f"ORIGINAL_RAW_FIELD_SIGNATURE_QUARANTINED:{code}:{dates[:10]}")
    adjusted = apply_adjustments(raw, item["events"], target)
    features = driver.compute_formula_features(adjusted, 0, {}, driver._NoopLogger(), emit_all_rows=True, xdxr_events=None)
    canonical = driver._compute_canonical_v192_formula(adjusted)
    for column in canonical.columns:
        features[column] = canonical[column].to_numpy()
    # Aggregates from the original canonical build_canonical entry, whose pure
    # partition function emits the component signals.
    features["sell_signal"] = (features.break_yesterday_keyline.eq(1) | features.white_yellow_death_cross.eq(1)
                               | features.macd_top_divergence.eq(1) | features.didi_break_prev_low.eq(1)).astype("int8")
    for n in (120, 250):
        features[f"ma{n}"] = features.close.rolling(n, min_periods=1).mean()
    features["macd_above_zero"] = features.macd_dif.gt(0).astype("int8")
    features["macd_below_zero"] = features.macd_dif.lt(0).astype("int8")
    features["macd_golden_cross"] = (features.macd_dif.gt(features.macd_dea) & features.macd_dif.shift().le(features.macd_dea.shift())).astype("int8")
    features["zge_white_above_yellow"] = features.zge_white_line.gt(features.zge_yellow_line).astype("int8")
    features["close_above_bbi"] = features.close.gt(features.BBI).astype("int8")
    features = driver.append_backtest_provenance_and_tradeability(features, Path("QFQ_FULL_HISTORY"))
    # Tradeability describes observed raw-market activity, including histories
    # where an affine chart adjustment legitimately makes an old price < 0.
    features["tradeable_basic"] = (raw[["open", "high", "low", "close"]].gt(0).all(axis=1)
                                   & raw.amount.gt(0) & raw.vol.gt(0)).to_numpy(dtype="int8")[:len(features)]
    # QFQ closes already include all corporate actions. Original REF(CLOSE,1)
    # means the preceding adjusted close; a second XDXR pre-close is forbidden.
    expected = adjusted.close.shift(1)
    if not np.allclose(features.pre_close, expected, equal_nan=True):
        raise QfqGateError(f"DOUBLE_ADJUSTED_PRE_CLOSE:{code}")
    features["pct_chg_source"] = "qfq_asof_previous_adjusted_close"
    features["source"] = "tdx_vipdoc_qfq_full_history"
    if item.get("history_extension"):
        # Observed bars are not an authenticated listing date. The role schema
        # must explicitly permit this null before any candidate can be written.
        features["bars_since_list"] = None
        for column in ("raw_source_role", "raw_source_ref_sha256", "raw_source_record_index"):
            features[column] = raw[column].to_numpy()
    else:
        features["bars_since_list"] = np.arange(1, len(features) + 1)
    return append_user_formula_v1(features, target)


def _bucket(code: str) -> int:
    return zlib.crc32(code.encode()) % 32


def _checkpoint_stat(path: Path) -> tuple:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class _CurrentBucketView:
    """A logical bucket of the immutable CURRENT file, without a second copy."""
    def __init__(self, path: Path, parquet, stamp: tuple, groups: dict[int, list[str]], index: int):
        self.path, self.parquet, self.stamp = path, parquet, stamp
        self.groups, self.index = groups, index

    def read(self, columns=None) -> pa.Table:
        import pyarrow.compute as pc
        if _checkpoint_stat(self.path) != self.stamp:
            raise QfqGateError("CURRENT_BUCKET_SOURCE_CHANGED:" + str(self.path))
        tables = []
        for group, codes in self.groups.items():
            # Read the original row groups in order, just as the old spool did.
            requested = None if columns is None else list(dict.fromkeys([*columns, "ts_code"]))
            table = self.parquet.read_row_group(group, columns=requested)
            if any(_bucket(code) != self.index for code in codes):
                selected = [code for code in codes if _bucket(code) == self.index]
                table = table.filter(pc.is_in(table["ts_code"], value_set=pa.array(selected)))
            if columns is not None:
                table = table.select(columns)
            tables.append(table)
        if _checkpoint_stat(self.path) != self.stamp:
            raise QfqGateError("CURRENT_BUCKET_SOURCE_CHANGED:" + str(self.path))
        return pa.concat_tables(tables)


def spool_current(path: Path, destination: Path, source_sha256: str) -> dict[int, _CurrentBucketView]:
    """Keep the guarded owner seam, but return read-only CURRENT bucket views.

    The original owner already hashes and binds CURRENT before calling here.
    Index only its symbol column once; never create destination or old buckets.
    Mixed legacy row groups remain supported by exact Arrow filtering.
    """
    import pyarrow.compute as pc
    path = Path(path)
    stamp = _checkpoint_stat(path)
    parquet = pq.ParquetFile(path)
    groups = {}
    for group in range(parquet.num_row_groups):
        codes = pc.unique(parquet.read_row_group(group, columns=["ts_code"])["ts_code"]).to_pylist()
        for index in sorted({_bucket(code) for code in codes}):
            groups.setdefault(index, {})[group] = codes
    if _checkpoint_stat(path) != stamp:
        raise QfqGateError("CURRENT_BUCKET_SOURCE_CHANGED:" + str(path))
    return {index: _CurrentBucketView(path, parquet, stamp, rows, index) for index, rows in groups.items()}


LEGACY_STATIC_FIELDS = frozenset("""raw_code name total_share_10k float_share_10k market_cap_yi float_market_cap_yi turnover_rate_pct finance_source_date list_date tdx_finance_area_code tdx_finance_industry_code tdx_industry_code sw_industry_code static_fundamental_source fundamental_snapshot_note tdx_industry_name is_st_snapshot research_panel_scope candidate_pool_policy minute_data_policy minute_data_output_root minute_data_contract_path minute_data_default_scope minute_data_required_outputs""".split())
LEGACY_RAW_CONTEXT_FIELDS = frozenset("""price_limit_pct_est limit_up_price_est limit_down_price_est is_limit_up_est is_limit_down_est is_one_word_limit_up_est limit_board_count_est limit_down_board_count_est price_limit_source limit_up_approx limit_down_approx""".split())
LEGACY_MARKET_CONTEXT_FIELDS = frozenset("""market_active_stock_count market_up_count market_down_count market_flat_count market_limit_up_count_est market_limit_down_count_est market_max_limit_board_count_est market_total_amount_yi market_context_source""".split())
TURNOVER_CONTEXT_FIELDS = frozenset({"turnover_rate_status", "turnover_rate_volume_source", "turnover_rate_denominator_10k"})
LEGACY_AUX_FIELDS = LEGACY_STATIC_FIELDS | LEGACY_RAW_CONTEXT_FIELDS | LEGACY_MARKET_CONTEXT_FIELDS | TURNOVER_CONTEXT_FIELDS


def field_basis_contract(driver) -> dict:
    result = {name: dict(basis=basis, scope="A", recomputed=False, historical_values="RETAIN_ORIGINAL", new_dates="NULL")
              for fields, basis in ((LEGACY_STATIC_FIELDS, "LEGACY_STATIC_CONTEXT"),
                                    (LEGACY_RAW_CONTEXT_FIELDS, "LEGACY_RAW_CONTEXT"),
                                    (LEGACY_MARKET_CONTEXT_FIELDS, "LEGACY_MARKET_CONTEXT")) for name in sorted(fields)}
    for name in ("turnover_rate_pct", "float_share_10k", *TURNOVER_CONTEXT_FIELDS):
        result[name] = dict(basis="TDX_G4_NATIVE_SHARES_AND_DATED_GBBQ_ORDINARY_FLOAT",
            scope="A", historical_values="RETAIN_ORIGINAL", new_dates="COMPUTE_IF_BOUND_ELSE_NULL",
            historical_PIT=False, free_float=False)
    result["field_contract_version"] = dict(basis="AUTHORITATIVE_LINEAGE_METADATA", scope="A", value=driver.CONTRACT_PROVENANCE_FIELD_DEFAULTS["field_contract_version"])
    return result


def computation_kernel_sha(source: Path) -> str:
    tree = ast.parse(source.read_text())
    names = {"apply_adjustments", "resolved_raw_history", "rebuild_symbol", "authorities", "_load"}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    if {node.name for node in nodes} != names:
        raise QfqGateError("CHECKPOINT_COMPUTATION_KERNEL_MISSING")
    return canonical_sha([ast.dump(node, include_attributes=False) for node in nodes])


def _partial_checkpoint_io_math_sha(path: Path) -> str:
    # Only this batch's I/O/control functions are different. Every formula,
    # adjustment, schema, merge, admission and release-gate definition remains.
    # The retired physical turnover copier never participates in checkpoint math.
    io_functions = {"spool_current", "_checkpoint_stat", "checkpoint_recovery", "_symbol_checkpoint",
                    "run_daily_rebuild", "_partial_checkpoint_io_math_sha", "_partial_checkpoint_recovery",
                    "_partial_checkpoint_file", "build_turnover_overlay_candidate"}
    return canonical_sha([ast.dump(node, include_attributes=False) for node in ast.parse(path.read_text()).body
                          if not (isinstance(node, ast.FunctionDef) and node.name in io_functions)
                          and not (isinstance(node, ast.ClassDef) and node.name == "_CurrentBucketView")])


def _partial_checkpoint_recovery(recovery: dict, snapshot: dict, identity: dict,
                                 baseline: dict, data_root: Path) -> dict:
    """Exact D11 partial computation reuse; keep its true original provenance.

    Retain the existing typed recovery schema so the existing source-closure
    owner still pins every referenced original run/artifact. This explicit mode
    does not relax the original complete/37/38-stock recovery modes.
    """
    old, chunks = recovery.get("source_identity", {}), recovery.get("chunks", {})
    if (snapshot.get("asof_date") != 20261111 or recovery.get("asof_date") != 20261111
            or recovery.get("recovery_scope") != "D11_PARTIAL_IO_ONLY_V1"
            or any(recovery.get(k) != v for k, v in FLAGS.items())
            or recovery.get("baseline_panel_sha256") != baseline
            or set(old) != set(identity)
            or any(old[k] != value for k, value in identity.items() if k != "adapter_sha256")
            or old.get("input_sha256") != canonical_sha(snapshot)
            or not isinstance(chunks, dict) or not 0 < len(chunks) < len(snapshot["symbols"])
            or not set(chunks).issubset(snapshot["symbols"])
            or recovery.get("completed_count") != len(chunks)
            or recovery.get("total_count") != len(snapshot["symbols"])
            or recovery.get("retry_original_quarantined") != []
            or recovery.get("tail_delta") is not None or recovery.get("same_asof_source_repair") is not None):
        raise QfqGateError("PARTIAL_CHECKPOINT_EXACT_D11_INPUT_SCOPE_CONFLICT")
    core = _source(recovery["source_core"], owner="D11 original partial computation source")
    if (recovery["source_core"]["sha256"] != "7b1f6b4ef739c7074cfcb1e4b1fda6910d4c02e70f8bf5bf653aaf696a95ca13"
            or old["adapter_sha256"] != recovery["source_core"]["sha256"]
            or computation_kernel_sha(core) != computation_kernel_sha(Path(__file__))
            or _partial_checkpoint_io_math_sha(core) != _partial_checkpoint_io_math_sha(Path(__file__))):
        raise QfqGateError("PARTIAL_CHECKPOINT_SOURCE_OR_MATH_CHANGED")
    run = Path(recovery["source_run"])
    generation = canonical_sha(dict(target=20261111, baseline_panel_sha256=baseline, **old))
    status_path = run / "stage_status.json"
    if status_path.is_file() and json.loads(status_path.read_text()).get("status") == "ABANDONED":
        raise QfqGateError("PARTIAL_CHECKPOINT_RUN_ABANDONED")
    original = _source(recovery["original_snapshot"], owner="D11 original partial snapshot")
    factor_identity = factor_cache_identity(data_root, 20261111, snapshot)
    if (run.name != "qfq_" + generation[:20] or original != run / "adjustment_input_snapshot.json"
            or json.loads(original.read_text()) != snapshot
            or not factor_identity or recovery.get("factor_cache_identity") != factor_identity):
        raise QfqGateError("PARTIAL_CHECKPOINT_SOURCE_GENERATION_OR_FACTOR_CONFLICT")
    result = {}
    for code, item in chunks.items():
        artifact = _source(item["artifact"], owner="D11 partial artifact " + code)
        receipt_path = _source(item["receipt"], owner="D11 partial receipt " + code)
        if (artifact != run / "symbol_checkpoints" / (code + ".parquet")
                or receipt_path != artifact.with_suffix(".receipt.json")):
            raise QfqGateError("PARTIAL_CHECKPOINT_PATH_CONFLICT:" + code)
        fingerprint = canonical_sha(dict(code=code, item=snapshot["symbols"][code], **old))
        receipt = json.loads(receipt_path.read_text())
        if (receipt.get("checkpoint_id") != fingerprint
                or receipt.get("sha256") != item["artifact"]["sha256"]
                or panel_contract(artifact).get("checkpoint_id") != fingerprint):
            raise QfqGateError("PARTIAL_CHECKPOINT_FINGERPRINT_CONFLICT:" + code)
        result[code] = dict(item, read_only_original=True, verified_stat=_checkpoint_stat(artifact),
                           receipt_verified_stat=_checkpoint_stat(receipt_path))
    return result


def _partial_checkpoint_file(item: dict) -> Path:
    path = Path(item["artifact"]["path"])
    receipt = Path(item["receipt"]["path"])
    if (path.is_symlink() or receipt.is_symlink()
            or _checkpoint_stat(path) != tuple(item["verified_stat"])
            or _checkpoint_stat(receipt) != tuple(item["receipt_verified_stat"])):
        raise QfqGateError("PARTIAL_CHECKPOINT_CHANGED_AFTER_VERIFICATION:" + str(path))
    return path


def checkpoint_recovery(ref: dict | None, snapshot: dict, identity: dict, baseline: dict, data_root: Path,
                        *, tail_delta: dict | None = None, same_asof: dict | None = None) -> dict:
    if not ref:
        return {}
    recovery = json.loads(_source(ref, owner="reviewed checkpoint recovery").read_text())
    if recovery.get('schema')=='qfq_delta_checkpoint_recovery_v1':
        if tail_delta is not None or same_asof is not None:raise QfqGateError('DELTA_RESUME_MODE_CONFLICT')
        from ops.research_panel_delta import load_delta_recovery
        return load_delta_recovery(globals(),recovery,snapshot,identity,baseline,data_root)
    if recovery.get("recovery_scope") is not None:
        if (recovery.get("schema") != "qfq_original_checkpoint_recovery_v1"
                or tail_delta is not None or same_asof is not None):
            raise QfqGateError("PARTIAL_CHECKPOINT_RECOVERY_MODE_CONFLICT")
        return _partial_checkpoint_recovery(recovery, snapshot, identity, baseline, data_root)
    old = recovery["source_identity"]
    if (recovery.get("schema") != "qfq_original_checkpoint_recovery_v1"
            or any(old.get(k) != v for k, v in identity.items() if k not in {"adapter_sha256", "turnover_input_sha256"})
            or recovery.get("baseline_panel_sha256") != baseline):
        raise QfqGateError("CHECKPOINT_RECOVERY_INPUT_OR_FORMULA_CHANGED")
    original_snapshot = _source(recovery["original_snapshot"], owner="original prepared input snapshot")
    if json.loads(original_snapshot.read_text()) != snapshot or factor_cache_identity(data_root, snapshot["asof_date"], snapshot) != recovery["factor_cache_identity"]:
        raise QfqGateError("CHECKPOINT_RECOVERY_INPUT_OR_FACTOR_CACHE_CHANGED")
    old_source = _source(recovery["source_core"], owner="original chunk computation source")
    if old["adapter_sha256"] != recovery["source_core"]["sha256"] or computation_kernel_sha(old_source) != computation_kernel_sha(Path(__file__)):
        raise QfqGateError("CHECKPOINT_RECOVERY_COMPUTATION_CHANGED")
    run = Path(recovery["source_run"])
    old_generation = canonical_sha(dict(target=snapshot["asof_date"], baseline_panel_sha256=baseline, **old))
    if run.name != "qfq_" + old_generation[:20] or json.loads((run / "adjustment_input_snapshot.json").read_text()) != snapshot:
        raise QfqGateError("CHECKPOINT_RECOVERY_SOURCE_GENERATION_CONFLICT")
    chunks, retry = recovery["chunks"], set(recovery["retry_original_quarantined"])
    if same_asof is not None:
        binding = same_asof.get("binding_ref")
        if (same_asof.get("schema") != "qfq_same_asof_source_repair_v1"
                or not isinstance(binding, dict) or recovery.get("same_asof_source_repair") != binding
                or tail_delta is not None or recovery.get("tail_delta") is not None or retry
                or not isinstance(same_asof.get("codes"), dict) or len(same_asof["codes"]) != 38
                or set(chunks) != set(same_asof["codes"])):
            raise QfqGateError("CHECKPOINT_RECOVERY_EXACT38_SAME_ASOF_SCOPE_CONFLICT")
        _source(binding, owner="validated same-asof checkpoint scope")
    elif tail_delta is not None:
        binding = tail_delta.get("binding_ref")
        tail_codes = tail_delta.get("codes")
        if (tail_delta.get("schema") != "qfq_native_tail_delta_v2"
                or not isinstance(tail_codes, dict) or len(tail_codes) != 37
                or not set(tail_codes).issubset(snapshot["symbols"])
                or not isinstance(binding, dict) or recovery.get("tail_delta") != binding
                or retry or set(chunks) != set(tail_codes)):
            raise QfqGateError("CHECKPOINT_RECOVERY_EXACT37_TAIL_SCOPE_CONFLICT")
        # The caller passes the result of tail_delta_binding, not a new scope.
        bound_tail = json.loads(_source(binding, owner="validated tail checkpoint scope").read_text())
        if bound_tail != {k: v for k, v in tail_delta.items() if k != "binding_ref"}:
            raise QfqGateError("CHECKPOINT_RECOVERY_TAIL_BINDING_CHANGED")
    elif (recovery.get("tail_delta") is not None or recovery.get("same_asof_source_repair") is not None or set(chunks) & retry
            or set(chunks) | retry != set(snapshot["symbols"])
            or not retry.issubset(snapshot.get("original_quarantine_eligible", {}))):
        raise QfqGateError("CHECKPOINT_RECOVERY_SYMBOL_COVERAGE_CONFLICT")
    paths = set()
    for code, item in chunks.items():
        path = _source(item["artifact"], owner="recovered chunk " + code)
        receipt_path = _source(item["receipt"], owner="recovered chunk receipt " + code)
        if path != run / "symbol_checkpoints" / (code + ".parquet") or receipt_path != path.with_suffix(".receipt.json") or str(path) in paths:
            raise QfqGateError("CHECKPOINT_RECOVERY_MAPPING_CONFLICT:" + code)
        paths.add(str(path))
        fingerprint = canonical_sha(dict(code=code, item=snapshot["symbols"][code], **old))
        receipt = json.loads(receipt_path.read_text())
        if receipt.get("checkpoint_id") != fingerprint or panel_contract(path).get("checkpoint_id") != fingerprint or receipt.get("sha256") != item["artifact"]["sha256"]:
            raise QfqGateError("CHECKPOINT_RECOVERY_FINGERPRINT_CONFLICT:" + code)
    return chunks


def merge_rebuilt(old: pd.DataFrame, rebuilt: pd.DataFrame, *, role: str, driver, history_extension: bool = False) -> pd.DataFrame:
    """Replace every old affected OHLC/formula row; retain historical metadata."""
    rebuilt = rebuilt.copy()
    # This is lineage metadata from the pinned original authoritative contract,
    # not a numerical formula input and never an old-row price fallback.
    rebuilt["field_contract_version"] = driver.CONTRACT_PROVENANCE_FIELD_DEFAULTS["field_contract_version"]
    if old.empty:
        if history_extension:
            for column in (set(rebuilt) & LEGACY_AUX_FIELDS) | {"bars_since_list"}:
                rebuilt[column] = None
        return rebuilt
    if old.trade_date.duplicated().any():
        raise QfqGateError(f"CURRENT_DUPLICATE_KEYS:{role}")
    old = old.copy()
    old["trade_date"] = pd.to_numeric(old.trade_date).astype(int)
    source = rebuilt.set_index("trade_date")
    if not set(old.trade_date).issubset(source.index):
        missing = sorted(set(old.trade_date) - set(source.index))
        raise QfqGateError(f"RAW_HISTORY_KEYS_MISSING:{role}:{missing[:10]}")
    fresh = (source if history_extension else source.loc[source.index >= int(old.trade_date.min())]).reset_index()
    preserved = old.set_index("trade_date")
    # Formula fields are generated only by original authorities; other historic
    # data retain their original per-row values rather than latest-row backfill.
    for column in old.columns:
        if column not in fresh.columns:
            if column not in LEGACY_AUX_FIELDS:
                raise QfqGateError(f"FORMULA_RECOMPUTATION_MISSING:{role}:{column}")
            # Preserve only explicitly classified, non-target legacy context.
            # No latest-row fill for a new date, including numeric auxiliaries.
            fresh[column] = fresh.trade_date.map(preserved[column])
    if history_extension:
        for column in (set(fresh) & LEGACY_AUX_FIELDS) | {"bars_since_list"}:
            fresh[column] = fresh.trade_date.map(preserved[column]) if column in preserved else None
    return fresh


def _panel_symbols(path: Path) -> set[str]:
    values = set()
    for batch in pq.ParquetFile(path).iter_batches(columns=["ts_code"], batch_size=131072):
        values.update(str(v) for v in batch.column(0).unique().to_pylist())
    return values


def _table(frame: pd.DataFrame, schema: pa.Schema, driver, role: str, *, history_extension: bool = False) -> pa.Table:
    # No original formula field is silently default-filled with zero.
    missing = [f.name for f in schema if f.name not in frame and f.name not in LEGACY_AUX_FIELDS]
    if missing:
        raise QfqGateError(f"UNCOMPUTED_FORMULA_FIELDS:{role}:{missing}")
    nullable_context = LEGACY_AUX_FIELDS | ({"bars_since_list"} if history_extension else set())
    for field in schema:
        if field.name in nullable_context:
            values = frame[field.name] if field.name in frame else pd.Series([None] * len(frame))
            if history_extension and values.isna().any() and not field.nullable:
                raise QfqGateError(f"HISTORY_CONTEXT_NOT_NULLABLE:{role}:{field.name}")
    table = driver.build_table_for_schema(frame, schema, role)[0]
    # The legacy driver fills nullable ints/bools with 0/False. That would
    # fabricate auxiliary context on new dates; preserve its explicit nulls.
    for field in schema:
        if field.name in nullable_context:
            values = frame[field.name] if field.name in frame else pd.Series([None] * len(frame))
            table = table.set_column(schema.get_field_index(field.name), field, pa.Array.from_pandas(values, type=field.type))
    return table


def _overlay_turnover_table(table: pa.Table, overlay, schema: pa.Schema) -> tuple[pa.Table, dict]:
    """Fill matching null turnover keys; leave all other source values intact."""
    for field in schema:
        if field.name not in table.schema.names:
            table = table.append_column(field, pa.nulls(len(table), type=field.type))
    codes, dates = table["ts_code"].to_pylist(), table["trade_date"].to_pylist()
    names = ("turnover_rate_pct", "float_share_10k", "turnover_rate_status",
             "turnover_rate_volume_source", "turnover_rate_denominator_10k")
    values = {name: table[name].to_pylist() for name in names}
    market_types = table["market_type"].to_pylist() if "market_type" in table.schema.names else [None] * len(table)

    def market_scope(code, market_type):
        if isinstance(code, str) and code.endswith((".SH", ".SZ")):
            return "A_SHARE"
        if isinstance(code, str) and code.endswith(".BJ"):
            return "BJ"
        if isinstance(code, str) and code.endswith(".HK_CONNECT"):
            return "HK_CONNECT"
        if (isinstance(code, str) and code.endswith(".HK_FUND")) or market_type == "HK_FUND":
            return "HK_FUND"
        if (isinstance(code, str) and code.endswith(".HK")) or market_type == "HK":
            return "HK"
        return "OTHER"

    scope_names = ("A_SHARE", "BJ", "HK", "HK_CONNECT", "HK_FUND", "OTHER")
    scopes = [market_scope(code, kind) for code, kind in zip(codes, market_types)]
    scope_counts = dict.fromkeys(scope_names, 0)
    for scope in scopes:
        scope_counts[scope] += 1
    groups = {}
    for pos, (code, date) in enumerate(zip(codes, dates)):
        if isinstance(code, str) and CODE.fullmatch(code):
            groups.setdefault(code, {}).setdefault(int(date), []).append(pos)
    # Count the baseline's old values even if the overlay has no row for that
    # key. Those values are still preserved by copying the original table.
    stats = dict(matched_existing_keys=0,
                 preserved_non_null=sum(not pd.isna(value) for value in values["turnover_rate_pct"]),
                 filled=0, unknown=0)
    for scope in scope_names:
        stats["baseline_rows_" + scope] = scope_counts[scope]
        stats["matched_existing_keys_" + scope] = 0
        stats["filled_" + scope] = 0
        stats["unknown_" + scope] = 0
    for code, positions in groups.items():
        patch = overlay.for_code(code)
        if patch.empty:
            continue
        for item in patch.itertuples(index=False):
            for pos in positions.get(int(item.trade_date), []):
                stats["matched_existing_keys"] += 1
                stats["matched_existing_keys_" + scopes[pos]] += 1
                old = values["turnover_rate_pct"][pos]
                if old is not None and not (isinstance(old, float) and math.isnan(old)):
                    continue
                rate = item.turnover_rate_pct
                values["turnover_rate_status"][pos] = str(item.turnover_status)
                values["turnover_rate_volume_source"][pos] = None if pd.isna(item.volume_source) else str(item.volume_source)
                if pd.isna(rate):
                    stats["unknown"] += 1
                    stats["unknown_" + scopes[pos]] += 1
                    continue
                denominator = float(item.turnover_float_share_10k)
                values["turnover_rate_pct"][pos] = float(rate)
                values["turnover_rate_denominator_10k"][pos] = denominator
                original_float = values["float_share_10k"][pos]
                if original_float is None or (isinstance(original_float, float) and math.isnan(original_float)):
                    values["float_share_10k"][pos] = denominator
                stats["filled"] += 1
                stats["filled_" + scopes[pos]] += 1
    for name in names:
        i = schema.get_field_index(name)
        table = table.set_column(i, schema.field(i), pa.Array.from_pandas(values[name], type=schema.field(i).type))
    return table.replace_schema_metadata(schema.metadata), stats


def build_turnover_overlay_candidate(*, overlay_ref: dict, panels: dict[str, Path], output_root: Path) -> dict:
    """The historical turnover copier would create a second full pair."""
    raise QfqGateError("PHYSICAL_PANEL_MATERIALIZATION_DISABLED")


def history_extension_binding(ref: dict, *, data_root: Path, return_root: Path,
                              pointers: dict[str, Path], publish: bool) -> dict:
    """Fail closed before locks/writes; history runs only in an isolated root."""
    if publish:
        raise QfqGateError("HISTORY_EXTENSION_PUBLICATION_FORBIDDEN")
    value = json.loads(_source(ref, owner="history extension contract").read_text())
    if (value.get("schema") != "qfq_shared_history_extension_v1" or value.get("historical_PIT") is not False
            or value.get("maximum_claim") != "DIRECTION_ONLY" or set(value.get("roles", {})) != {"selector", "backtest"}):
        raise QfqGateError("HISTORY_EXTENSION_CONTRACT_INVALID")
    # Array refs are optional when the source uses no archive or extra evidence.
    for name in ("archive_refs", "accepted_evidence"):
        value.setdefault(name, [])
        if not isinstance(value[name], list):
            raise QfqGateError("HISTORY_EXTENSION_REFERENCE_LIST_INVALID:" + name)
    root = Path(value["isolation_root"]).resolve()
    for path in [data_root, return_root, *pointers.values()]:
        if not Path(path).resolve().is_relative_to(root) or Path(path).resolve() == root:
            raise QfqGateError(f"HISTORY_EXTENSION_PATH_OUTSIDE_ISOLATION:{path}")
    if set(pointers) != {"selector", "backtest"}:
        raise QfqGateError("HISTORY_EXTENSION_DUAL_ROLE_REQUIRED")
    for role, binding in value["roles"].items():
        path = _source(binding["panel"], owner="history baseline " + role)
        pointer_target = Path(pointers[role].read_text(encoding="utf-8-sig").strip())
        baseline_contract = panel_contract(path)
        if pointer_target != path or baseline_contract.get("generation_id") != value["baseline_generation_id"]:
            raise QfqGateError(f"HISTORY_BASELINE_ROLE_GENERATION_CONFLICT:{role}")
        # The independent extractor must bind ordered fields, type/nullability,
        # and both key sets. They are role-specific, not a shared 5533 mask.
        if not binding.get("key_sha256") or not binding.get("schema_sha256") or "sidecars" not in binding:
            raise QfqGateError(f"HISTORY_BASELINE_KEY_SCHEMA_UNBOUND:{role}")
        if baseline_contract.get("quarantine_manifest_path"):
            quarantine = _source(value["quarantine_manifest"], owner="baseline same-generation quarantine")
            prior = json.loads(quarantine.read_text())
            expected_sidecar = prior.get("artifacts", {}).get(role, {})
            if (str(quarantine) != baseline_contract["quarantine_manifest_path"]
                    or prior.get("generation_id") != value["baseline_generation_id"]
                    or not expected_sidecar.get("sha256")
                    or not any(all(ref.get(k) == expected_sidecar.get(k) for k in ("path", "sha256")) for ref in binding["sidecars"])):
                raise QfqGateError(f"HISTORY_BASELINE_SIDECAR_MEMBERSHIP_UNBOUND:{role}")
        for sidecar in binding["sidecars"]:
            side = _source(sidecar, owner="history baseline sidecar " + role)
            metadata = pq.ParquetFile(side).schema_arrow.metadata or {}
            side_meta = json.loads(metadata.get(b"quarantine_contract", b"{}"))
            if side_meta.get("generation_id") != value["baseline_generation_id"]:
                raise QfqGateError(f"HISTORY_SIDECAR_GENERATION_CONFLICT:{role}")
    return {**value, "binding_ref": ref}


def history_role_identity(path: Path) -> dict:
    """Bounded per-role key/footer identity, executed only after registration."""
    schema = pq.ParquetFile(path).schema_arrow
    ordered_schema = [dict(name=f.name, type=str(f.type), nullable=f.nullable) for f in schema]
    digest, rows = hashlib.sha256(), 0
    # This digest binds the actual artifact's ordered keys. Old-key set
    # containment is independently enforced in the existing spool/merge gates.
    for batch in pq.ParquetFile(path).iter_batches(columns=["ts_code", "trade_date"]):
        for code, date in zip(batch.column(0).to_pylist(), batch.column(1).to_pylist()):
            digest.update(json.dumps([str(code), int(date)], separators=(",", ":")).encode() + b"\n")
            rows += 1
    return dict(key_sha256=digest.hexdigest(), schema_sha256=canonical_sha(ordered_schema), rows=rows)


def generation_identity(snapshot: dict, driver_path: Path, formula_path: Path, contract_csv: Path, *, input_root: Path | None = None) -> dict:
    from types import SimpleNamespace
    from ops.research_qfq_dependency_identity import computation_dependencies, observe_generation
    dependencies = computation_dependencies(SimpleNamespace(__file__=__file__),
        dict(driver_path=driver_path, formula_path=formula_path, contract_csv=contract_csv),
        snapshot=snapshot, runtime_root=input_root)
    observe_generation(snapshot, dependencies)
    return dict(computation_dependency_sha256=canonical_sha(dependencies), input_sha256=canonical_sha(snapshot), driver_sha256=sha(driver_path), formula_sha256=sha(formula_path),
                adapter_sha256=sha(Path(__file__)), input_adapter_sha256=sha(Path(__file__).with_name("research_panel_adjustment_inputs.py")),
                factor_cache_sha256=sha(Path(__file__).with_name("research_panel_factor_cache.py")),
                tdx_adapter_sha256=sha(Path(__file__).with_name("research_panel_tdx_adjustment_inputs.py")),
                field_contract_sha256=sha(contract_csv), user_formula_sha256=USER_FORMULA_SHA,
                logical_reader_sha256=sha(Path(__file__).with_name('research_panel_logical.py')),
                delta_owner_sha256=sha(Path(__file__).with_name('research_panel_delta.py')))


def refresh_due(data_root: Path, target: int, max_age_hours: int = 6) -> bool:
    root = input_path(data_root).parent
    existing_snapshot = input_path(data_root)
    if existing_snapshot.is_file():
        value = json.loads(existing_snapshot.read_text())
        if value.get("schema") == "a_share_qfq_adjustment_input_research_cache_v1" and value.get("asof_date") == target:
            _research_cache_semantics(value, target)
            return False
    binding = root / "qfq_factor_cache_binding.json"
    cache_root = Path(json.loads(binding.read_text())["path"]) if binding.is_file() else root / "futu_rehab"
    checkpoint = cache_root / str(target) / "checkpoint.json"
    try:
        payload = json.loads(checkpoint.read_text())
        timestamps = [datetime.fromisoformat(item["queried_at"]) for item in payload["symbols"].values() if item.get("status") in ("OK", "EMPTY")]
        completed = min(timestamps) if timestamps else datetime.fromisoformat(payload["completed_at"])
        return (datetime.now(timezone.utc) - completed).total_seconds() > max_age_hours * 3600
    except (OSError, ValueError, KeyError, TypeError):
        return True


def panel_contract(path: Path) -> dict:
    raw = (pq.ParquetFile(path).schema_arrow.metadata or {}).get(META_KEY)
    return json.loads(raw) if raw else {}


def factor_cache_identity(data_root: Path, target: int, snapshot: dict) -> str | None:
    """Bind relevant cached semantic states, excluding requery timestamps.

    A new successful response must also belong to the normalized input's
    bound sources. This prevents pinning a revised cache beside an old input
    while a long price rebuild is still running.
    """
    if snapshot.get("schema") == "a_share_qfq_adjustment_input_research_cache_v1":
        return _research_cache_semantics(snapshot, target)
    if snapshot.get("history_extension"):
        # Offline history binds immutable original metadata, not a concurrently
        # refreshed live daily checkpoint with a different membership/window.
        history = json.loads(_source(snapshot["history_extension"], owner="offline history cache identity").read_text())
        metadata = _source(history["adjustment_metadata"], owner="bound offline factor receipts")
        return sha(metadata)
    root = input_path(data_root).parent
    binding = root / "qfq_factor_cache_binding.json"
    cache_root = Path(json.loads(binding.read_text())["path"]) if binding.is_file() else root / "futu_rehab"
    checkpoint = cache_root / str(target) / "checkpoint.json"
    if not checkpoint.is_file():
        return None
    cache = json.loads(checkpoint.read_text())
    if not isinstance(cache, dict) or cache.get("asof_date") != target or not isinstance(cache.get("symbols"), dict):
        raise QfqGateError("LATEST_FACTOR_CACHE_SCHEMA_OR_ASOF_INVALID")
    source_hashes = {ref["sha256"] for ref in snapshot["source_files"]}
    relevant = dict(snapshot["symbols"])
    for code, item in snapshot.get("quarantine_symbols", {}).items():
        if item.get("factor_evidence"):
            relevant[code] = item
    semantic = {}
    for code, item in sorted(relevant.items()):
        state = cache["symbols"].get(code)
        if not isinstance(state, dict):
            raise QfqGateError(f"LATEST_FACTOR_CACHE_CODE_MISSING:{code}")
        status = state.get("status")
        if status in ("OK", "EMPTY"):
            ref = state["response"]
            _source(ref, owner=f"latest factor cache {code}")
            if ref["sha256"] not in source_hashes:
                raise QfqGateError(f"LATEST_FACTOR_RESPONSE_NOT_IN_NORMALIZED_INPUT:{code}")
            semantic[code] = dict(status=status, response_sha256=ref["sha256"])
        elif status == "UNSUPPORTED_MARKET" and item.get("source_method") == "TDX_OFFICIAL_TERMS_BOUND_CONVERSION":
            ref = state["response"]
            _source(ref, owner=f"latest unsupported factor cache {code}")
            semantic[code] = dict(status=status, response_sha256=ref["sha256"])
        else:
            evidence = item.get("factor_evidence", {})
            if status == "UNSUPPORTED_MARKET" and evidence.get("status") == status:
                ref = state["response"]
                _source(ref, owner=f"latest quarantined factor cache {code}")
                if ref["sha256"] != evidence.get("response", {}).get("sha256"):
                    raise QfqGateError(f"LATEST_FACTOR_QUARANTINE_RESPONSE_CHANGED:{code}")
                semantic[code] = dict(status=status, response_sha256=ref["sha256"])
                continue
            if status != "ERROR" or evidence.get("status") != status or not state.get("error") or state.get("error") != evidence.get("error"):
                raise QfqGateError(f"LATEST_FACTOR_CACHE_STATE_INVALID_OR_CHANGED:{code}:{status}")
            semantic[code] = dict(status=status, error=state["error"])
    return canonical_sha(semantic)


def turnover_source_watch(data_root: Path, tdx_root: Path, target: int, turnover) -> list[dict]:
    """Stat the bound inputs and missing-input locations for same-day reuse."""
    root = input_path(data_root).parent
    sync = tdx_root.parent / "receipts/a_sync_authority" / str(target) / "summary.json"
    paths = {Path(__file__).with_name("research_panel_turnover.py"), sync,
             root / "qfq_tdx_official_source.json", root / "official_gbbq",
             root / "official_gbbq/capture_receipts"}
    if sync.is_file():
        try:
            source = json.loads(sync.read_text()).get("official_daily_source", {})
            for key in ("package", "input_ref"):
                if source.get(key, {}).get("path"):
                    paths.add(Path(source[key]["path"]))
        except (OSError, ValueError, TypeError, AttributeError):
            pass  # The sync file itself remains watched and input stays null.
    if turnover.binding:
        descriptor = turnover.binding["gbbq"]
        for key in ("capture", "raw", "archive", "parser", "category_policy", "derived_parquet", "derived_receipt"):
            paths.add(Path(descriptor[key]["path"]))
    return [dict(path=str(path), exists=path.exists(),
                 size=path.stat().st_size if path.exists() else None,
                 mtime_ns=path.stat().st_mtime_ns if path.exists() else None)
            for path in sorted(paths)]


def turnover_watch_unchanged(watch: list[dict]) -> bool:
    for ref in watch:
        path = Path(ref["path"])
        if path.exists() != ref["exists"]:
            return False
        if ref["exists"]:
            stat = path.stat()
            if stat.st_size != ref["size"] or stat.st_mtime_ns != ref["mtime_ns"]:
                return False
    return True


def pointer_ready(selector_pointer: Path, target: int, snapshot_path: Path) -> bool:
    """Cheap scheduler check: changed event cache bytes invalidate same-date READY.

    Full byte binding (including raw sources) is repeated inside the write lock.
    Stat checks here detect normal TDX appends/revisions without hashing GB/minute.
    """
    try:
        if os.environ.get("RESEARCH_PANEL_QFQ_REFRESH_FACTORS") == "1" or refresh_due(selector_pointer.parent.parent, target):
            return False
        current = Path(selector_pointer.read_text(encoding="utf-8-sig").strip())
        contract = panel_contract(current)
        snapshot = json.loads(snapshot_path.read_text())
        if contract.get("asof_date") != target or contract.get("snapshot_file_sha256") != sha(snapshot_path):
            return False
        if not _generation_tuple_compatible(contract, snapshot_path):
            return False
        backtest_pointer = selector_pointer.parent.parent / "backtest_panel_interface_current/CURRENT_BACKTEST_BASE_PANEL.txt"
        backtest = Path(backtest_pointer.read_text(encoding="utf-8-sig").strip())
        if panel_contract(backtest).get("generation_id") != contract.get("generation_id"):
            return False
        readiness = json.loads(snapshot_path.with_name("qfq_readiness.json").read_text())
        if readiness.get("generation_id") != contract.get("generation_id"):
            return False
        if not readiness.get("turnover_watch") or not turnover_watch_unchanged(readiness["turnover_watch"]):
            return False
        cache_identity = factor_cache_identity(selector_pointer.parent.parent, target, snapshot)
        if not cache_identity or readiness.get("factor_cache_identity") != cache_identity:
            return False
        for ref in readiness["code_refs"]:
            if sha(Path(ref["path"])) != ref["sha256"]:
                return False
        for ref in readiness["source_stats"]:
            stat = Path(ref["path"]).stat()
            if stat.st_size != ref["size"] or stat.st_mtime_ns != ref["mtime_ns"]:
                return False
        return snapshot.get("asof_date") == target
    except (OSError, ValueError, KeyError, TypeError, AttributeError, QfqGateError):
        return False


@contextmanager
def publication_lock(data_root: Path):
    path = data_root / "runtime/cache/data_layer_daily_formula_increment_update_v1/qfq_publish.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise QfqGateError("QFQ_OWNER_ALREADY_ACTIVE") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def baseline_binding(pointers: dict[str, Path]) -> dict:
    before = {role: path.read_bytes() for role, path in pointers.items()}
    result = dict(schema="qfq_expected_current_v1", roles={role: dict(pointer_path=str(pointers[role]),
                  pointer_sha256=hashlib.sha256(value).hexdigest(), target_path=value.decode("utf-8-sig").strip(),
                  target_sha256=sha(Path(value.decode("utf-8-sig").strip()))) for role, value in before.items()})
    if any(path.read_bytes() != before[role] for role, path in pointers.items()):
        raise QfqGateError("CURRENT_CHANGED_WHILE_BINDING_BASELINE")
    return result


def check_baseline(pointers: dict[str, Path], binding: dict) -> None:
    if binding.get("schema") != "qfq_expected_current_v1" or baseline_binding(pointers) != binding:
        raise QfqGateError("EXPECTED_OLD_CURRENT_OR_TARGET_HASH_CONFLICT")


def publish_pair(pointers: dict[str, Path], candidates: dict[str, Path], expected: dict[str, bytes], journal: Path,
                 expected_baseline: dict | None = None) -> None:
    """Same original paired publication, durable backups and bounded rollback.

    Two filesystem files cannot be atomically replaced for uncooperating readers.
    The journal preserves that limitation and permits crash recovery by owner.
    """
    from ops.research_panel_logical import validate_closure
    for path in candidates.values():
        validate_closure(path)
    if expected_baseline is not None:
        check_baseline(pointers, expected_baseline)
    for role, pointer in pointers.items():
        if pointer.read_bytes() != expected[role]:
            raise QfqGateError(f"CURRENT_CHANGED_DURING_BUILD:{role}")
    record = dict(status="PREPARED", pointers={r: str(p) for r, p in pointers.items()},
                  before_base64={r: base64.b64encode(b).decode() for r, b in expected.items()},
                  after={r: str(p) + "\n" for r, p in candidates.items()})
    _json(journal, record)
    try:
        for role in ("selector", "backtest"):
            _write(pointers[role], record["after"][role].encode())
        for role, pointer in pointers.items():
            if pointer.read_bytes() != record["after"][role].encode():
                raise QfqGateError(f"POINTER_READBACK_FAILED:{role}")
        _json(journal, {**record, "status": "COMMITTED"})
    except BaseException:
        for role, pointer in pointers.items():
            # Do not overwrite a third party's intervening publication.
            now = pointer.read_bytes()
            if now not in (expected[role], record["after"][role].encode()):
                raise QfqGateError(f"ROLLBACK_CONCURRENT_POINTER_CONFLICT:{role}")
            _write(pointer, expected[role])
        _json(journal, {**record, "status": "ROLLED_BACK"})
        raise


def recover_pair(journal: Path, pointers: dict[str, Path]) -> None:
    if not journal.is_file():
        return
    record = json.loads(journal.read_text())
    if record.get("status") != "PREPARED":
        return
    if record.get("pointers") != {r: str(p) for r, p in pointers.items()}:
        raise QfqGateError("RECOVERY_POINTER_SCOPE_CONFLICT")
    for role, pointer in pointers.items():
        before = base64.b64decode(record["before_base64"][role])
        if pointer.read_bytes() not in (before, record["after"][role].encode()):
            raise QfqGateError(f"RECOVERY_CONCURRENT_POINTER_CONFLICT:{role}")
    for role, pointer in pointers.items():
        _write(pointer, base64.b64decode(record["before_base64"][role]))
    _json(journal, {**record, "status": "ROLLED_BACK_AFTER_INTERRUPTION"})


def verify_display_oracle(oracle: dict, output: Path, identity: dict, target: int) -> None:
    """Independent displayed precision gate, never a tolerance/offset fit."""
    if oracle.get("asof_date") != target or oracle.get("input_sha256") != identity["input_sha256"]:
        raise QfqGateError("FUTU_ORACLE_ASOF_OR_INPUT_MISMATCH")
    rows = oracle.get("rows", [])
    if not oracle.get("observed_at") or not oracle.get("source_files"):
        raise QfqGateError("FUTU_ORACLE_PROVENANCE_MISSING")
    for ref in oracle["source_files"]:
        _source(ref, owner="Futu independent oracle")
    if {r.get("ts_code") for r in rows} != {"002612.SZ", "001283.SZ"}:
        raise QfqGateError("FUTU_ORACLE_TWO_SYMBOL_COVERAGE_MISSING")
    for code in ("002612.SZ", "001283.SZ"):
        dates = oracle.get("required_dates", {}).get(code, [])
        actual = [r["trade_date"] for r in rows if r["ts_code"] == code]
        if target not in dates or len(set(dates)) < 2 or set(actual) != set(dates) or len(actual) != len(set(actual)):
            raise QfqGateError(f"FUTU_ORACLE_RECENT_SIGNAL_DATES_MISSING:{code}")
    for row in rows:
        date_type = pq.ParquetFile(output).schema_arrow.field("trade_date").type
        date = str(row["trade_date"]) if pa.types.is_string(date_type) or pa.types.is_large_string(date_type) else int(row["trade_date"])
        frame = pq.read_table(output, filters=[("ts_code", "=", row["ts_code"]), ("trade_date", "=", date)]).to_pandas()
        if len(frame) != 1:
            raise QfqGateError(f"FUTU_ORACLE_KEY_MISSING:{row['ts_code']}:{row['trade_date']}")
        for column in ("BBI", "zge_white_line", "zge_yellow_line", "J"):
            if format(float(frame.iloc[0][column]), ".3f") != str(row[column]):
                raise QfqGateError(f"PROVIDER_CONVENTION_CONFLICT:{row['ts_code']}:{row['trade_date']}:{column}")
        for column in ("B1", "B2", "B3"):
            if int(frame.iloc[0][column]) != row[column]:
                raise QfqGateError(f"FUTU_FORMULA_SIGNAL_CONFLICT:{row['ts_code']}:{column}")


def _code_binding(identity: dict) -> dict:
    return {key: identity[key] for key in ("driver_sha256", "formula_sha256", "adapter_sha256", "input_adapter_sha256", "factor_cache_sha256", "tdx_adapter_sha256", "user_formula_sha256", "field_contract_sha256")}


def _convention_tuple_accepted(accepted: dict, binding: dict) -> bool:
    """Accept the primary tuple or one of at most two reviewed successors."""
    keys = {"driver_sha256", "formula_sha256", "adapter_sha256", "input_adapter_sha256",
            "factor_cache_sha256", "tdx_adapter_sha256", "user_formula_sha256", "field_contract_sha256"}
    primary = accepted.get("code_binding")
    if set(binding) != keys or not isinstance(primary, dict) or set(primary) != keys:
        return False
    entries = accepted.get("approved_tuple_entries", [])
    if not isinstance(entries, list) or len(entries) > 2:
        return False
    seen = [primary]
    for entry in entries:
        item = entry.get("code_binding") if isinstance(entry, dict) else None
        if not isinstance(item, dict) or set(item) != keys or item in seen:
            return False
        seen.append(item)
    if binding == primary:
        return True
    if (accepted.get("tuple_compatibility_schema") != "qfq_exact_two_tuple_acceptance.v1"
            or len(entries) not in {1, 2}):
        return False
    for index, entry in enumerate(entries):
        if entry["code_binding"] != binding:
            continue
        if (entry.get("status") != "PASS" or not entry.get("reviewer_id")
                or entry.get("reviewer_id") == "/root/sop_cache_runtime_writer"):
            return False
        if index == 1 and any(binding[key] != entries[0]["code_binding"][key]
                              for key in keys - {"adapter_sha256"}):
            return False
        proof = json.loads(_source(entry["equivalence_receipt"], owner="reviewed convention tuple equivalence").read_text())
        if not (proof.get("status") == "PASS_INPUT_EVENT_VOLUME_EQUIVALENCE"
                and proof.get("code_binding") == binding and proof.get("baseline_code_binding") == primary
                and all(proof.get("assertions", {}).get(k) is True for k in
                        ("events_parity", "volume_math_parity", "original_provider_dates_preserved", "source_and_code_pins_verified"))
                and proof.get("RESEARCH_ONLY") is True
                and all(proof.get(k) is False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))):
            return False
        if index == 1:
            kernel = proof.get("qfq_kernel_equivalence")
            if not isinstance(kernel, dict) or set(kernel) != {
                    "schema", "baseline_source", "candidate_source", "helper_source",
                    "baseline_kernel_sha256", "candidate_kernel_sha256"}:
                return False
            if kernel.get("schema") != "qfq_turnover_kernel_equivalence_v1":
                return False
            baseline_source = _source(kernel["baseline_source"], owner="QFQ baseline kernel proof")
            candidate_source = _source(kernel["candidate_source"], owner="QFQ candidate kernel proof")
            helper_source = _source(kernel["helper_source"], owner="turnover helper source proof")
            proof_paths = [kernel[key]["path"] for key in ("baseline_source", "candidate_source", "helper_source")]
            if any(not Path(path).is_absolute() or str(Path(path).resolve(strict=True)) != path for path in proof_paths):
                return False
            installed_helper = Path(__file__).with_name("research_panel_turnover.py")
            baseline_kernel = computation_kernel_sha(baseline_source)
            candidate_kernel = computation_kernel_sha(candidate_source)
            running_kernel = computation_kernel_sha(Path(__file__))
            running_helper_sha = sha(installed_helper)
            if (binding["adapter_sha256"] != sha(Path(__file__))
                    or kernel["baseline_source"]["sha256"] != primary["adapter_sha256"]
                    or kernel["candidate_source"]["sha256"] != binding["adapter_sha256"]
                    or candidate_source.name != "research_panel_qfq.py"
                    or helper_source.name != "research_panel_turnover.py"
                    or candidate_source.parent != helper_source.parent
                    or kernel["helper_source"]["sha256"] != running_helper_sha
                    or kernel["helper_source"]["sha256"] != sha(helper_source)
                    or kernel["baseline_kernel_sha256"] != baseline_kernel
                    or kernel["candidate_kernel_sha256"] != candidate_kernel
                    or baseline_kernel != candidate_kernel or candidate_kernel != running_kernel):
                return False
            if (proof.get("independent_review_status") != "PASS"
                    or proof.get("reviewer_id") != entry.get("reviewer_id")
                    or proof.get("author_id") == entry.get("reviewer_id")
                    or proof.get("provider_calls") != 0
                    or proof.get("new_displayed_oracle") is not False):
                return False
        return True
    return False


def verify_release_gate(root: Path, output: Path, identity: dict, target: int, convention: str) -> None:
    acceptance_path = root / "qfq_convention_acceptance.json"
    configured = os.environ.get("V4_QFQ_CONVENTION_ACCEPTANCE_PATH")
    configured_sha = os.environ.get("V4_QFQ_CONVENTION_ACCEPTANCE_SHA256")
    if bool(configured) != bool(configured_sha):
        raise QfqGateError("CONVENTION_ACCEPTANCE_PATH_AND_SHA_REQUIRED")
    if configured:
        acceptance_path = _source(dict(path=configured, sha256=configured_sha), owner="release convention acceptance")
    oracle_path = root / "qfq_futu_oracle.json"
    if oracle_path.is_file():
        oracle = json.loads(oracle_path.read_text())
        if oracle.get("asof_date") == target:
            verify_display_oracle(oracle, output, identity, target)
            return
    if acceptance_path.is_file():
        accepted = json.loads(acceptance_path.read_text())
        if (accepted.get("status") == "PASS" and accepted.get("reviewer_id")
                and _convention_tuple_accepted(accepted, _code_binding(identity))
                and accepted.get("convention") == convention and isinstance(accepted.get("initial_asof_date"), int)
                and target > accepted["initial_asof_date"]):
            receipt_path = _source(accepted["initial_oracle_receipt"], owner="independent convention acceptance")
            receipt = json.loads(receipt_path.read_text())
            if (receipt.get("status") == "PASS_FUTU_DISPLAY_ORACLE" and receipt.get("asof_date") == accepted["initial_asof_date"]
                    and receipt.get("code_binding") == accepted.get("code_binding")):
                return
    raise QfqGateError(f"FUTU_DISPLAY_ORACLE_MISSING_OR_CONVENTION_NOT_ACCEPTED:{oracle_path}:{acceptance_path}")



def accepted_history_retention(pointers: dict[str, Path]) -> dict | None:
    """The accepted dual-role generation carries the next daily source binding."""
    configured = os.environ.get("V4_A_HISTORY_AUTHORITY_MANIFEST_PATH")
    configured_sha = os.environ.get("V4_A_HISTORY_AUTHORITY_MANIFEST_SHA256")
    if bool(configured) != bool(configured_sha):
        raise QfqGateError("A_HISTORY_AUTHORITY_MANIFEST_PATH_AND_SHA_REQUIRED")
    # Keep the former behavior byte-for-byte in the absence of the explicit
    # migration override; legacy bindings do not gain a new pass condition.
    if not configured:
        bindings = [panel_contract(Path(p.read_text(encoding="utf-8-sig").strip())).get("history_retention_binding")
                    for p in pointers.values()]
        if not any(bindings):
            return None
        if not all(bindings) or any(binding != bindings[0] for binding in bindings):
            raise QfqGateError("DAILY_HISTORY_DUAL_ROLE_BINDING_CONFLICT")
        value = bindings[0]
        for ref in [value["source_config"], value["source_policy"], *value["archive_refs"], *value["accepted_evidence"]]:
            _source(ref, owner="accepted daily history retention")
        return value
    if set(pointers) != {"selector", "backtest"}:
        raise QfqGateError("DAILY_HISTORY_DUAL_ROLE_POINTERS_REQUIRED")
    contracts = {}
    for role, pointer in pointers.items():
        try:
            output = Path(pointer.read_text(encoding="utf-8-sig").strip())
            contracts[role] = (output, panel_contract(output))
        except (OSError, UnicodeError, ValueError) as exc:
            raise QfqGateError(f"DAILY_HISTORY_POINTER_UNREADABLE:{role}:{exc}") from exc
    bindings = [contracts[role][1].get("history_retention_binding") for role in ("selector", "backtest")]
    if not any(bindings):
        if configured:
            raise QfqGateError("A_HISTORY_AUTHORITY_PREDECESSOR_BINDING_REQUIRED")
        return None
    if not all(bindings) or any(binding != bindings[0] for binding in bindings):
        raise QfqGateError("DAILY_HISTORY_DUAL_ROLE_BINDING_CONFLICT")
    if configured and (contracts["selector"][1].get("generation_id") != contracts["backtest"][1].get("generation_id")
                       or contracts["selector"][1].get("asof_date") != contracts["backtest"][1].get("asof_date")):
        raise QfqGateError("A_HISTORY_AUTHORITY_PAIRED_GENERATION_CONFLICT")
    value = bindings[0]
    if configured:
        value = _admit_a_history_authority(
            pointers=pointers, contracts=contracts, current=value,
            manifest_path=Path(configured), manifest_sha=configured_sha,
        )
    return value


def _verify_a_history_role_artifact(role: str, pointer: Path, output: Path, contract: dict,
                                   declared: dict | None, expected_binding: dict,
                                   *, verify_block_bytes: bool = True) -> None:
    """Verify pointer, actual panel anchor, embedded receipt, snapshot and blocks."""
    from ops import research_panel_logical as logical

    pointer_sha = sha(pointer)
    output_sha = sha(output)
    if declared is not None and (
            not re.fullmatch(r"[0-9a-f]{64}", declared.get("pointer_sha256", ""))
            or pointer_sha != declared["pointer_sha256"]
            or not re.fullmatch(r"[0-9a-f]{64}", declared.get("output_sha256", ""))
            or output_sha != declared["output_sha256"]):
        raise QfqGateError(f"A_HISTORY_AUTHORITY_OUTPUT_BYTES_INVALID:{role}")
    generation_id, asof_date = contract.get("generation_id"), contract.get("asof_date")
    if ((declared is not None and (declared.get("generation_id") != generation_id or declared.get("asof_date") != asof_date))
            or contract.get("history_retention_binding") != expected_binding):
        raise QfqGateError(f"A_HISTORY_AUTHORITY_OUTPUT_CONTRACT_INVALID:{role}")

    receipt_path = Path(contract.get("generation_manifest_path", ""))
    if (not receipt_path.is_absolute() or ".." in receipt_path.parts or receipt_path.resolve() != receipt_path
            or receipt_path.is_symlink()
            or (declared is not None and (str(receipt_path) != declared.get("generation_manifest_path")
                or not re.fullmatch(r"[0-9a-f]{64}", declared.get("generation_manifest_sha256", ""))
                or sha(receipt_path) != declared["generation_manifest_sha256"]))):
        raise QfqGateError(f"A_HISTORY_AUTHORITY_GENERATION_RECEIPT_INVALID:{role}")
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise QfqGateError(f"A_HISTORY_AUTHORITY_GENERATION_RECEIPT_UNREADABLE:{role}") from exc
    receipt_date = receipt.get("target_date")
    if isinstance(receipt_date, str) and re.fullmatch(r"\d{8}", receipt_date):
        receipt_date = int(receipt_date)
    if (receipt.get("status") not in {"CANDIDATE_READY", "READY"}
            or receipt.get("generation_id") != generation_id or receipt_date != asof_date
            or receipt.get("candidates", {}).get(role) != str(output)
            or receipt.get("candidate_sha256", {}).get(role) != output_sha
            or receipt.get("history_retention_binding") != expected_binding):
        raise QfqGateError(f"A_HISTORY_AUTHORITY_GENERATION_RECEIPT_CONFLICT:{role}")

    snapshot_ref = contract.get("adjustment_snapshot")
    if (not isinstance(snapshot_ref, dict) or set(snapshot_ref) != {"path", "sha256"}
            or (declared is not None and snapshot_ref != declared.get("adjustment_snapshot"))):
        raise QfqGateError(f"A_HISTORY_AUTHORITY_ADJUSTMENT_SNAPSHOT_REF_INVALID:{role}")
    snapshot_path = Path(snapshot_ref["path"])
    if (not snapshot_path.is_absolute() or ".." in snapshot_path.parts or snapshot_path.resolve() != snapshot_path
            or snapshot_path.is_symlink() or sha(snapshot_path) != snapshot_ref["sha256"]):
        raise QfqGateError(f"A_HISTORY_AUTHORITY_ADJUSTMENT_SNAPSHOT_SHA_INVALID:{role}")
    try:
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise QfqGateError(f"A_HISTORY_AUTHORITY_ADJUSTMENT_SNAPSHOT_UNREADABLE:{role}") from exc
    if snapshot.get("asof_date") != asof_date or snapshot.get("history_retention_binding") != expected_binding:
        raise QfqGateError(f"A_HISTORY_AUTHORITY_ADJUSTMENT_SNAPSHOT_CONFLICT:{role}")

    block_refs = []
    try:
        if not logical.is_logical(output):
            raise QfqGateError(f"A_HISTORY_AUTHORITY_LOGICAL_ANCHOR_REQUIRED:{role}")
        anchor = logical.LogicalFile(output)
        logical.validate_closure(output)
        for block in anchor.blocks:
            block_path = Path(block["path"])
            if (not block_path.is_absolute() or ".." in block_path.parts or block_path.resolve() != block_path
                    or block_path.is_symlink() or logical.stamp(block_path) != block.get("stat")
                    or not re.fullmatch(r"[0-9a-f]{64}", block.get("sha256", ""))
                    or (verify_block_bytes and sha(block_path) != block["sha256"])):
                raise QfqGateError(f"A_HISTORY_AUTHORITY_LOGICAL_BLOCK_INVALID:{role}:{block_path}")
            block_refs.append({"path": str(block_path), "sha256": block["sha256"]})
    except QfqGateError:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise QfqGateError(f"A_HISTORY_AUTHORITY_LOGICAL_ANCHOR_INVALID:{role}:{exc}") from exc
    if declared is not None and canonical_sha(block_refs) != declared.get("logical_blocks_sha256"):
        raise QfqGateError(f"A_HISTORY_AUTHORITY_LOGICAL_BLOCK_SET_INVALID:{role}")


def _admit_a_history_authority(*, pointers: dict[str, Path], contracts: dict[str, tuple[Path, dict]],
                               current: dict, manifest_path: Path, manifest_sha: str) -> dict:
    """Admit one SHA-pinned, A-only transition from the exact paired predecessor.

    Later generations may keep using the already embedded managed binding; the
    predecessor check is therefore mandatory only for first admission. The
    manifest remains an explicit override and never makes the legacy binding
    default-pass when the override is absent.
    """
    root = (Path.home() / "Library" / "Application Support" / "com.lexi.v4.local" /
            "state" / "research_panel_daily" / "a_history_authority").resolve()
    try:
        if (not manifest_path.is_absolute() or ".." in manifest_path.parts
                or manifest_path.parent != root or manifest_path.resolve(strict=True) != manifest_path
                or sha(manifest_path) != manifest_sha):
            raise QfqGateError("A_HISTORY_AUTHORITY_MANIFEST_PATH_OR_SHA_INVALID")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except QfqGateError:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise QfqGateError(f"A_HISTORY_AUTHORITY_MANIFEST_UNREADABLE:{exc}") from exc
    expected_keys = {"schema", "status", "managed_root", "predecessor", "roles", "approved_package",
                     "retention_binding", "scope", "prior_absence_receipt", "migration_ledger",
                     "replaced_process_references", "metadata_refs"}
    if set(manifest) != expected_keys or manifest.get("schema") != "v4_a_history_authority_v1" or manifest.get("status") != "ATTESTED_READY":
        raise QfqGateError("A_HISTORY_AUTHORITY_MANIFEST_SCHEMA_OR_STATUS_INVALID")
    if (not isinstance(manifest["managed_root"], str) or not Path(manifest["managed_root"]).is_absolute()
            or ".." in Path(manifest["managed_root"]).parts or Path(manifest["managed_root"]) != root
            or Path(manifest["managed_root"]).resolve() != root):
        raise QfqGateError("A_HISTORY_AUTHORITY_MANAGED_ROOT_INVALID")

    verified_sha = {}
    def managed_ref(ref: dict, owner: str) -> Path:
        if (not isinstance(ref, dict) or set(ref) != {"path", "sha256"}
                or not isinstance(ref.get("path"), str) or not isinstance(ref.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", ref["sha256"])):
            raise QfqGateError(f"A_HISTORY_AUTHORITY_REF_INVALID:{owner}")
        path = Path(ref["path"])
        try:
            if not path.is_absolute() or ".." in path.parts:
                raise ValueError("noncanonical path")
            resolved = path.resolve(strict=True)
            path.relative_to(root)
            resolved.relative_to(root)
            if resolved != path or path.is_symlink():
                raise ValueError("path alias")
        except (OSError, ValueError) as exc:
            raise QfqGateError(f"A_HISTORY_AUTHORITY_REF_OUTSIDE_ROOT:{owner}:{path}") from exc
        key = str(resolved)
        actual_sha = verified_sha.get(key)
        if actual_sha is None:
            actual_sha = verified_sha[key] = sha(resolved)
        if actual_sha != ref["sha256"]:
            raise QfqGateError(f"A_HISTORY_AUTHORITY_REF_SHA_INVALID:{owner}:{path}")
        return resolved

    if set(manifest["predecessor"]) != {"generation_id", "asof_date", "history_binding_sha256", "history_retention_binding"}:
        raise QfqGateError("A_HISTORY_AUTHORITY_PREDECESSOR_SCHEMA_INVALID")
    if set(manifest["roles"]) != {"selector", "backtest"}:
        raise QfqGateError("A_HISTORY_AUTHORITY_PAIRED_ROLES_REQUIRED")
    candidate = manifest["retention_binding"]
    binding_keys = {"source_config", "source_policy", "archive_refs", "accepted_evidence"}
    if set(candidate) != binding_keys or not isinstance(candidate["archive_refs"], list) or not isinstance(candidate["accepted_evidence"], list):
        raise QfqGateError("A_HISTORY_AUTHORITY_RETENTION_BINDING_INVALID")
    role_keys = {"pointer_path", "pointer_sha256", "output_path", "output_sha256", "generation_id", "asof_date",
                 "history_binding_sha256", "generation_manifest_path", "generation_manifest_sha256",
                 "adjustment_snapshot", "logical_blocks_sha256"}
    binding_sha = canonical_sha(current)
    predecessor = manifest["predecessor"]
    if canonical_sha(predecessor["history_retention_binding"]) != predecessor["history_binding_sha256"]:
        raise QfqGateError("A_HISTORY_AUTHORITY_PREDECESSOR_BINDING_SHA_INVALID")
    first_admission = all(
        contracts[r][1].get("generation_id") == predecessor["generation_id"]
        and contracts[r][1].get("asof_date") == predecessor["asof_date"]
        and canonical_sha(contracts[r][1].get("history_retention_binding")) == predecessor["history_binding_sha256"] == binding_sha
        for r in ("selector", "backtest")
    )
    persisted_successor = all(
        contracts[r][1].get("history_retention_binding") == candidate
        and contracts[r][1].get("asof_date", 0) > predecessor["asof_date"]
        for r in ("selector", "backtest")
    )
    if not (first_admission or persisted_successor):
        raise QfqGateError("A_HISTORY_AUTHORITY_PREDECESSOR_CONFLICT")
    for role in ("selector", "backtest"):
        entry = manifest["roles"][role]
        pointer = Path(pointers[role])
        output = contracts[role][0]
        contract = contracts[role][1]
        if (set(entry) != role_keys or not pointer.is_absolute() or ".." in pointer.parts
                or pointer.resolve() != pointer or pointer.is_symlink()
                or entry["pointer_path"] != str(pointer)
                or entry["generation_id"] != predecessor["generation_id"]
                or entry["asof_date"] != predecessor["asof_date"]
                or entry["history_binding_sha256"] != predecessor["history_binding_sha256"]):
            raise QfqGateError(f"A_HISTORY_AUTHORITY_ROLE_IDENTITY_INVALID:{role}")
        if first_admission:
            if (not output.is_absolute() or ".." in output.parts or output.resolve() != output or output.is_symlink()
                    or entry["output_path"] != str(output)):
                raise QfqGateError(f"A_HISTORY_AUTHORITY_ROLE_OUTPUT_PATH_INVALID:{role}")
            _verify_a_history_role_artifact(role, pointer, output, contract, entry, current)
    for key in ("source_config", "source_policy", *[f"archive:{i}" for i in range(len(candidate["archive_refs"]))],
                *[f"evidence:{i}" for i in range(len(candidate["accepted_evidence"]))]):
        ref = candidate[key] if key in ("source_config", "source_policy") else None
        if ref is None:
            prefix, index = key.split(":")
            ref = candidate["archive_refs" if prefix == "archive" else "accepted_evidence"][int(index)]
        managed_ref(ref, key)

    scope = manifest["scope"]
    scope_keys = {"market", "target_date", "codes", "code_count", "codes_sha256", "history_calls", "RESEARCH_ONLY", "FIT", "orders_sent"}
    if (set(scope) != scope_keys or scope.get("market") != "A" or scope.get("history_calls") != 0
            or scope.get("RESEARCH_ONLY") is not True or scope.get("FIT") != 0 or scope.get("orders_sent") is not False
            or not isinstance(scope.get("target_date"), int) or scope.get("target_date", 0) < 20000101
            or not isinstance(scope.get("codes"), list) or scope.get("codes") != sorted(set(scope["codes"]))
            or scope.get("code_count") != len(scope["codes"]) or scope.get("codes_sha256") != canonical_sha(scope["codes"])
            or any(not CODE.fullmatch(code) for code in scope["codes"])):
        raise QfqGateError("A_HISTORY_AUTHORITY_SCOPE_INVALID")
    package = manifest["approved_package"]
    if set(package) != {"name", "path", "sha256", "member_index_sha256"} or package.get("name") != "hsjday.zip":
        raise QfqGateError("A_HISTORY_AUTHORITY_PACKAGE_BINDING_INVALID")
    package_path = managed_ref({"path": package["path"], "sha256": package["sha256"]}, "approved package")
    try:
        import zipfile
        with zipfile.ZipFile(package_path) as archive:
            index_sha = canonical_sha(sorted(archive.namelist()))
    except (OSError, zipfile.BadZipFile) as exc:
        raise QfqGateError("A_HISTORY_AUTHORITY_PACKAGE_INVALID") from exc
    if index_sha != package["member_index_sha256"]:
        raise QfqGateError("A_HISTORY_AUTHORITY_PACKAGE_INDEX_INVALID")

    if not isinstance(manifest["metadata_refs"], list) or not manifest["metadata_refs"]:
        raise QfqGateError("A_HISTORY_AUTHORITY_METADATA_ATTESTATION_REQUIRED")
    metadata_roles = []
    metadata_values = {}
    metadata_entries = {}
    for i, entry in enumerate(manifest["metadata_refs"]):
        if set(entry) != {"role", "path", "sha256"} or entry["role"] not in {"source_config", "source_policy", "paired_output", "attestation"}:
            raise QfqGateError(f"A_HISTORY_AUTHORITY_METADATA_REF_INVALID:{i}")
        metadata_path = managed_ref({"path": entry["path"], "sha256": entry["sha256"]}, f"metadata:{i}")
        metadata_roles.append(entry["role"])
        metadata_entries.setdefault(entry["role"], []).append({"path": entry["path"], "sha256": entry["sha256"]})
        metadata_values.setdefault(entry["role"], []).append(json.loads(metadata_path.read_text(encoding="utf-8")))
    if (not {"source_config", "source_policy", "attestation"}.issubset(metadata_roles)
            or metadata_roles.count("paired_output") != 2):
        raise QfqGateError("A_HISTORY_AUTHORITY_REQUIRED_METADATA_ROLES_MISSING")
    if (len(metadata_values.get("source_config", [])) != 1 or len(metadata_values.get("source_policy", [])) != 1
            or len(metadata_values.get("attestation", [])) != 1):
        raise QfqGateError("A_HISTORY_AUTHORITY_METADATA_CARDINALITY_INVALID")
    if (metadata_entries["source_config"][0] != candidate["source_config"]
            or metadata_entries["source_policy"][0] != candidate["source_policy"]):
        raise QfqGateError("A_HISTORY_AUTHORITY_METADATA_SOURCE_BINDING_CONFLICT")
    paired = {item.get("role"): item for item in metadata_values.get("paired_output", [])}
    if set(paired) != {"selector", "backtest"}:
        raise QfqGateError("A_HISTORY_AUTHORITY_PAIRED_OUTPUT_ATTESTATIONS_REQUIRED")
    for role, item in paired.items():
        role_binding = manifest["roles"][role]
        if (item.get("schema") != "v4_a_history_paired_output_attestation_v1" or item.get("status") != "VERIFIED"
                or item.get("role") != role or any(item.get(key) != value for key, value in role_binding.items())):
            raise QfqGateError(f"A_HISTORY_AUTHORITY_PAIRED_OUTPUT_ATTESTATION_INVALID:{role}")
    attestation = metadata_values["attestation"][0]
    if (attestation.get("schema") != "v4_a_history_authority_attestation_v1"
            or attestation.get("status") != "ATTESTED_READY"
            or attestation.get("target_date") != manifest["scope"].get("target_date")
            or attestation.get("codes_sha256") != manifest["scope"].get("codes_sha256")
            or attestation.get("package_sha256") != manifest["approved_package"].get("sha256")
            or attestation.get("predecessor_generation_id") != predecessor["generation_id"]
            or attestation.get("predecessor_history_binding_sha256") != predecessor["history_binding_sha256"]
            or attestation.get("prior_absence_receipt_sha256") != manifest["prior_absence_receipt"].get("sha256")):
        raise QfqGateError("A_HISTORY_AUTHORITY_ATTESTATION_INVALID")
    prior_ref = managed_ref(manifest["prior_absence_receipt"], "prior absence receipt")
    prior_receipt = json.loads(prior_ref.read_text(encoding="utf-8"))
    missing_refs = prior_receipt.get("missing_refs")
    if (prior_receipt.get("schema") != "v4_a_history_prior_missing_refs_v1"
            or prior_receipt.get("status") != "CAPTURED"
            or prior_receipt.get("predecessor_generation_id") != predecessor["generation_id"]
            or prior_receipt.get("predecessor_asof_date") != predecessor["asof_date"]
            or prior_receipt.get("predecessor_history_binding_sha256") != predecessor["history_binding_sha256"]
            or not isinstance(missing_refs, list) or len(missing_refs) != 6):
        raise QfqGateError("A_HISTORY_AUTHORITY_PRIOR_ABSENCE_RECEIPT_INVALID")
    prior_binding = predecessor["history_retention_binding"]
    prior_refs = [prior_binding["source_config"], prior_binding["source_policy"], *prior_binding["archive_refs"],
                  *prior_binding["accepted_evidence"]]
    prior_by_path = {}
    for ref in prior_refs:
        if not isinstance(ref, dict) or set(ref) != {"path", "sha256"} or ref["path"] in prior_by_path:
            raise QfqGateError("A_HISTORY_AUTHORITY_PREDECESSOR_REFS_INVALID")
        prior_by_path[ref["path"]] = ref["sha256"]
    ledger = manifest["migration_ledger"]
    if not isinstance(ledger, list) or len(ledger) != len(prior_refs) or len(prior_refs) != 33:
        raise QfqGateError("A_HISTORY_AUTHORITY_MIGRATION_LEDGER_CARDINALITY_INVALID")
    ledger_by_path = {}
    for row in ledger:
        if (not isinstance(row, dict) or set(row) != {"old_path", "old_sha256", "managed_ref"}
                or row["old_path"] in ledger_by_path or prior_by_path.get(row["old_path"]) != row["old_sha256"]):
            raise QfqGateError("A_HISTORY_AUTHORITY_MIGRATION_LEDGER_IDENTITY_INVALID")
        managed_ref(row["managed_ref"], "predecessor migration ledger")
        if row["managed_ref"]["sha256"] != row["old_sha256"]:
            raise QfqGateError("A_HISTORY_AUTHORITY_MIGRATION_LEDGER_SHA_CONFLICT")
        ledger_by_path[row["old_path"]] = row
    if set(ledger_by_path) != set(prior_by_path):
        raise QfqGateError("A_HISTORY_AUTHORITY_MIGRATION_LEDGER_COVERAGE_INVALID")
    receipt_missing = sorted(missing_refs, key=lambda row: (row.get("path", ""), row.get("sha256", "")))
    if (len(receipt_missing) != 6 or any(not isinstance(item, dict) or set(item) != {"path", "sha256"}
            or prior_by_path.get(item.get("path")) != item.get("sha256") for item in receipt_missing)
            or len({item["path"] for item in receipt_missing}) != 6):
        raise QfqGateError("A_HISTORY_AUTHORITY_PRIOR_MISSING_REFS_NOT_FROM_BINDING")
    restored = manifest["replaced_process_references"]
    expected_restored = {}
    for item in receipt_missing:
        old_ref = {"path": item["path"], "sha256": item["sha256"]}
        expected_restored[item["path"]] = old_ref
    if not isinstance(restored, list) or len(restored) != 6:
        raise QfqGateError("A_HISTORY_AUTHORITY_SIX_RESTORED_REFS_REQUIRED")
    restored_by_path = {item.get("old_path"): item for item in restored if isinstance(item, dict)}
    if set(restored_by_path) != set(expected_restored):
        raise QfqGateError("A_HISTORY_AUTHORITY_RESTORED_REF_COVERAGE_INVALID")
    for path, expected in expected_restored.items():
        found = restored_by_path[path]
        ledger_entry = ledger_by_path[path]
        if (set(found) != {"old_path", "old_sha256", "status", "managed_ref"}
                or found.get("old_sha256") != expected["sha256"] or found.get("status") != "RESTORED_SHA_MATCH"
                or found.get("managed_ref") != ledger_entry["managed_ref"]):
            raise QfqGateError("A_HISTORY_AUTHORITY_RESTORED_REF_IDENTITY_INVALID")

    source = json.loads(_source(candidate["source_config"], owner="managed A history source config").read_text())
    predecessor_source_ref = ledger_by_path[prior_binding["source_config"]["path"]]["managed_ref"]
    predecessor_source = json.loads(_source(predecessor_source_ref, owner="managed predecessor source config").read_text())
    predecessor_codes = sorted(row.get("code") for row in predecessor_source.get("stocks", []))
    if (source.get("source_resolution") != HISTORY_RESOLUTION
            or sorted(row.get("code") for row in source.get("stocks", [])) != scope["codes"]
            or predecessor_codes != scope["codes"]
            or len({row.get("code") for row in source.get("stocks", [])}) != len(source.get("stocks", []))):
        raise QfqGateError("A_HISTORY_AUTHORITY_SOURCE_CONFIG_SCOPE_INVALID")
    policy = json.loads(_source(candidate["source_policy"], owner="managed A history source policy").read_text())
    if (policy.get("name") != HISTORY_RESOLUTION or policy.get("selection_unit") != "COMPLETE_SOURCE_BAR"
            or policy.get("price_or_volume_conversion") != "NONE"):
        raise QfqGateError("A_HISTORY_AUTHORITY_SOURCE_POLICY_INVALID")
    archive_paths = {str(Path(ref["path"])) for ref in candidate["archive_refs"]}
    for stock in source["stocks"]:
        refs = stock.get("sources")
        if not isinstance(refs, list) or not refs:
            raise QfqGateError(f"A_HISTORY_AUTHORITY_CODE_INPUT_MISSING:{stock.get('code')}")
        roles = set()
        for ref in refs:
            role = ref.get("name")
            if role not in {"native", "archive"} or role in roles:
                raise QfqGateError(f"A_HISTORY_AUTHORITY_CODE_SOURCE_ROLE_INVALID:{stock.get('code')}:{role}")
            roles.add(role)
            if ref.get("kind") == "day_bytes":
                managed_ref({"path": ref.get("path"), "sha256": ref.get("sha256")}, f"day:{stock['code']}:{role}")
            elif ref.get("kind") == "archive_member":
                archive_text = ref.get("path", "")
                archive = Path(archive_text)
                member = ref.get("member")
                if (not archive.is_absolute() or ".." in archive.parts or archive.resolve() != archive
                        or archive.is_symlink() or archive_text not in archive_paths
                        or not isinstance(member, str) or Path(member).is_absolute()
                        or ".." in Path(member).parts or not re.fullmatch(r"[0-9a-f]{64}", str(ref.get("member_sha256", "")))):
                    raise QfqGateError(f"A_HISTORY_AUTHORITY_ARCHIVE_MEMBER_INVALID:{stock['code']}:{role}")
            else:
                raise QfqGateError(f"A_HISTORY_AUTHORITY_SOURCE_KIND_INVALID:{stock['code']}:{role}")
    if str(package_path) not in archive_paths:
        raise QfqGateError("A_HISTORY_AUTHORITY_APPROVED_PACKAGE_NOT_BOUND_AS_ARCHIVE")
    if first_admission:
        return candidate
    # A prior successful reseal embeds this exact managed binding in both role
    # pointers. Later generations retain that immutable binding without needing
    # the old predecessor pointers to remain current.
    if persisted_successor:
        for role in ("selector", "backtest"):
            pointer = Path(pointers[role])
            output, contract = contracts[role]
            if (not output.is_absolute() or ".." in output.parts or output.resolve() != output or output.is_symlink()):
                raise QfqGateError(f"A_HISTORY_AUTHORITY_SUCCESSOR_OUTPUT_PATH_INVALID:{role}")
            _verify_a_history_role_artifact(role, pointer, output, contract, None, candidate,
                                            verify_block_bytes=False)
        return candidate
    raise QfqGateError("A_HISTORY_AUTHORITY_PREDECESSOR_CONFLICT")


def selected_history_retention(current: dict | None, *, target: int) -> dict | None:
    """Explicit D10 metadata-only admission of the independently reviewed stock."""
    authority_path = os.environ.get("V4_A_HISTORY_AUTHORITY_MANIFEST_PATH")
    authority_sha = os.environ.get("V4_A_HISTORY_AUTHORITY_MANIFEST_SHA256")
    if bool(authority_path) != bool(authority_sha):
        raise QfqGateError("A_HISTORY_AUTHORITY_MANIFEST_PATH_AND_SHA_REQUIRED")
    if authority_path:
        authority_file = Path(authority_path)
        authority_root = (Path.home() / "Library" / "Application Support" / "com.lexi.v4.local" /
                          "state" / "research_panel_daily" / "a_history_authority").resolve()
        if (not authority_file.is_absolute() or ".." in authority_file.parts
                or authority_file.parent != authority_root or authority_file.resolve() != authority_file
                or authority_file.is_symlink()):
            raise QfqGateError("A_HISTORY_AUTHORITY_MANIFEST_PATH_INVALID")
        authority = json.loads(_source(dict(path=authority_path, sha256=authority_sha),
                                      owner="A history target-date authority").read_text())
        if (not isinstance(authority.get("scope"), dict) or target < authority["scope"].get("target_date", 99991231)
                or authority.get("schema") != "v4_a_history_authority_v1"
                or authority.get("status") != "ATTESTED_READY"
                or authority.get("managed_root") != str(authority_root)
                or current != authority.get("retention_binding")):
            raise QfqGateError("A_HISTORY_AUTHORITY_TARGET_DATE_OUT_OF_SCOPE")
        # A validated new authority is the intended successor chain. Do not
        # also apply the retired one-off D10 baseline/successor selector.
        return current
    import struct
    names = ("V4_QFQ_RETENTION_BASELINE_PATH", "V4_QFQ_RETENTION_BASELINE_SHA256",
             "V4_QFQ_RETENTION_SUCCESSOR_PATH", "V4_QFQ_RETENTION_SUCCESSOR_SHA256")
    supplied = [os.environ.get(name) for name in names]
    if not any(supplied):
        return current
    if not all(supplied):
        raise QfqGateError("RETENTION_SUCCESSOR_EXPLICIT_D10_BINDINGS_REQUIRED")
    refs = [dict(path=supplied[i], sha256=supplied[i+1]) for i in (0, 2)]
    baseline, successor = [json.loads(_source(ref, owner="retention selection").read_text()) for ref in refs]
    keys = {"source_config", "source_policy", "archive_refs", "accepted_evidence"}
    if (set(baseline) != keys or set(successor) != keys or current not in (baseline, successor)
            or any(successor[key] != baseline[key] for key in ("source_policy", "archive_refs"))
            or successor["accepted_evidence"][:len(baseline["accepted_evidence"])] != baseline["accepted_evidence"]):
        raise QfqGateError("RETENTION_SUCCESSOR_BASELINE_OR_EVIDENCE_CHANGED")
    if target < 20261110 or (current == baseline and target != 20261110):
        raise QfqGateError("RETENTION_SUCCESSOR_INITIAL_ADMISSION_REQUIRES_D10")
    before, after = [json.loads(_source(value["source_config"], owner="retention source config").read_text())
                     for value in (baseline, successor)]
    if (len(before["stocks"]) != 5541 or len(after["stocks"]) != 5542
            or after["stocks"][:-1] != before["stocks"]
            or {k:v for k,v in before.items() if k != "stocks"} != {k:v for k,v in after.items() if k != "stocks"}):
        raise QfqGateError("RETENTION_SUCCESSOR_ORIGINAL_MEMBERS_CHANGED")
    stock = after["stocks"][-1]
    if (stock.get("code") != "301314.SZ" or any(row.get("code") == "301314.SZ" for row in before["stocks"])
            or len(stock.get("sources", [])) != 1):
        raise QfqGateError("RETENTION_SUCCESSOR_NEW_MEMBER_SCOPE")
    extra = successor["accepted_evidence"][len(baseline["accepted_evidence"]):]
    evidence = [(ref, json.loads(_source(ref, owner="added stock evidence").read_text())) for ref in extra]
    facts = [(ref, value) for ref, value in evidence
             if value.get("schema") == "V4_EXACT_301314_20261110_TYPED_SOURCE_FACT_V1"]
    if len(facts) != 1:
        raise QfqGateError("RETENTION_SUCCESSOR_TYPED_FACT_REQUIRED")
    fact_ref, fact = facts[0]
    if (fact.get("symbol") != "301314.SZ" or fact.get("target_date") != 20261110
            or fact.get("resolved_rows") != 868 or len(fact.get("events", [])) != 4
            or not any(value.get("verdict") == "REVIEWED/PASS" and value.get("reviewer")
                       and value.get("source_fact_sha256") == fact_ref["sha256"] for _, value in evidence)):
        raise QfqGateError("RETENTION_SUCCESSOR_INDEPENDENT_FACT_REVIEW_REQUIRED")
    source = stock["sources"][0]
    if source.get("name") != "native" or source.get("kind") != "day_bytes":
        raise QfqGateError("RETENTION_SUCCESSOR_WHOLE_NATIVE_REQUIRED")
    payload = _source(source, owner="added stock whole native").read_bytes()
    pieces, dates = [], []
    for original in fact["raw_refs"]:
        copies = [value["frozen_copy"] for _, value in evidence if value.get("original_ref") == original]
        if len(copies) > 1 or (copies and copies[0].get("sha256") != original["sha256"]):
            raise QfqGateError("RETENTION_SUCCESSOR_FROZEN_COPY_CONFLICT")
        source_ref = copies[0] if copies else original
        raw = _source(source_ref, owner="reviewed added stock frozen source").read_bytes()
        if current == baseline:
            _source(original, owner="initial added stock source")
        if len(raw) % 32:
            raise QfqGateError("RETENTION_SUCCESSOR_RAW_BOUNDARY")
        for offset in range(0, len(raw), 32):
            date = struct.unpack_from("<I", raw, offset)[0]
            if original.get("from_date_exclusive", 19000101) < date <= 20261110:
                dates.append(date); pieces.append(raw[offset:offset+32])
    response = json.loads(_source(fact["factor_response"], owner="reviewed added stock events").read_text())
    events = [dict(ex_date=int(row["ex_div_date"].replace("-", "")), a=row["forward_adj_factorA"],
                   b=row["forward_adj_factorB"], volume_a=row["backward_adj_factorA"])
              for row in response["rows"] if int(row["ex_div_date"].replace("-", "")) <= 20261110]
    if (payload != b"".join(pieces) or len(dates) != 868 or dates != sorted(set(dates))
            or dates[0] != 20230328 or dates[-1] != 20261110 or events != fact["events"]):
        raise QfqGateError("RETENTION_SUCCESSOR_RAW_OR_EVENT_PARITY_CHANGED")
    return successor


TAIL_DELTA_ASOF_FIELDS = frozenset({
    "user_v1_hold_yesterday_keyline_display_asof", "user_v1_break_yesterday_keyline_display_asof",
    "user_v1_sell_signal_display_asof",
})


def _native_tail_extension(before: dict, after: dict, dates: list[int], code: str) -> None:
    """A composite keeps original native bytes, including archive conflicts."""
    if (before.get("name"), before.get("kind")) != ("native", "day_bytes") or (after.get("name"), after.get("kind")) != ("native", "day_bytes"):
        raise QfqGateError("TAIL_DELTA_NATIVE_SOURCE_KIND:" + code)
    old = _source(before, owner="delta original native " + code).read_bytes()
    new = _source(after, owner="delta composed native " + code).read_bytes()
    if not old or len(old) % 32 or len(new) % 32 or not new.startswith(old):
        raise QfqGateError("TAIL_DELTA_OLD_NATIVE_BYTES_CHANGED:" + code)
    old_dates = np.frombuffer(old, dtype=np.dtype([("date", "<u4"), ("_", "V28")]))["date"].astype(int).tolist()
    added = np.frombuffer(new[len(old):], dtype=np.dtype([("date", "<u4"), ("_", "V28")]))["date"].astype(int).tolist()
    if (added != dates or set(added) & set(old_dates) or not dates or min(dates) <= max(old_dates)):
        raise QfqGateError("TAIL_DELTA_NATIVE_NEW_KEYS_CHANGED:" + code)


def _tail_selected_raw_rows(refs: list[dict], target: int) -> dict[int, bytes]:
    """Select exactly the original archive-first whole raw32 rows, before decode."""
    selected = {}
    for role in ("native", "archive"):
        matching = [ref for ref in refs if ref.get("source_role") == role]
        if len(matching) > 1:
            raise QfqGateError("TAIL_DELTA_DUPLICATE_SOURCE_ROLE")
        for ref in matching:
            payload = _source(ref, owner="tail reviewed complete source").read_bytes()
            if not payload or len(payload) % 32:
                raise QfqGateError("TAIL_DELTA_RAW_RECORD_BOUNDARY")
            dates = np.frombuffer(payload, dtype=np.dtype([("date", "<u4"), ("_", "V28")]))["date"].astype(int).tolist()
            if dates != sorted(set(dates)) or min(dates) <= 19000101:
                raise QfqGateError("TAIL_DELTA_RAW_DATE_KEYS_INVALID")
            selected.update({date: payload[index*32:(index+1)*32]
                             for index, date in enumerate(dates) if date <= target})
    return selected


def _tail_selected_bytes_sha(refs: list[dict], target: int) -> str:
    selected = _tail_selected_raw_rows(refs, target)
    return hashlib.sha256(b"".join(selected[date] for date in sorted(selected))).hexdigest()


# Controller-approved scope, not authority inferred from a self-described
# receipt. These immutable metadata digests authorize only this batch/old8.
TAIL_BATCH_V2_SOURCE_BINDING_SHA = "aec0ce66a1431fb3b23f44b34f7d52717e0823f4742893dc495231f8e6a3b5aa"
TAIL_BATCH_V2_ARCHIVE_ADDITIONS_SHA = "f8c8c796858c2167b3a1fac2daa4fd54149de542419aa1bc121e814aeea036ee"
TAIL_SEED_RESTORATION_PLAN_SHA = "a42060751e10665b1613d20e158890b3dd4632632c3f1a6be16e88a9ae5ce759"
TAIL_ARCHIVE_SEED_GAP_PLAN_SHA = "1860fa34ea80fd64a9c6797bdb3356c03f2b16632801baa5a5fd9a95bd1ca0ab"
TAIL_ARCHIVE_SEED_GAP_RESULT_SHA = "616d17a2a5d7a461eef9b898d5ba8f35e363f13fba04ad705e3bdf0f5ddae9d2"
TAIL_COHERENT_ADOPTED_SNAPSHOT_SHA = "43f0f752ced849225da4ab49b0ac3c5026ff458ab8fad403a68f7be6d1844301"
TAIL_COHERENT_SOURCE_POLICY_SHA = "80d8637e0a77bc9e3cddcec257faad92afb8de1237941984914421f43bd22977"
TAIL_COHERENT_REVIEW_INDEX_SHA = "a1e7946ee06c9d41c9c56485446e165b104e4c2be8b3c8d8f1da301baee023b6"
TAIL_COHERENT_ROOT_PINS = {
    "300533.SZ": "087ec6210111c1e0caf28635017edfbeac266df5a6f1afbb2821a89ebb892b0d",
    "300573.SZ": "087ec6210111c1e0caf28635017edfbeac266df5a6f1afbb2821a89ebb892b0d",
    **{code: "e3e2103a15e91ae4e657fa56f6c7a1f8ce2ada794ca8230c1577c2c4d92b99bf"
       for code in ("301191.SZ", "301283.SZ", "301319.SZ", "301550.SZ", "301631.SZ")},
    "688489.SH": "f9b44ee53631be195bf6f58643901f5315fd3a0f0daab44a6f08584a69b01819",
}
TAIL_688110_GAP_PLAN_SHA = "662d3b8f164f4c729088acc52e5e6db7c5c32c486bafeb4a5b2a2a8b04aaa503"
TAIL_688110_GAP_RESULT_SHA = "7a65fccf61903197c9726920eaecd99f4b7eb4a7db9e998197e1750e54cbb792"
TAIL_688110_GAP_ROOT_SHA = "fa38536f2a8acd2580c6dbcef0cec5f742991d3df1949bd8e02349142533ccce"
TAIL_688110_GAP_REVIEW_SHA = "c5f543c65ff37b0840cbe63e7cb7851b777c42a2cda7065c2567aadd31d81683"


def _tail_archive_seed_gap_scope(value: dict, observed: dict) -> dict:
    """Bind only the independently reviewed R28 002961 physical archive gap."""
    ref = value.get("archive_seed_gap_restoration")
    if ref is None:
        return {}
    review = json.loads(_source(ref, owner="archive seed gap independent review").read_text())
    plan_ref, result_ref = review.get("plan", {}), review.get("canary_result", {})
    if (plan_ref.get("sha256") != TAIL_ARCHIVE_SEED_GAP_PLAN_SHA
            or result_ref.get("sha256") != TAIL_ARCHIVE_SEED_GAP_RESULT_SHA):
        raise QfqGateError("TAIL_ARCHIVE_GAP_APPROVED_ARTIFACTS_UNBOUND")
    plan = json.loads(_source(plan_ref, owner="exact 002961 archive gap plan").read_text())
    result = json.loads(_source(result_ref, owner="actual 002961 archive gap canary").read_text())
    if (review.get("schema") != "qfq_archive_seed_gap_restoration_review_v1"
            or review.get("verdict") != "REVIEWED/PASS_EXACT_002961_ARCHIVE_SEED_GAP"
            or not review.get("reviewer_id") or review["reviewer_id"] in {
                "/root", "/root/local_panel_completion_main", "/root/local_panel_completion_writer"}
            or review.get("asof_date") != 20261023 or review.get("network_requests") != 0
            or review.get("research_only") is not True
            or any(review.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))
            or plan.get("schema") != "R28_002961_EXACT_ARCHIVE_GAP_PLAN" or plan.get("code") != "002961.SZ"
            or "002961.SZ" not in observed
            or plan.get("original_native", {}).get("sha256") != observed["002961.SZ"]["native"]["sha256"]
            or result.get("schema") != "R28_002961_ORIGINAL_ARCHIVE_GAP_CANARY_RESULT"
            or result.get("ts_code") != "002961.SZ" or result.get("gap_plan") != plan_ref
            or result.get("physical_archive_dates") != plan.get("physical_archive_dates")
            or result.get("added_dates") != [20261020, 20261021, 20261022, 20261023]
            or result.get("physical_archive_rows") != 13 or result.get("physical_provider_rows") != 4
            or any(result.get(k) is not True for k in ("old_observed_native_prefix_unchanged",
                "old_native_prefix_unchanged", "old_selected_raw32_unchanged", "full_seed_gate_passed",
                "field_signature_gate_passed", "returned_continuity_gate_passed"))
            or any(result.get(k) is not False for k in ("canonical_modified", "default_pointer_modified", "admission_allowed"))):
        raise QfqGateError("TAIL_ARCHIVE_GAP_REVIEW_OR_SCOPE_CHANGED")
    return dict(code="002961.SZ", review_ref=ref, plan_ref=plan_ref, result_ref=result_ref,
                plan=plan, result=result)


def _tail_archive_gap_native_binding(context: dict, binding: dict, before_item: dict,
                                     retained: dict) -> dict:
    """Prove observed bytes + exact original archive rows, without relabelling."""
    plan, result = context["plan"], context["result"]
    original, restored = binding.get("original_native_before", {}), binding["native_before"]
    if (context["review_ref"] not in retained.get("accepted_evidence", [])
            or original != result.get("original_native_before") or restored != result.get("native_before")
            or original.get("sha256") != plan["original_native"]["sha256"]):
        raise QfqGateError("TAIL_ARCHIVE_GAP_PHYSICAL_BINDING_CHANGED")
    old = _source(original, owner="observed 002961 native seed").read_bytes()
    new = _source(restored, owner="archive-restored 002961 seed").read_bytes()
    archives = [r for r in before_item["raw_files"] if r.get("source_role") == "archive"]
    if len(archives) != 1 or archives[0].get("sha256") != plan["archive_payload"]["sha256"]:
        raise QfqGateError("TAIL_ARCHIVE_GAP_ARCHIVE_CHANGED")
    archive = _source(archives[0], owner="accepted 002961 whole archive").read_bytes()
    rows, dates = plan.get("rows", []), plan.get("physical_archive_dates", [])
    start, stop = plan.get("archive_start_row_index"), plan.get("archive_stop_row_index_exclusive")
    if (plan.get("record_bytes") != 32 or not old or len(old) % 32 or len(archive) % 32
            or type(start) is not int or type(stop) is not int or start < 1 or stop - start != 13
            or stop * 32 > len(archive) or len(rows) != 13 or len(dates) != 13
            or dates != sorted(set(dates)) or dates[0] <= 20260922 or dates[-1] != 20261019
            or plan.get("native_cutoff") != 20260922 or plan.get("archive_cutoff") != 20261019
            or int.from_bytes(old[-32:-28], "little") != 20260922
            or any(row.get("trade_date") != dates[i] or row.get("archive_row_index") != start+i
                   or row.get("archive_byte_offset") != (start+i)*32 for i, row in enumerate(rows))):
        raise QfqGateError("TAIL_ARCHIVE_GAP_RECORD_SCOPE_CHANGED")
    gap = archive[start*32:stop*32]
    if (hashlib.sha256(gap).hexdigest() != plan.get("archive_gap_bytes_sha256")
            or any(int.from_bytes(gap[i*32:i*32+4], "little") != dates[i]
                   or hashlib.sha256(gap[i*32:(i+1)*32]).hexdigest() != row.get("raw32_sha256")
                   for i, row in enumerate(rows))
            or old + gap != new or hashlib.sha256(new).hexdigest() != plan.get("staged_seed_expected_sha256")):
        raise QfqGateError("TAIL_ARCHIVE_GAP_NOT_EXACT_APPEND_ONLY_ARCHIVE_BYTES")
    return original


def _tail_seed_restoration_scope(value: dict, observed: dict) -> dict:
    """Optional, separately reviewed original -> corrected physical seed proof."""
    ref = value.get("seed_restoration")
    if ref is None:
        return {}
    review = json.loads(_source(ref, owner="exact27 seed restoration review").read_text())
    plan_ref = review.get("plan", {})
    if plan_ref.get("sha256") != TAIL_SEED_RESTORATION_PLAN_SHA:
        raise QfqGateError("TAIL_SEED_RESTORATION_APPROVED_PLAN_UNBOUND")
    plan = json.loads(_source(plan_ref, owner="approved exact27 seed rows").read_text())
    rows = plan.get("rows", [])
    planned = {row["code"]: row for row in rows}
    reports = review.get("reports", [])
    indexed = {row["code"]: row for row in reports}
    if (review.get("schema") != "qfq_native_seed_restoration_review_v1"
            or review.get("verdict") != "REVIEWED/PASS_EXACT27_ORIGINAL_ARCHIVE_SEED_RESTORATION"
            or not review.get("reviewer_id") or review["reviewer_id"] in {
                "/root/local_panel_completion_main", "/root/local_panel_completion_writer"}
            or review.get("network_requests") != 0 or review.get("research_only") is not True
            or any(review.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))
            or plan.get("schema") != "R27_EXACT27_ACCEPTED_ARCHIVE_ROW_RESTORATION_PLAN"
            or len(rows) != len(planned) or len(planned) != 27
            or len(reports) != len(indexed) or set(indexed) != set(planned)
            or not set(planned).issubset(observed) or "301139.SZ" in planned
            or any(row["target_native_before"]["sha256"] != observed[code]["native"]["sha256"]
                   for code, row in planned.items())):
        raise QfqGateError("TAIL_SEED_RESTORATION_REVIEW_OR_EXACT27_CHANGED")
    return dict(review_ref=ref, plan_ref=plan_ref, planned=planned, reports=indexed)


def _tail_coherent_seed_scope(value: dict, observed: dict) -> dict:
    """Only the eight independently accepted adopted-RAW physical recoveries."""
    refs = value.get("coherent_seed_restorations")
    if refs is None:
        return {}
    if not isinstance(refs, dict) or set(refs) != set(TAIL_COHERENT_ROOT_PINS) or not set(refs).issubset(observed):
        raise QfqGateError("TAIL_COHERENT_EXACT_EIGHT_SCOPE_CHANGED")
    index_ref = value.get("coherent_seed_restoration_index", {})
    if index_ref.get("sha256") != TAIL_COHERENT_REVIEW_INDEX_SHA:
        raise QfqGateError("TAIL_COHERENT_APPROVED_REVIEW_INDEX_UNBOUND")
    index = json.loads(_source(index_ref, owner="already accepted eight-case review index").read_text())
    rows = index.get("reviews", [])
    approved = {row["code"]: row["review"] for row in rows}
    if (index.get("schema") != "R28_EIGHT_INDEPENDENTLY_ACCEPTED_COHERENT_CASE_RECEIPTS_INDEX"
            or index.get("count") != len(TAIL_COHERENT_ROOT_PINS) or len(rows) != len(approved)
            or refs != approved):
        raise QfqGateError("TAIL_COHERENT_REVIEW_NOT_IN_APPROVED_INDEX")
    contexts = {}
    for code, review_ref in refs.items():
        review = json.loads(_source(review_ref, owner="coherent seed independent review " + code).read_text())
        root_ref, result_ref = review.get("root_scope", {}), review.get("canary_result", {})
        if (root_ref.get("sha256") != TAIL_COHERENT_ROOT_PINS[code]
                or review.get("schema") != "qfq_coherent_adopted_raw_seed_review_v1"
                or review.get("verdict") != "REVIEWED/PASS_EXACT_" + code[:6] + "_COHERENT_ADOPTED_RAW_SEED_STAGING"
                or review.get("code") != code or review.get("asof_date") != 20261023
                or not review.get("reviewer_id") or review["reviewer_id"] in {
                    "/root", "/root/local_panel_completion_main", "/root/local_panel_completion_writer"}
                or review.get("network_requests") != 0 or review.get("research_only") is not True
                or any(review.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))):
            raise QfqGateError("TAIL_COHERENT_REVIEW_OR_ROOT_CHANGED:" + code)
        _source(root_ref, owner="approved coherent seed scope " + code)
        result = json.loads(_source(result_ref, owner="actual coherent seed canary " + code).read_text())
        if (result.get("schema") != "R28_COHERENT_ADOPTED_RAW_SEED_CANARY_RESULT" or result.get("code") != code
                or result.get("added_dates") != [20261020, 20261021, 20261022, 20261023]
                or result.get("native_appended_dates") != result["added_dates"]
                or result.get("selected_added_rows") != 4 or result.get("native_cutoff") != 20261019
                or any(result.get(k) is not True for k in ("coherent_seed_equals_adopted_whole_raw",
                    "old_selected_raw32_unchanged", "old_selected_rows_unchanged", "old_physical_bytes_preserved",
                    "original_vs_r27_vs_coherent_identities_separate", "full_seed_gate_passed",
                    "field_signature_gate_passed", "returned_continuity_gate_passed"))
                or any(result.get(k) is not False for k in ("original_physical_prefix_claimed_unchanged",
                    "canonical_modified", "default_pointer_modified", "admission_allowed"))
                or result.get("actual_network_calls") != 0
                or result.get("old_keys_lost") != 0 or result.get("old_values_changed") != 0
                or review.get("coherent_native_before") != result.get("native_before")
                or review.get("original_native_before") != result.get("original_native_before")
                or review.get("r27_native_before") != result.get("r27_native_before")
                or review.get("native_after") != result.get("native_after")
                or review.get("coherent_provenance") != result.get("coherent_seed_provenance")
                or result.get("original_response") != observed[code].get("original_MAC_response")
                or result.get("original_native_before", {}).get("sha256") != observed[code]["native"]["sha256"]
                or review.get("original_observed_native", {}).get("sha256") != observed[code]["native"]["sha256"]):
            raise QfqGateError("TAIL_COHERENT_ACTUAL_RESULT_CHANGED:" + code)
        provenance_ref, ledger_ref = review["coherent_provenance"], review["conflict_ledger"]
        provenance = json.loads(_source(provenance_ref, owner="coherent whole-row provenance " + code).read_text())
        ledger = json.loads(_source(ledger_ref, owner="preserved coherent conflict ledger " + code).read_text())
        acceptance_ref = review["independent_acceptance"]
        acceptance = json.loads(_source(acceptance_ref, owner="independent coherent actual acceptance " + code).read_text())
        expected_verdict = ("REVIEWED/PASS_EXACT_FIVE_COHERENT_ADOPTED_RAW_SEED_STAGING"
            if code in {"301191.SZ", "301283.SZ", "301319.SZ", "301550.SZ", "301631.SZ"} else review["verdict"])
        # Older accepted batch/last-case summaries do not have actual_result.
        # Their exact code/result/acceptance mapping is carried by the fixed
        # index above, not by a newly supplied caller digest or invented field.
        if (acceptance.get("verdict") != expected_verdict
                or acceptance.get("reviewer_id") != review["reviewer_id"]
                or ("code" in acceptance and acceptance["code"] != code)
                or ("actual_result" in acceptance and acceptance["actual_result"] != result_ref)
                or acceptance.get("research_only") is not True
                or any(acceptance.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))):
            raise QfqGateError("TAIL_COHERENT_INDEPENDENT_ACCEPTANCE_CONFLICT:" + code)
        if (not isinstance(ledger.get("before"), list) or not ledger["before"] or ledger.get("after") != []
                or review.get("conflicts_before") != len(ledger["before"]) or review.get("conflicts_after") != 0
                or any(row.get("code") != code for row in ledger["before"])):
            raise QfqGateError("TAIL_COHERENT_CONFLICT_ACCOUNTING_CHANGED:" + code)
        closure = [index_ref, review_ref, root_ref, result_ref, provenance_ref, ledger_ref, acceptance_ref,
                   result["original_native_before"], result["r27_native_before"], result["native_before"]]
        contexts[code] = dict(review_ref=review_ref, review=review, result=result, provenance=provenance,
                              acceptance_ref=acceptance_ref, closure_refs=closure)
    return contexts


def _tail_coherent_native_binding(scope: dict, code: str, binding: dict,
                                  before_item: dict, retained: dict) -> dict:
    context = scope["coherent_seeds"][code]
    review, result, provenance = context["review"], context["result"], context["provenance"]
    original, intermediate, coherent = (binding.get("original_native_before", {}),
        binding.get("r27_native_before", {}), binding["native_before"])
    if (any(ref not in retained.get("accepted_evidence", [])
            for ref in (context["review_ref"], context["acceptance_ref"]))
            or original != result["original_native_before"] or intermediate != result["r27_native_before"]
            or coherent != result["native_before"] or binding["native_after"] != result["native_after"]
            or provenance.get("schema") != "R28_WHOLE_ADOPTED_RAW_PHYSICAL_SEED_PROVENANCE"
            or provenance.get("code") != code or provenance.get("original_rollback") != original
            or provenance.get("r27_rollback") != intermediate or provenance.get("coherent_seed") != coherent
            or provenance.get("original_observed_native", {}).get("sha256") != original.get("sha256")
            or provenance.get("r27_physical_native", {}).get("sha256") != intermediate.get("sha256")
            or provenance.get("adopted_raw_refs") != before_item["raw_files"]
            or provenance.get("old_selected_raw_unchanged") is not True
            or provenance.get("original_physical_bytes_preserved") is not True
            or provenance.get("no_fourbar_patch") is not True or provenance.get("price_or_volume_conversion") != "NONE"):
        raise QfqGateError("TAIL_COHERENT_PHYSICAL_CHAIN_CHANGED:" + code)
    old = _source(original, owner="preserved original physical seed " + code).read_bytes()
    middle = _source(intermediate, owner="preserved R27 physical seed " + code).read_bytes()
    new = _source(coherent, owner="complete adopted RAW coherent seed " + code).read_bytes()
    restorations = scope.get("restorations", {})
    if code in restorations.get("planned", {}):
        report = restorations["reports"][code]
        legacy = dict(scope, coherent_seeds={})
        legacy_binding = dict(original_native_before=report["original_native_before"],
                              native_before=report["restored_native_before"])
        verified = _tail_original_native_binding(legacy, code, legacy_binding, before_item, retained)
        if verified["sha256"] != original["sha256"] or report["restored_native_before"]["sha256"] != intermediate["sha256"]:
            raise QfqGateError("TAIL_COHERENT_R27_BRIDGE_CHANGED:" + code)
    elif old != middle:
        raise QfqGateError("TAIL_COHERENT_UNAPPROVED_INTERMEDIATE_CHANGE:" + code)
    snapshot_ref, policy_ref = provenance.get("adopted_snapshot", {}), provenance.get("source_policy", {})
    if (snapshot_ref.get("sha256") != TAIL_COHERENT_ADOPTED_SNAPSHOT_SHA
            or policy_ref.get("sha256") != TAIL_COHERENT_SOURCE_POLICY_SHA):
        raise QfqGateError("TAIL_COHERENT_ADOPTED_AUTHORITY_UNBOUND:" + code)
    snapshot = json.loads(_source(snapshot_ref, owner="already adopted RAW snapshot").read_text())
    policy = json.loads(_source(policy_ref, owner="unchanged whole-row source policy").read_text())
    if (snapshot["symbols"][code]["raw_files"] != before_item["raw_files"]
            or policy.get("name") != "ARCHIVE_PRIMARY_NATIVE_MISSING_AND_TAIL_V2"
            or policy.get("selection_unit") != "COMPLETE_SOURCE_BAR" or policy.get("price_or_volume_conversion") != "NONE"):
        raise QfqGateError("TAIL_COHERENT_RAW_POLICY_CHANGED:" + code)
    selected = _tail_selected_raw_rows(before_item["raw_files"], 20261023)
    expected = b"".join(selected[day] for day in sorted(selected))
    if (not old or len(old) % 32 or not middle or len(middle) % 32 or not new or new != expected
            or len(new) != 32 * result.get("coherent_seed_rows", -1)
            or _source(result["selected_before"], owner="reviewed old selected RAW " + code).read_bytes() != new):
        raise QfqGateError("TAIL_COHERENT_NOT_COMPLETE_ADOPTED_RAW:" + code)
    # These immutable dependencies remain part of the source input after admission.
    context["closure_refs"].extend(ref for ref in (snapshot_ref, policy_ref) if ref not in context["closure_refs"])
    return original


def _tail_688110_gap_scope(value: dict, observed: dict) -> dict:
    ref = value.get("additional_archive_seed_gap_restoration")
    if ref is None:
        return {}
    if ref.get("sha256") != TAIL_688110_GAP_REVIEW_SHA:
        raise QfqGateError("TAIL_688110_GAP_APPROVED_REVIEW_UNBOUND")
    review = json.loads(_source(ref, owner="688110 independent archive gap review").read_text())
    plan_ref, result_ref, root_ref = review.get("plan", {}), review.get("canary_result", {}), review.get("root_scope", {})
    if (plan_ref.get("sha256") != TAIL_688110_GAP_PLAN_SHA or result_ref.get("sha256") != TAIL_688110_GAP_RESULT_SHA
            or root_ref.get("sha256") != TAIL_688110_GAP_ROOT_SHA
            or review.get("schema") != "qfq_archive_seed_gap_restoration_review_v1"
            or review.get("verdict") != "REVIEWED/PASS_EXACT_688110_ARCHIVE_SEED_GAP"
            or review.get("code") != "688110.SH" or "688110.SH" not in observed
            or review.get("asof_date") != 20261023 or not review.get("reviewer_id")
            or review["reviewer_id"] in {"/root", "/root/local_panel_completion_main", "/root/local_panel_completion_writer"}
            or review.get("network_requests") != 0 or review.get("research_only") is not True
            or any(review.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))):
        raise QfqGateError("TAIL_688110_GAP_REVIEW_OR_ROOT_CHANGED")
    _source(root_ref, owner="approved exact 688110 gap scope")
    plan = json.loads(_source(plan_ref, owner="exact six archive whole rows").read_text())
    result = json.loads(_source(result_ref, owner="actual 688110 archive gap canary").read_text())
    acceptance_ref = review["independent_acceptance"]
    acceptance = json.loads(_source(acceptance_ref, owner="independent 688110 actual acceptance").read_text())
    if (acceptance.get("verdict") != review["verdict"] or acceptance.get("reviewer_id") != review["reviewer_id"]
            or ("code" in acceptance and acceptance["code"] != "688110.SH")
            or ("actual_result" in acceptance and acceptance["actual_result"] != result_ref)
            or acceptance.get("research_only") is not True
            or any(acceptance.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))):
        raise QfqGateError("TAIL_688110_GAP_INDEPENDENT_ACCEPTANCE_CONFLICT")
    if (plan.get("schema") != "R28_688110_EXACT_ARCHIVE_GAP_PLAN" or plan.get("code") != "688110.SH"
            or plan.get("original_native", {}).get("sha256") != observed["688110.SH"]["native"]["sha256"]
            or result.get("schema") != "R28_688110_ORIGINAL_ARCHIVE_GAP_CANARY_RESULT"
            or result.get("ts_code") != "688110.SH" or result.get("gap_plan") != plan_ref
            or result.get("original_response") != observed["688110.SH"].get("original_MAC_response")
            or result.get("physical_archive_dates") != plan.get("physical_archive_dates")
            or result.get("physical_archive_rows") != 6 or result.get("physical_provider_rows") != 4
            or result.get("added_dates") != [20261020, 20261021, 20261022, 20261023]
            or any(result.get(k) is not True for k in ("old_observed_native_prefix_unchanged", "old_native_prefix_unchanged",
                "old_selected_raw32_unchanged", "full_seed_gate_passed", "field_signature_gate_passed", "returned_continuity_gate_passed"))
            or any(result.get(k) is not False for k in ("canonical_modified", "default_pointer_modified", "admission_allowed"))):
        raise QfqGateError("TAIL_688110_GAP_ACTUAL_SCOPE_CHANGED")
    return dict(code="688110.SH", review_ref=ref, plan_ref=plan_ref, result_ref=result_ref, plan=plan, result=result,
                acceptance_ref=acceptance_ref, closure_refs=[ref, root_ref, plan_ref, result_ref, acceptance_ref])


def _tail_688110_gap_native_binding(context: dict, binding: dict, before_item: dict, retained: dict) -> dict:
    plan, result = context["plan"], context["result"]
    original, restored = binding.get("original_native_before", {}), binding["native_before"]
    if (any(ref not in retained.get("accepted_evidence", []) for ref in (context["review_ref"], context["acceptance_ref"]))
            or original != result.get("original_native_before") or restored != result.get("native_before")
            or original.get("sha256") != plan["original_native"]["sha256"]):
        raise QfqGateError("TAIL_688110_GAP_PHYSICAL_BINDING_CHANGED")
    old = _source(original, owner="original 688110 physical seed").read_bytes()
    new = _source(restored, owner="six-row restored 688110 seed").read_bytes()
    archives = [ref for ref in before_item["raw_files"] if ref.get("source_role") == "archive"]
    if len(archives) != 1 or archives[0].get("sha256") != plan["archive_payload"]["sha256"]:
        raise QfqGateError("TAIL_688110_GAP_ARCHIVE_CHANGED")
    archive = _source(archives[0], owner="already accepted 688110 whole archive").read_bytes()
    dates = [20261012, 20261013, 20261014, 20261015, 20261016, 20261019]
    rows = plan.get("rows", [])
    if (plan.get("record_bytes") != 32 or not old or len(old) % 32 or len(archive) % 32
            or plan.get("native_cutoff") != 20261009 or plan.get("archive_cutoff") != 20261019
            or int.from_bytes(old[-32:-28], "little") != 20261009
            or plan.get("archive_start_row_index") != 1165 or plan.get("archive_stop_row_index_exclusive") != 1171
            or len(archive) != 1171 * 32 or plan.get("physical_archive_dates") != dates or len(rows) != 6
            or any(row.get("trade_date") != dates[i] or row.get("archive_row_index") != 1165 + i
                   or row.get("archive_byte_offset") != (1165 + i) * 32 for i, row in enumerate(rows))):
        raise QfqGateError("TAIL_688110_GAP_EXACT_RECORD_SCOPE_CHANGED")
    gap = archive[1165 * 32:1171 * 32]
    if (hashlib.sha256(gap).hexdigest() != plan.get("archive_gap_bytes_sha256")
            or any(int.from_bytes(gap[i*32:i*32+4], "little") != dates[i]
                   or hashlib.sha256(gap[i*32:(i+1)*32]).hexdigest() != row.get("raw32_sha256") for i, row in enumerate(rows))
            or old + gap != new or hashlib.sha256(new).hexdigest() != plan.get("staged_seed_expected_sha256")):
        raise QfqGateError("TAIL_688110_GAP_NOT_EXACT_APPEND_ONLY_WHOLE_ROWS")
    return original


def _tail_original_native_binding(scope: dict, code: str, binding: dict,
                                  before_item: dict, retained: dict) -> dict:
    """Verify whole-row restoration; never relabel the frozen observed seed."""
    if code in scope.get("coherent_seeds", {}):
        return _tail_coherent_native_binding(scope, code, binding, before_item, retained)
    extension = scope.get("archive_seed_gap_extension", {})
    if extension and code == extension["code"]:
        return _tail_688110_gap_native_binding(extension, binding, before_item, retained)
    gap = scope.get("archive_seed_gaps", {})
    if gap and code == gap["code"]:
        return _tail_archive_gap_native_binding(gap, binding, before_item, retained)
    context = scope.get("restorations", {})
    if code not in context.get("planned", {}):
        if "original_native_before" in binding:
            raise QfqGateError("TAIL_SEED_RESTORATION_OUTSIDE_EXACT27:" + code)
        return binding["native_before"]
    plan, report = context["planned"][code], context["reports"][code]
    original, restored = binding.get("original_native_before", {}), binding["native_before"]
    if (context["review_ref"] not in retained.get("accepted_evidence", [])
            or report.get("original_native_before") != original
            or report.get("restored_native_before") != restored
            or original.get("sha256") != plan["target_native_before"]["sha256"]
            or report.get("trade_date") != 20260722 or plan.get("trade_date") != 20260722
            or plan.get("record_bytes") != 32):
        raise QfqGateError("TAIL_SEED_RESTORATION_PHYSICAL_BINDING_CHANGED:" + code)
    old = _source(original, owner="original observed seed " + code).read_bytes()
    new = _source(restored, owner="corrected physical seed " + code).read_bytes()
    archives = [ref for ref in before_item["raw_files"] if ref.get("source_role") == "archive"]
    if len(archives) != 1 or archives[0].get("sha256") != plan["archive_payload"]["sha256"]:
        raise QfqGateError("TAIL_SEED_RESTORATION_ARCHIVE_CHANGED:" + code)
    archive = _source(archives[0], owner="already selected archive winner " + code).read_bytes()
    offset, archive_offset = plan["native_byte_offset"], plan["archive_byte_offset"]
    if (type(offset) is not int or type(archive_offset) is not int or min(offset, archive_offset) < 0
            or offset % 32 or archive_offset % 32 or offset + 32 > len(old)
            or archive_offset + 32 > len(archive) or not old or len(old) % 32 or len(new) != len(old)):
        raise QfqGateError("TAIL_SEED_RESTORATION_RECORD_BOUNDARY_CHANGED:" + code)
    prior, winner = old[offset:offset + 32], archive[archive_offset:archive_offset + 32]
    if (hashlib.sha256(prior).hexdigest() != plan["native_original_row_sha256"]
            or hashlib.sha256(winner).hexdigest() != plan["archive_whole_row_sha256"]
            or any(int.from_bytes(row[:4], "little") != 20260722 for row in (prior, winner))
            or prior == winner or old[:offset] + winner + old[offset + 32:] != new):
        raise QfqGateError("TAIL_SEED_RESTORATION_NOT_EXACT_ARCHIVE_WHOLE_ROW:" + code)
    return original


def _tail_batch_v2_scope(value: dict, target: int) -> dict:
    binding_ref, addition_ref = value.get("source_binding", {}), value.get("accepted_archive_additions", {})
    if (binding_ref.get("sha256") != TAIL_BATCH_V2_SOURCE_BINDING_SHA
            or addition_ref.get("sha256") != TAIL_BATCH_V2_ARCHIVE_ADDITIONS_SHA):
        raise QfqGateError("TAIL_BATCH_V2_APPROVED_SCOPE_UNBOUND")
    binding = json.loads(_source(binding_ref, owner="approved exact tail batch").read_text())
    addition = json.loads(_source(addition_ref, owner="already accepted archive additions").read_text())
    rows = binding.get("source_binding_rows", [])
    indexed = {r["ts_code"]: r for r in rows}
    keys = binding.get("frozen_keys", [])
    codes = value["codes"]
    if (binding.get("schema") != "R19_FROZEN_SOURCE_KEYS_37_148"
            or binding.get("expected_stock_count") != 37 or binding.get("expected_key_count") != 148
            or len(rows) != len(indexed) or len(indexed) != 37 or set(codes) != set(indexed)
            or len(keys) != 148 or len({tuple(k) for k in keys}) != 148
            or sorted(keys) != sorted([[c, d] for c in codes for d in codes[c].get("added_dates", [])])
            or addition.get("schema") != "qfq_archive_only_history_additions_v1"
            or addition.get("asof_date") != target or len(addition.get("codes", {})) != 8
            or not set(addition["codes"]).issubset(codes)):
        raise QfqGateError("TAIL_BATCH_V2_EXACT_CODES_OR_KEYS_CHANGED")
    for code, row in indexed.items():
        if row.get("target_date") != target or row.get("expected_strict_new_keys") != [[code, d] for d in codes[code].get("added_dates", [])]:
            raise QfqGateError("TAIL_BATCH_V2_SOURCE_TARGET_OR_KEYS_CHANGED:" + code)
    review_ref = value["independent_raw_review"]
    review = json.loads(_source(review_ref, owner="actual independent batch raw review").read_text())
    reports = review.get("reports", [])
    approved = {r["code"]: r for r in reports}
    if (review.get("schema") != "qfq_native_tail_recovery_review_v2"
            or review.get("verdict") != "REVIEWED/PASS_EXACT_MAC_NATIVE_TAIL_BATCH_V2"
            or not review.get("reviewer_id") or review["reviewer_id"] in {
                "/root/local_panel_completion_writer", "/root/security_master_normalization_sol", "/root/current_mac_control"}
            or review.get("asof_date") != target or review.get("source_binding") != binding_ref
            or review.get("network_requests") != 0 or review.get("research_only") is not True
            or any(review.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))
            or len(reports) != len(approved) or set(approved) != set(codes)):
        raise QfqGateError("TAIL_BATCH_V2_ACTUAL_RAW_REVIEW_NOT_ACCEPTED")
    return dict(rows=indexed, archive_only=set(addition["codes"]), reports=approved, review_ref=review_ref,
                restorations=_tail_seed_restoration_scope(value, indexed),
                archive_seed_gaps=_tail_archive_seed_gap_scope(value, indexed),
                coherent_seeds=_tail_coherent_seed_scope(value, indexed),
                archive_seed_gap_extension=_tail_688110_gap_scope(value, indexed))


def _tail_batch_v2_code(scope: dict, code: str, binding: dict, before: dict, after: dict,
                        before_item: dict, after_item: dict, retained: dict, target: int) -> None:
    dates = binding["added_dates"]
    report, observed = scope["reports"][code], scope["rows"][code]
    before_ref, after_ref = binding["native_before"], binding["native_after"]
    original_ref = _tail_original_native_binding(scope, code, binding, before_item, retained)
    physical = binding["native_appended_dates"]
    if (scope["review_ref"] not in retained.get("accepted_evidence", [])
            or binding.get("independent_review") != scope["review_ref"]
            or original_ref.get("sha256") != observed["native"]["sha256"]
            or report.get("native_before") != before_ref or report.get("native_after") != after_ref
            or report.get("native_appended_dates") != physical or report.get("added_dates") != dates
            or report.get("provider_response") != observed["original_MAC_response"]
            or report.get("provider_query_started_utc") != observed["source_query_started_utc"]
            or not isinstance(physical, list) or not physical or physical != sorted(set(physical))
            or any(type(d) is not int or d > target for d in physical)
            or any(report.get(k) is not True for k in ("old_native_prefix_unchanged", "full_seed_gate_passed",
                "field_signature_gate_passed", "returned_continuity_gate_passed"))
            or report.get("old_keys_lost") != 0 or report.get("old_values_changed") != 0
            or report.get("buffer_admitted_as_full_history") is not False):
        raise QfqGateError("TAIL_BATCH_V2_PHYSICAL_OR_REVIEW_BINDING_CHANGED:" + code)
    _source(observed["original_MAC_response"], owner="reviewed original MAC response " + code)
    _native_tail_extension(dict(**before_ref, name="native", kind="day_bytes"),
                           dict(**after_ref, name="native", kind="day_bytes"), physical, code)
    old_bytes = Path(before_ref["path"]).read_bytes()
    old_last = int(np.frombuffer(old_bytes, dtype=np.dtype([("date", "<u4"), ("_", "V28")]))["date"][-1])
    if binding.get("native_cutoff") != old_last or report.get("native_cutoff") != old_last:
        raise QfqGateError("TAIL_BATCH_V2_PHYSICAL_CUTOFF_CHANGED:" + code)
    pairs = [{x["name"]: x for x in stock["sources"]} for stock in (before, after)]
    expected_before = {"archive"} if code in scope["archive_only"] else {"archive", "native"}
    if (len(pairs[0]) != len(before["sources"]) or len(pairs[1]) != len(after["sources"])
            or set(pairs[0]) != expected_before or set(pairs[1]) != {"archive", "native"}
            or pairs[0]["archive"] != pairs[1]["archive"]
            or any(pairs[1]["native"].get(k) != after_ref.get(k) for k in ("path", "sha256"))
            or pairs[1]["native"].get("kind") != "day_bytes"
            or ("native" in pairs[0] and (pairs[0]["native"].get("kind") != "day_bytes" or pairs[0]["native"].get("sha256") != original_ref.get("sha256")))):
        raise QfqGateError("TAIL_BATCH_V2_ARCHIVE_OR_NATIVE_ROLES_CHANGED:" + code)
    old_refs = {x["source_role"]: x for x in before_item["raw_files"]}
    new_refs = {x["source_role"]: x for x in after_item["raw_files"]}
    archive = pairs[0]["archive"]
    archive_bound = (old_refs.get("archive", {}).get("sha256") == archive.get("member_sha256")
                     if archive.get("kind") == "archive_member" else
                     archive.get("kind") == "day_bytes" and all(
                         old_refs.get("archive", {}).get(k) == archive.get(k) for k in ("path", "sha256")))
    if (len(old_refs) != len(before_item["raw_files"]) or len(new_refs) != len(after_item["raw_files"])
            or set(old_refs) != expected_before or set(new_refs) != {"archive", "native"}
            or old_refs["archive"] != new_refs["archive"]
            or any(new_refs["native"].get(k) != after_ref.get(k) for k in ("path", "sha256"))
            or not archive_bound
            or ("native" in old_refs and old_refs["native"].get("sha256") != original_ref.get("sha256"))):
        raise QfqGateError("TAIL_BATCH_V2_ITEM_RAW_ROLES_CHANGED:" + code)
    selected_before = _tail_selected_raw_rows(before_item["raw_files"], target)
    selected_after = _tail_selected_raw_rows(after_item["raw_files"], target)
    if (not selected_before or before_item.get("history_end_date") != max(selected_before)
            or set(selected_after) != set(selected_before) | set(dates) or set(selected_before) & set(dates)
            or any(selected_after[d] != row for d, row in selected_before.items())
            or report.get("old_selected_raw_sha256") != _tail_selected_bytes_sha(before_item["raw_files"], target)
            or report.get("staged_sha256") != _tail_selected_bytes_sha(after_item["raw_files"], target)):
        raise QfqGateError("TAIL_BATCH_V2_SELECTED_KEYS_OR_OLD_RAW_CHANGED:" + code)


def tail_delta_binding(ref: dict | None, *, snapshot: dict, pointers: dict[str, Path],
                       identity: dict, target: int, retained_history: dict | None) -> dict | None:
    """Verify a same-asof, independently accepted native-tail-only revision.

    All symbols remain in the snapshot. Unchanged active rows are an explicit
    Arrow-copy category, never disguised as inactive retained history.
    """
    if ref is None:
        return None
    value = json.loads(_source(ref, owner="tail delta contract").read_text())
    codes = value.get("codes", {})
    v2 = value.get("schema") == "qfq_native_tail_delta_v2"
    if (value.get("schema") not in {"qfq_native_tail_delta_v1", "qfq_native_tail_delta_v2"}
            or value.get("asof_date") != target
            or not isinstance(codes, dict) or not (len(codes) == 37 if v2 else 1 <= len(codes) <= 6)
            or any(not CODE.fullmatch(c) for c in codes) or not retained_history):
        raise QfqGateError("TAIL_DELTA_CONTRACT_INVALID")
    batch = _tail_batch_v2_scope(value, target) if v2 else None
    old = json.loads(_source(value["baseline_snapshot"], owner="delta baseline snapshot").read_text())
    if (old.get("asof_date") != target or set(old["symbols"]) != set(snapshot["symbols"])
            or not set(codes).issubset(old["symbols"]) or set(value.get("baseline_roles", {})) != set(pointers)):
        raise QfqGateError("TAIL_DELTA_ASOF_OR_MEMBERSHIP_CHANGED")
    original_core = _source(value["baseline_core"], owner="delta baseline computation kernel")
    if computation_kernel_sha(original_core) != computation_kernel_sha(Path(__file__)):
        raise QfqGateError("TAIL_DELTA_COMPUTATION_CHANGED")
    for role, pointer in pointers.items():
        bound = value["baseline_roles"][role]
        path = _source(bound, owner="delta baseline " + role)
        meta = panel_contract(path)
        if (path != Path(pointer.read_text(encoding="utf-8-sig").strip())
                or meta.get("generation_id") != value["baseline_generation_id"]
                or meta.get("input_sha256") != canonical_sha(old) or meta.get("asof_date") != target
                or meta.get("adapter_sha256") != sha(original_core)
                or any(meta.get(k) != v for k, v in identity.items() if k not in {"adapter_sha256", "input_sha256"})
                or not set(USER_FORMULA_SIGNAL_FIELDS).issubset(pq.ParquetFile(path).schema_arrow.names)):
            raise QfqGateError("TAIL_DELTA_BASELINE_OR_FORMULA_CHANGED:" + role)
    changed_top = {"symbols", "source_files", "revision", "observed_at", "history_extension", "history_retention_binding"}
    if ({k: v for k, v in old.items() if k not in changed_top}
            != {k: v for k, v in snapshot.items() if k not in changed_top}):
        raise QfqGateError("TAIL_DELTA_NON_RAW_SNAPSHOT_CHANGED")
    if not all(ref in snapshot["source_files"] for ref in old["source_files"]):
        raise QfqGateError("TAIL_DELTA_OLD_SOURCE_CLOSURE_LOST")
    retained = snapshot.get("history_retention_binding")
    if not isinstance(retained, dict) or snapshot.get("history_extension") is not None:
        raise QfqGateError("TAIL_DELTA_FUTURE_RETENTION_UNBOUND")
    if ({k: v for k, v in retained_history.items() if k not in {"source_config", "accepted_evidence"}}
            != {k: v for k, v in retained.items() if k not in {"source_config", "accepted_evidence"}}
            or not all(x in retained.get("accepted_evidence", []) for x in retained_history.get("accepted_evidence", []))):
        raise QfqGateError("TAIL_DELTA_SOURCE_POLICY_CHANGED")
    configs = [json.loads(_source(x["source_config"], owner="delta whole-row config").read_text())
               for x in (retained_history, retained)]
    if ({k: v for k, v in configs[0].items() if k != "stocks"}
            != {k: v for k, v in configs[1].items() if k != "stocks"}):
        raise QfqGateError("TAIL_DELTA_SOURCE_CONFIG_POLICY_CHANGED")
    stocks = [{x["code"]: x for x in c["stocks"]} for c in configs]
    if (set(stocks[0]) != set(stocks[1]) or not set(codes).issubset(stocks[0])
            or any(len(stocks[i]) != len(configs[i]["stocks"]) for i in (0, 1))):
        raise QfqGateError("TAIL_DELTA_SOURCE_MEMBERSHIP_CHANGED")
    for code, before in stocks[0].items():
        after = stocks[1][code]
        if code not in codes:
            if before != after:
                raise QfqGateError("TAIL_DELTA_THIRD_CODE_SOURCE_CHANGED:" + code)
            continue
        dates = codes[code].get("added_dates")
        if (not isinstance(dates, list) or not dates or dates != sorted(set(dates))
                or any(type(d) is not int or d > target for d in dates)):
            raise QfqGateError("TAIL_DELTA_DATE_CONTRACT_INVALID:" + code)
        if not v2:
            review = json.loads(_source(codes[code]["independent_review"], owner="tail recovery review " + code).read_text())
            if review.get("verdict") != "REVIEWED/PASS_ISOLATED_TWO_STOCK_TAIL_RECOVERY_ONLY":
                raise QfqGateError("TAIL_DELTA_RECOVERY_REVIEW_NOT_ACCEPTED:" + code)
            approved = [row for row in review.get("reports", []) if row.get("code") == code]
            if (codes[code]["independent_review"] not in retained.get("accepted_evidence", [])
                    or len(approved) != 1 or approved[0].get("added_dates") != dates
                    or approved[0].get("old_keys_lost") != 0 or approved[0].get("old_values_changed") != 0
                    or approved[0].get("old_raw32_prefix_unchanged") is not True
                    or approved[0].get("buffer_admitted_as_full_history") is not False
                    or approved[0].get("staged_sha256") != _tail_selected_bytes_sha(snapshot["symbols"][code]["raw_files"], target)):
                raise QfqGateError("TAIL_DELTA_REVIEW_CODE_KEYS_OR_COMPLETE_SOURCE_CONFLICT:" + code)
        if ({k: v for k, v in before.items() if k != "sources"}
                != {k: v for k, v in after.items() if k != "sources"}):
            raise QfqGateError("TAIL_DELTA_SOURCE_STOCK_METADATA_CHANGED:" + code)
        if v2:
            _tail_batch_v2_code(batch, code, codes[code], before, after, old["symbols"][code],
                                snapshot["symbols"][code], retained, target)
        else:
            pairs = [{x["name"]: x for x in stock["sources"]} for stock in (before, after)]
            if (len(pairs[0]) != len(before["sources"]) or len(pairs[1]) != len(after["sources"])
                    or set(pairs[0]) != set(pairs[1]) or "native" not in pairs[0]
                    or any(pairs[0][k] != pairs[1][k] for k in pairs[0] if k != "native")):
                raise QfqGateError("TAIL_DELTA_ARCHIVE_OR_SOURCE_ROLES_CHANGED:" + code)
            _native_tail_extension(pairs[0]["native"], pairs[1]["native"], dates, code)
    if not all(x in snapshot["source_files"] for x in [retained["source_config"], retained["source_policy"],
            *retained.get("accepted_evidence", [])]):
        raise QfqGateError("TAIL_DELTA_NEW_SOURCE_CLOSURE_UNBOUND")
    item_metadata = {"source_config", "accepted_evidence"}
    for code, before in old["symbols"].items():
        after = snapshot["symbols"][code]
        allowed = item_metadata | ({"raw_files", "history_end_date"} if code in codes else set())
        if ({k: v for k, v in before.items() if k not in allowed}
                != {k: v for k, v in after.items() if k not in allowed}):
            raise QfqGateError("TAIL_DELTA_EVENT_OR_THIRD_CODE_INPUT_CHANGED:" + code)
        if after.get("source_config") != retained["source_config"]:
            raise QfqGateError("TAIL_DELTA_SYMBOL_RETENTION_CONFLICT:" + code)
        if not all(x in after.get("accepted_evidence", []) for x in before.get("accepted_evidence", [])):
            raise QfqGateError("TAIL_DELTA_ACCEPTED_EVIDENCE_LOST:" + code)
        if code in codes:
            if min(codes[code]["added_dates"]) <= before["history_end_date"] or after["history_end_date"] != max(codes[code]["added_dates"]):
                raise QfqGateError("TAIL_DELTA_NOT_TAIL_ONLY:" + code)
            old_refs = {x["source_role"]: x for x in before["raw_files"]}
            new_refs = {x["source_role"]: x for x in after["raw_files"]}
            if not v2 and (set(old_refs) != set(new_refs) or len(new_refs) != len(after["raw_files"])
                    or any(old_refs[k] != new_refs[k] for k in old_refs if k != "native")
                    or any(new_refs["native"].get(k) != stocks[1][code]["sources"][[x["name"] for x in stocks[1][code]["sources"]].index("native")].get(k) for k in ("path", "sha256"))):
                raise QfqGateError("TAIL_DELTA_NATIVE_ITEM_BINDING_CHANGED:" + code)
    if v2 and not all(x in snapshot["source_files"] for x in (
            value["source_binding"], value["accepted_archive_additions"], value["independent_raw_review"])):
        raise QfqGateError("TAIL_BATCH_V2_SOURCE_CLOSURE_UNBOUND")
    if v2 and batch.get("restorations") and not all(x in snapshot["source_files"] for x in (
            batch["restorations"]["review_ref"], batch["restorations"]["plan_ref"])):
        raise QfqGateError("TAIL_SEED_RESTORATION_SOURCE_CLOSURE_UNBOUND")
    if v2 and batch.get("archive_seed_gaps") and not all(x in snapshot["source_files"] for x in (
            batch["archive_seed_gaps"]["review_ref"], batch["archive_seed_gaps"]["plan_ref"],
            batch["archive_seed_gaps"]["result_ref"])):
        raise QfqGateError("TAIL_ARCHIVE_GAP_SOURCE_CLOSURE_UNBOUND")
    if v2:
        contexts = list(batch.get("coherent_seeds", {}).values())
        if batch.get("archive_seed_gap_extension"):
            contexts.append(batch["archive_seed_gap_extension"])
        if any(ref not in snapshot["source_files"] for context in contexts for ref in context["closure_refs"]):
            raise QfqGateError("TAIL_OPTIONAL_SEED_RECOVERY_SOURCE_CLOSURE_UNBOUND")
    return {**value, "binding_ref": ref}


def tail_delta_prefix(old: pa.Table, fresh: pa.Table, dates: list[int], code: str) -> list[dict]:
    """Old prefix values stay exact; enumerate only original asof/lineage changes."""
    old_dates = [int(x) for x in old["trade_date"].to_pylist()]
    new_dates = [int(x) for x in fresh["trade_date"].to_pylist()]
    if (len(set(old_dates)) != len(old_dates) or len(set(new_dates)) != len(new_dates)
            or set(new_dates) != set(old_dates) | set(dates) or set(old_dates) & set(dates)):
        raise QfqGateError("TAIL_DELTA_OUTPUT_KEYS_CHANGED:" + code)
    positions = {d: i for i, d in enumerate(new_dates)}
    prefix = fresh.take(pa.array([positions[d] for d in old_dates]))
    changes = []
    for name in old.schema.names:
        if pa.types.is_dictionary(old[name].type) and pa.types.is_dictionary(prefix[name].type):
            left = old[name].combine_chunks().dictionary_decode()
            right = prefix[name].combine_chunks().dictionary_decode()
            equal = left.is_null().equals(right.is_null()) and left.to_pandas().equals(right.to_pandas())
        else:
            equal = old[name].to_pandas().equals(prefix[name].to_pandas())
        if equal:
            continue
        if name not in TAIL_DELTA_ASOF_FIELDS | {"raw_source_ref_sha256"}:
            raise QfqGateError("TAIL_DELTA_PREFIX_VALUE_CHANGED:" + code + ":" + name)
        # These values still come directly from original rebuild_symbol and
        # merge_rebuilt. No replacement or equality-forcing is performed here.
        a, b = old[name].to_pandas(), prefix[name].to_pandas()
        for i, date in enumerate(old_dates):
            left, right = a.iloc[i], b.iloc[i]
            if (pd.isna(left) and pd.isna(right)) or left == right:
                continue
            changes.append(dict(code=code, trade_date=date, field=name,
                                before=None if pd.isna(left) else left.item() if hasattr(left, "item") else left,
                                after=None if pd.isna(right) else right.item() if hasattr(right, "item") else right,
                                reason="ORIGINAL_ASOF_DISPLAY" if name in TAIL_DELTA_ASOF_FIELDS else "BOUND_NATIVE_SOURCE_SHA_REVISION"))
    return changes


def archive_addition_binding(ref: dict | None, *, snapshot: dict, pointers: dict[str, Path],
                             identity: dict, target: int, retained_history: dict | None) -> dict | None:
    """A separate bounded membership addition; never a native-tail exception.

    Both original raw keys/bytes and adjustment inputs need independently
    accepted, exact-code receipts. The ordinary formula/publication gates still
    apply after this input binding. No missing current-date bar is synthesized.
    """
    if ref is None:
        return None
    value = json.loads(_source(ref, owner="archive addition contract").read_text())
    codes = value.get("codes", {})
    if (value.get("schema") != "qfq_archive_only_history_additions_v1" or value.get("asof_date") != target
            or not isinstance(codes, dict) or not 1 <= len(codes) <= 8 or not retained_history
            or any(not CODE.fullmatch(c) for c in codes)):
        raise QfqGateError("ARCHIVE_ADDITION_CONTRACT_INVALID")
    old = json.loads(_source(value["baseline_snapshot"], owner="archive addition baseline input").read_text())
    if (old.get("asof_date") != target or set(old["symbols"]) & set(codes)
            or set(snapshot["symbols"]) != set(old["symbols"]) | set(codes)
            or set(value.get("baseline_roles", {})) != set(pointers)):
        raise QfqGateError("ARCHIVE_ADDITION_BASELINE_OR_NEW_MEMBERSHIP_CONFLICT")
    core = _source(value["baseline_core"], owner="archive addition original kernel")
    if computation_kernel_sha(core) != computation_kernel_sha(Path(__file__)):
        raise QfqGateError("ARCHIVE_ADDITION_COMPUTATION_CHANGED")
    for role, pointer in pointers.items():
        path = _source(value["baseline_roles"][role], owner="archive addition original " + role)
        meta = panel_contract(path)
        if (path != Path(pointer.read_text(encoding="utf-8-sig").strip())
                or meta.get("generation_id") != value["baseline_generation_id"]
                or meta.get("input_sha256") != canonical_sha(old) or meta.get("asof_date") != target
                or meta.get("adapter_sha256") != sha(core)
                or any(meta.get(k) != v for k, v in identity.items() if k not in {"adapter_sha256", "input_sha256"})
                or set(codes) & _panel_symbols(path)
                or not set(USER_FORMULA_SIGNAL_FIELDS).issubset(pq.ParquetFile(path).schema_arrow.names)):
            raise QfqGateError("ARCHIVE_ADDITION_BASELINE_FORMULA_OR_OLD_CODE_CONFLICT:" + role)
    changed_top = {"symbols", "source_files", "revision", "observed_at", "history_retention_binding"}
    if ({k: v for k, v in old.items() if k not in changed_top}
            != {k: v for k, v in snapshot.items() if k not in changed_top}):
        raise QfqGateError("ARCHIVE_ADDITION_OLD_POLICY_OR_FLOOR_CHANGED")
    retained = snapshot.get("history_retention_binding")
    if (not isinstance(retained, dict)
            or {k: v for k, v in retained_history.items() if k not in {"source_config", "accepted_evidence"}}
            != {k: v for k, v in retained.items() if k not in {"source_config", "accepted_evidence"}}
            or not all(x in retained.get("accepted_evidence", []) for x in retained_history.get("accepted_evidence", []))
            or not all(x in snapshot["source_files"] for x in old["source_files"])):
        raise QfqGateError("ARCHIVE_ADDITION_RETENTION_POLICY_OR_SOURCE_CLOSURE_CHANGED")
    configs = [json.loads(_source(x["source_config"], owner="archive addition original source config").read_text())
               for x in (retained_history, retained)]
    stocks = [{row["code"]: row for row in cfg["stocks"]} for cfg in configs]
    if (any(len(stocks[i]) != len(configs[i]["stocks"]) for i in (0, 1))
            or {k: v for k, v in configs[0].items() if k != "stocks"}
            != {k: v for k, v in configs[1].items() if k != "stocks"}
            or set(stocks[0]) & set(codes) or set(stocks[1]) != set(stocks[0]) | set(codes)
            or any(stocks[1][c] != row for c, row in stocks[0].items())):
        raise QfqGateError("ARCHIVE_ADDITION_OLD_SOURCE_CONFIG_CHANGED")
    for code, before in old["symbols"].items():
        after = snapshot["symbols"][code]
        if ({k: v for k, v in before.items() if k not in {"source_config", "accepted_evidence"}}
                != {k: v for k, v in after.items() if k not in {"source_config", "accepted_evidence"}}
                or after.get("source_config") != retained["source_config"]
                or not all(x in after.get("accepted_evidence", []) for x in before.get("accepted_evidence", []))):
            raise QfqGateError("ARCHIVE_ADDITION_OLD_SYMBOL_CHANGED:" + code)
    archives = {r["path"]: r for r in retained.get("archive_refs", [])}
    for code, binding in codes.items():
        item = snapshot["symbols"][code]
        dates = binding.get("dates")
        if (not isinstance(dates, list) or not dates or dates != sorted(set(dates))
                or any(type(d) is not int or not 19000101 < d <= target for d in dates)
                or item.get("history_start_date") != dates[0] or item.get("history_end_date") != dates[-1]
                or item.get("compute_start_date", dates[0]) != dates[0]
                or item.get("required_output_start_date", dates[0]) != dates[0]
                or item.get("event_coverage_complete") is not True
                or not isinstance(item.get("source_method"), str) or not item["source_method"]
                or set(item.get("publish_roles", [])) != set(pointers)
                or item.get("source_config") != retained["source_config"]
                or code in snapshot.get("quarantine_symbols", {}) or code in snapshot.get("legacy_preservation_codes", [])
                or code in snapshot.get("retained_history_codes", [])):
            raise QfqGateError("ARCHIVE_ADDITION_EXACT_INPUT_WINDOW_UNBOUND:" + code)
        sources = stocks[1][code].get("sources", [])
        refs = item.get("raw_files", [])
        if (len(sources) != 1 or sources[0].get("name") != "archive" or sources[0].get("kind") != "archive_member"
                or sources[0].get("path") not in archives or len(refs) != 1 or refs[0].get("source_role") != "archive"
                or refs[0].get("original_ref") != sources[0] or refs[0].get("sha256") != sources[0].get("member_sha256")):
            raise QfqGateError("ARCHIVE_ADDITION_ORIGINAL_MEMBER_BINDING_CONFLICT:" + code)
        payload = _source(refs[0], owner="archive addition original member bytes").read_bytes()
        if len(payload) != len(dates) * 32:
            raise QfqGateError("ARCHIVE_ADDITION_SOURCE_RECORD_COUNT_CHANGED:" + code)
        actual_dates = np.frombuffer(payload, dtype=np.dtype([("date", "<u4"), ("_", "V28")]))["date"].astype(int).tolist()
        if actual_dates != dates:
            raise QfqGateError("ARCHIVE_ADDITION_SOURCE_DATE_KEYS_CHANGED:" + code)
        adjustment_sources = binding.get("adjustment_source_files")
        if (not isinstance(adjustment_sources, list) or not adjustment_sources
                or not all(x in snapshot["source_files"] for x in adjustment_sources)):
            raise QfqGateError("ARCHIVE_ADDITION_ADJUSTMENT_SOURCE_PROVENANCE_UNBOUND:" + code)
        for source in adjustment_sources:
            _source(source, owner="archive addition accepted adjustment evidence")
        for kind, verdict, expected in (
            ("raw_review", "REVIEWED/PASS_ARCHIVE_ONLY_SOURCE_KEYS_AND_BYTES",
             dict(original_ref=sources[0], raw32_sha256=sha(Path(refs[0]["path"])), dates_sha256=canonical_sha(dates),
                  rows=len(dates), first_date=dates[0], last_date=dates[-1])),
            ("adjustment_review", "REVIEWED/PASS_ARCHIVE_ADDITION_ADJUSTMENT_INPUTS",
             dict(events_sha256=canonical_sha(item["events"]), source_method=item.get("source_method"),
                  history_coverage_start_date=dates[0], history_coverage_end_date=target,
                  source_files=adjustment_sources))):
            review_ref = binding[kind]
            review = json.loads(_source(review_ref, owner="archive addition " + kind).read_text())
            if (review.get("verdict") != verdict or not review.get("reviewer_id")
                    or review.get("reviewer_id") == "/root/local_panel_completion_writer"
                    or review.get("asof_date") != target or review.get("codes", {}).get(code) != expected
                    or review_ref not in retained.get("accepted_evidence", [])
                    or review_ref not in item.get("accepted_evidence", [])):
                raise QfqGateError("ARCHIVE_ADDITION_INDEPENDENT_" + kind.upper() + "_UNBOUND:" + code)
    if not all(x in snapshot["source_files"] for x in [retained["source_config"], retained["source_policy"],
            *retained.get("archive_refs", []), *retained.get("accepted_evidence", [])]):
        raise QfqGateError("ARCHIVE_ADDITION_NEW_SOURCE_CLOSURE_UNBOUND")
    return {**value, "binding_ref": ref}


def _symbol_checkpoint(code, item, target, identity, parts_root, recovered, driver):
    checkpoint = parts_root / (code + ".parquet")
    checkpoint_receipt = parts_root / (code + ".receipt.json")
    fingerprint = canonical_sha(dict(code=code, item=item, **identity))
    if checkpoint.is_file() and checkpoint_receipt.is_file():
        check = panel_contract(checkpoint)
        bound = json.loads(checkpoint_receipt.read_text())
        if check.get("checkpoint_id") == fingerprint and bound.get("sha256") == sha(checkpoint):
            return code, checkpoint
    if code in recovered and recovered[code].get("read_only_original") is True:
        return code, _partial_checkpoint_file(recovered[code])
    if code in recovered:
        ref = recovered[code]["artifact"]
        computed = pq.read_table(_source(ref, owner="reused pure computation " + code)).to_pandas()
        if set(computed.ts_code.astype(str)) != {code}:
            raise QfqGateError("CHECKPOINT_RECOVERY_ROW_CODE_CONFLICT:" + code)
    else:
        computed = rebuild_symbol(code, item, target, driver)
    table = pa.Table.from_pandas(computed, preserve_index=False)
    table = table.replace_schema_metadata({META_KEY: json.dumps(dict(checkpoint_id=fingerprint)).encode()})
    temporary = checkpoint.with_suffix(".pending")
    pq.write_table(table, temporary, compression="zstd")
    os.replace(temporary, checkpoint)
    _json(checkpoint_receipt, dict(checkpoint_id=fingerprint, sha256=sha(checkpoint)))
    return code, checkpoint

_PROCESS_DRIVER = None


def _initialize_symbol_process(driver_path: str, formula_path: str):
    global _PROCESS_DRIVER
    if not Path(driver_path).is_absolute() or not Path(formula_path).is_absolute():
        raise QfqGateError("PROCESS_AUTHORITY_PATH_NOT_ABSOLUTE")
    _PROCESS_DRIVER, _ = authorities(Path(driver_path), Path(formula_path))


def _symbol_process_task(payload):
    code, item, target, identity, parts_root, recovered = payload
    try:
        code, path = _symbol_checkpoint(code, item, target, identity, Path(parts_root), recovered, _PROCESS_DRIVER)
        return code, str(path), None
    except QfqGateError as exc:
        # Parent owns the quarantine decision and the shared receipt dictionary.
        return code, None, str(exc)


def _same_asof_repair_reference(target: int) -> dict | None:
    if str(target) != os.environ.get("V4_A_QFQ_SOURCE_REPAIR_DATE"):
        return None
    return dict(path=os.environ["V4_A_QFQ_SOURCE_REPAIR_INPUT"],
                sha256=os.environ["V4_A_QFQ_SOURCE_REPAIR_INPUT_SHA256"])


def _same_asof_owner_math_sha(path: Path) -> str:
    excluded = {"run_daily_rebuild", "_same_asof_repair_reference", "_same_asof_owner_math_sha",
                "_same_asof_stock_dependencies", "_same_asof_price_reuse", "_retained_turnover_context",
                "_same_asof_arrow_unchanged", "checkpoint_recovery",
                "_research_cache_semantics"}
    nodes = []
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.FunctionDef) and node.name in excluded:
            continue
        if isinstance(node, ast.Import) and len(node.names) == 1 and node.names[0].name == "pyarrow.compute":
            continue
        nodes.append(ast.dump(node, include_attributes=False))
    return canonical_sha(nodes)


def _same_asof_stock_dependencies(item: dict) -> dict:
    # Only these proof/observation fields are not read by the original kernel.
    # Every other key, raw byte SHA, ordering and date filter stays in the key.
    value = {k: v for k, v in item.items() if k not in {
        "source_config", "accepted_evidence", "provider_response_scope", "source_method"}}
    value["raw_files"] = [{k: v for k, v in ref.items() if k not in {"path", "original_ref", "native_update_receipt"}}
                          for ref in item["raw_files"]]
    return value


def _same_asof_price_reuse(ref: dict, *, snapshot: dict, contracts: dict, currents: dict,
                           baseline_hashes: dict, identity: dict, target: int, journal: Path,
                           price_field_basis: dict) -> dict:
    """Exact reviewed same-date source revision; no fallback to all-stock rebuild."""
    value = json.loads(_source(ref, owner="same-asof source repair input").read_text())
    if (value.get("schema") != "qfq_same_asof_source_repair_v1" or value.get("asof_date") != target
            or value.get("RESEARCH_ONLY") is not True
            or any(value.get(k) is not False for k in ("production_allowed", "buy_gate_updated", "orders_sent"))):
        raise QfqGateError("SAME_ASOF_REPAIR_CONTRACT_INVALID")
    committed = json.loads(journal.read_text())
    if (committed.get("status") != "COMMITTED" or set(currents) != {"selector", "backtest"}
            or any(committed.get("after", {}).get(r, "").strip() != str(p) for r, p in currents.items())):
        raise QfqGateError("SAME_ASOF_REPAIR_NOT_CURRENT_COMMITTED_PAIR")
    old_snapshot = _source(value["baseline_snapshot"], owner="same-asof committed snapshot")
    old = json.loads(old_snapshot.read_text())
    receipt = json.loads(_source(value["baseline_receipt"], owner="same-asof committed receipt").read_text())
    core = _source(value["baseline_core"], owner="same-asof original computation")
    accepted_owner = _source(value["accepted_owner_source"], owner="same-asof accepted owner")
    if (old.get("asof_date") != target or snapshot.get("asof_date") != target
            or computation_kernel_sha(core) != computation_kernel_sha(Path(__file__))
            or _same_asof_owner_math_sha(accepted_owner) != _same_asof_owner_math_sha(Path(__file__))):
        raise QfqGateError("SAME_ASOF_REPAIR_MATH_OR_DATE_CHANGED")
    proof = json.loads(_source(value["factor_equivalence"], owner="reviewed metadata-only factor equivalence").read_text())
    review = json.loads(_source(proof["independent_review"], owner="factor equivalence independent review").read_text())
    if target == 20261110:
        prior_factor = _source(value["baseline_factor_source"], owner="D10 original factor owner")
        current_factor = Path(__file__).with_name("research_panel_factor_cache.py")
        accepted_factor = _source(value["accepted_factor_source"], owner="D10 unchanged factor owner")
        control = json.loads(_source(proof["metadata_control_equivalence"], owner="reviewed metadata control").read_text())
        if (proof.get("status") != "PASS_INPUT_EVENT_VOLUME_EQUIVALENCE"
                or proof.get("independent_review_status") != "PASS" or review.get("verdict") != "PASS"
                or proof.get("reviewer_id") != review.get("reviewer")
                or proof.get("code_binding", {}).get("adapter_sha256") != sha(accepted_owner)
                or control.get("candidate_source", {}).get("sha256") != sha(accepted_owner)
                or control.get("mathematical_definitions_changed") is not False
                or control.get("computation_kernel_sha256") != computation_kernel_sha(core)
                or not sha(prior_factor) == sha(accepted_factor) == sha(current_factor) == identity.get("factor_cache_sha256")):
            raise QfqGateError("SAME_ASOF_D10_REVIEWED_MATH_OR_FACTOR_UNBOUND")
    else:
        factor_ast = json.loads(_source(proof["factor_ast_equivalence"], owner="factor equivalence AST").read_text())
        prior_factor = _source(value["baseline_factor_source"], owner="same-asof original factor owner")
        current_factor = Path(__file__).with_name("research_panel_factor_cache.py")
        accepted_factor = _source(value["accepted_factor_source"], owner="R6 accepted factor owner")
        def factor_math(path):
            return canonical_sha([ast.dump(n, include_attributes=False) for n in ast.parse(path.read_text()).body
                if not (isinstance(n, ast.FunctionDef) and n.name in {"_verified_sop_skip", "_reviewed_policy_lifecycle_fact", "collect_research_metadata", "_same_asof_metadata_records"})])
        if (proof.get("status") != "PASS_INPUT_EVENT_VOLUME_EQUIVALENCE"
                or proof.get("independent_review_status") != "PASS" or review.get("status") != "PASS"
                or proof.get("reviewer_id") != review.get("reviewer")
                or factor_ast.get("baseline", {}).get("sha256") != sha(prior_factor)
                or factor_ast.get("candidate", {}).get("sha256") != sha(accepted_factor)
                or identity.get("factor_cache_sha256") != sha(current_factor)
                or factor_math(prior_factor) != factor_math(accepted_factor)
                or factor_math(accepted_factor) != factor_math(current_factor)):
            raise QfqGateError("SAME_ASOF_REPAIR_FACTOR_MATH_UNBOUND")
    policies = [json.loads(_source(value[k], owner=k).read_text())
                for k in ("baseline_source_policy", "current_source_policy")]
    current_policy = Path(__file__).resolve().parents[1] / "contracts/a_share_daily_source_policy.json"
    if sha(current_policy) != value["current_source_policy"]["sha256"]:
        raise QfqGateError("SAME_ASOF_REPAIR_CURRENT_POLICY_DRIFT")
    for key in ("calendar", "calendar_adapter"):
        if policies[0].get(key) != policies[1].get(key):
            raise QfqGateError("SAME_ASOF_REPAIR_CALENDAR_CHANGED")
        _source(policies[0][key], owner="same-asof calendar dependency")
    for key in ("schema", "price_basis", "price_rounding", "volume_basis", "volume_adjustment", "amount_basis", "convention"):
        if old.get(key) != snapshot.get(key):
            raise QfqGateError("SAME_ASOF_REPAIR_BASIS_CHANGED:" + key)
    context = {"turnover_rate_pct", "float_share_10k"} | TURNOVER_CONTEXT_FIELDS
    for role, path in currents.items():
        bound = value["baseline_roles"][role];meta = contracts[role]
        if (bound.get("path") != str(path) or bound.get("sha256") != baseline_hashes[role]
                or receipt.get("candidates", {}).get(role) != str(path)
                or receipt.get("candidate_sha256", {}).get(role) != baseline_hashes[role]
                or meta.get("generation_id") != receipt.get("generation_id")
                or meta.get("asof_date") != target or meta.get("input_sha256") != canonical_sha(old)
                or meta.get("adapter_sha256") != sha(core)
                or meta.get("factor_cache_sha256") != sha(prior_factor)
                or meta.get("adjustment_snapshot") != value["baseline_snapshot"]
                or any(meta.get(k) != v for k, v in identity.items()
                       if k not in {"adapter_sha256", "factor_cache_sha256", "input_sha256", "turnover_input_sha256"})
                or {k: v for k, v in meta.get("field_basis", {}).items() if k not in context}
                   != {k: v for k, v in price_field_basis.items() if k not in context}):
            raise QfqGateError("SAME_ASOF_REPAIR_BASELINE_OR_FORMULA_UNBOUND:" + role)
    source = json.loads(_source(value["source_admission"], owner="same-asof completed source admission").read_text())
    if target == 20261110:
        plan = json.loads(_source(value["native_execution_plan"], owner="reviewed D10 native input plan").read_text())
        expected_native = {row["target_path"]:row["expected_after_sha256"] for row in plan["six_native_updates"]}
        expected_native[plan["archive_688496"]["source"]["path"]] = plan["archive_688496"]["native_expected_after"]["sha256"]
        expected_native[plan["native_920202"]["target_path"]] = plan["native_920202"]["source"]["sha256"]
        actual_native = {row["path"]:row["after_sha256"] for row in source.get("items", [])}
        if (source.get("status") != "EIGHT_NATIVE_COMPLETE_NO_FORMULA_OR_PANEL_BUILD"
                or source.get("source_mode") != "CAPTURE_REPLAY" or source.get("executed") is not True
                or source.get("network_requests") != 0 or source.get("target_date") != target
                or source.get("RESEARCH_ONLY") is not True or len(source.get("items", [])) != 8
                or actual_native != expected_native
                or any(row.get("status") not in {"APPLIED_NATIVE_ONLY", "REUSED_ALREADY_APPLIED"} for row in source["items"])):
            raise QfqGateError("SAME_ASOF_D10_ACTUAL_NATIVE_COMPLETION_UNBOUND")
        for path, digest in actual_native.items():
            _source(dict(path=path, sha256=digest), owner="D10 applied original native")
        allowed = value.get("allowed_changed_codes")
        expected = {"002623.SZ", "605258.SH", "601326.SH", "000972.SZ", "002827.SZ", "300237.SZ", "688496.SH", "920202.BJ", "301314.SZ"}
        if not isinstance(allowed, list) or len(allowed) != 9 or set(allowed) != expected:
            raise QfqGateError("SAME_ASOF_D10_EXACT_AFFECTED_SCOPE_UNBOUND")
    else:
        source = json.loads(_source(value["source_admission"], owner="same-asof completed source admission").read_text())
        if (str(source.get("target_date")) != str(target) or source.get("technical_failure_count") != 0
                or source.get("failures") or source.get("RESEARCH_ONLY") is not True):
            raise QfqGateError("SAME_ASOF_REPAIR_SOURCE_ADMISSION_UNBOUND")
        allowed = value.get("allowed_changed_codes")
        if not isinstance(allowed, list) or len(allowed) != 44 or len(set(allowed)) != 44:
            raise QfqGateError("SAME_ASOF_REPAIR_EXACT44_SCOPE_UNBOUND")
    available = set(snapshot["symbols"]);before = old["symbols"];changed = {};reused = []
    checked = set()
    for code, item in snapshot["symbols"].items():
        for raw in item["raw_files"]:
            key = (raw["path"], raw["sha256"])
            if key not in checked:
                _source(raw, owner="same-asof current full prefix " + code);checked.add(key)
        metadata_only = False
        if target == 20261110 and code == "301314.SZ" and code in before:
            fact_ref = value["metadata_only_301314_fact"]
            fact = json.loads(_source(fact_ref, owner="D10 prior accepted source fact").read_text())
            parity = json.loads(_source(value["metadata_only_301314_parity"], owner="D10 whole native source parity").read_text())
            metadata_only = (fact_ref in snapshot["history_retention_binding"]["accepted_evidence"]
                and before[code].get("raw_files") == fact.get("raw_refs")
                and before[code].get("events") == item.get("events") == fact.get("events")
                and fact.get("source_generation") == receipt.get("generation_id")
                and parity.get("matched_prior_both_role_fact") is True and parity.get("rows") == 868
                and parity.get("source_config") == snapshot["history_retention_binding"]["source_config"]
                and len(item["raw_files"]) == 1 and item["raw_files"][0]["sha256"] == parity["native"]["sha256"])
            if not metadata_only:
                raise QfqGateError("SAME_ASOF_D10_METADATA_ONLY_SOURCE_PARITY_REQUIRED")
        if metadata_only or (code in before and _same_asof_stock_dependencies(before[code]) == _same_asof_stock_dependencies(item)):
            reused.append(code)
        else:
            changed[code] = dict(reason="CHANGED_OR_NEW_REAL_PRICE_DEPENDENCIES")
    removed = set(before) - available
    extra_no_bar = (set(changed) | removed) - set(allowed)
    if target == 20261110 and extra_no_bar:
        facts = json.loads(_source(plan["seven_status_policy"]["source_facts"], owner="D10 exact no-bar facts").read_text())
        symbols = {row["symbol"] for row in facts["rows"] if row.get("target_has_no_current_bar") is True
                   and row.get("document_verified_status_dates") is True and row.get("target_date") == target}
        dispositions = {row["symbol"]:row for row in policies[1].get("exact_no_current_bar_dispositions", []) if row.get("target_date") == target}
        for code in extra_no_bar:
            eligible = snapshot.get("original_quarantine_eligible", {}).get(code, {})
            disposition = dispositions.get(code, {})
            if (code[:6] not in symbols or eligible.get("reason_code") != "EXPECTED_NO_CURRENT_BAR"
                    or eligible.get("source_sha256_after") != disposition.get("expected_native_sha256")
                    or disposition.get("evidence") != plan["seven_status_policy"]["source_facts"]):
                raise QfqGateError("SAME_ASOF_D10_UNPROVEN_ADDITIONAL_NO_BAR:" + code)
            _source(dict(path=eligible["path"], sha256=eligible["source_sha256_after"]), owner="D10 additional no-bar dependency")
    elif extra_no_bar:
        raise QfqGateError("SAME_ASOF_REPAIR_OUTSIDE_EXACT44:" + repr(sorted(extra_no_bar)))
    return dict(schema="qfq_same_asof_source_repair_v1", codes=changed, reused_codes=sorted(reused),
                removed_codes=sorted(removed), derived_no_bar_changes=sorted(extra_no_bar) if target == 20261110 else [], binding_ref=ref, baseline_generation=receipt["generation_id"],
                baseline_roles=value["baseline_roles"], baseline_snapshot=value["baseline_snapshot"],
                factor_equivalence=value["factor_equivalence"], computation_kernel_sha256=computation_kernel_sha(core))


def _same_asof_arrow_unchanged(before, after) -> bool:
    """Exact zero-copy proof, including valid NaNs and null-buffer layout."""
    if before.type != after.type or len(before) != len(after) or before.num_chunks != after.num_chunks:
        return False
    for left, right in zip(before.chunks, after.chunks):
        if len(left) != len(right) or left.offset != right.offset or left.null_count != right.null_count:
            return False
        for a, b in zip(left.buffers(), right.buffers()):
            if (a is None) != (b is None) or a is not None and (a.address != b.address or a.size != b.size):
                return False
    return True


def _retained_turnover_context(table: pa.Table, turnover, schema: pa.Schema) -> tuple[pa.Table, dict]:
    """Retain every price array; original helper only fills missing target context."""
    import pyarrow.compute as pc
    context = {"turnover_rate_pct", "float_share_10k"} | TURNOVER_CONTEXT_FIELDS
    price = {name: table[name] for name in table.column_names if name not in context}
    for name in context:
        if name not in table.column_names:
            table = table.append_column(schema.field(name), pa.nulls(len(table), type=schema.field(name).type))
    mask = pc.and_(pc.equal(pc.cast(table["trade_date"], pa.int32()), turnover.target),
                   pa.array([bool(CODE.fullmatch(str(c))) for c in table["ts_code"].to_pylist()]))
    current = table.filter(mask).select(["ts_code", "trade_date"] + sorted(context)).to_pandas()
    old_rates = table["turnover_rate_pct"]
    existing = pc.fill_null(pc.is_finite(old_rates), False)
    missing_before = int(pd.to_numeric(current.turnover_rate_pct, errors="coerce").isna().sum())
    if len(current):
        for code, positions in current.groupby("ts_code", sort=False).indices.items():
            block = turnover.apply_target(str(code), current.iloc[positions].copy())
            for name in context:
                current.loc[current.index[positions], name] = block[name].to_numpy()
        for name in context:
            replacement = pa.array(current[name], type=table.schema.field(name).type, from_pandas=True)
            if isinstance(replacement, pa.ChunkedArray):
                replacement = replacement.combine_chunks()
            values = pc.replace_with_mask(table[name].combine_chunks(), mask.combine_chunks(), replacement)
            table = table.set_column(table.schema.get_field_index(name), table.schema.field(name), values)
    if not table["turnover_rate_pct"].filter(existing).equals(old_rates.filter(existing)):
        raise QfqGateError("SAME_ASOF_REPAIR_EXISTING_TURNOVER_CHANGED")
    if any(not _same_asof_arrow_unchanged(value, table[name]) for name, value in price.items()):
        raise QfqGateError("SAME_ASOF_REPAIR_RETAINED_PRICE_ARRAY_CHANGED")
    missing_after = int(pd.to_numeric(current.turnover_rate_pct, errors="coerce").isna().sum())
    return table, dict(target_rows=len(current), target_missing_before=missing_before,
                       target_filled=missing_before-missing_after, target_unknown=missing_after,
                       old_nonnull_preserved=int(pc.sum(existing).as_py() or 0), price_arrays_unchanged=True)


def run_daily_rebuild(*, driver_path: Path, formula_path: Path, tdx_root: Path, data_root: Path,
                      pointers: dict[str, Path], contract_csv: Path, return_root: Path,
                      target: int, publish: bool = False, workers: int | None = None, refresh_inputs: bool = False,
                      compute_backend: str | None = None,
                      checkpoint_resume: dict | None = None, history_extension: dict | None = None,
                      tail_delta: dict | None = None, archive_additions: dict | None = None,
                      retained_native_recovery: dict | None = None,
                      storage_layout: str = "arrow_blocks_v1") -> dict:
    """Called exclusively by the original Mac daily formula authority entry."""
    if tail_delta is not None and (history_extension is not None or refresh_inputs):
        raise QfqGateError("TAIL_DELTA_EXPLICIT_SNAPSHOT_ONLY_NO_GLOBAL_CHECKPOINT_REUSE")
    if tail_delta is not None and checkpoint_resume is not None and publish:
        raise QfqGateError("TAIL_CHECKPOINT_RECOVERY_ISOLATED_ONLY")
    if archive_additions is not None and any(x is not None for x in (tail_delta, history_extension, checkpoint_resume)):
        raise QfqGateError("ARCHIVE_ADDITION_MUTUALLY_EXCLUSIVE_MODE")
    if archive_additions is not None and refresh_inputs:
        raise QfqGateError("ARCHIVE_ADDITION_EXPLICIT_SNAPSHOT_ONLY")
    same_asof_ref = _same_asof_repair_reference(target)
    if storage_layout not in {"arrow_blocks_v1", "monolithic"}:
        raise QfqGateError("STORAGE_LAYOUT_UNKNOWN")
    logical_mode=(storage_layout=='arrow_blocks_v1' and all(x is None for x in (history_extension,tail_delta,archive_additions,same_asof_ref)))
    if not logical_mode:
        raise QfqGateError("PHYSICAL_PANEL_MATERIALIZATION_DISABLED")
    if retained_native_recovery is not None and (not refresh_inputs or checkpoint_resume is not None):
        raise QfqGateError("RETAINED_NATIVE_REQUIRES_ORDINARY_INPUT_REFRESH")
    requested_workers=workers
    resource_plan=None
    compute_backend=compute_backend or os.environ.get('V4_A_QFQ_COMPUTE_BACKEND','process' if logical_mode else 'thread')
    if compute_backend not in {'thread','process'}:raise QfqGateError('QFQ_COMPUTE_BACKEND_INVALID')
    if logical_mode and compute_backend=='process':
        from ops.research_panel_delta import observe_resources,resource_plan as plan_resources
        resource_plan=plan_resources(observe_resources(),requested_workers)
        if resource_plan['drained']:raise QfqGateError('DELTA_RESOURCE_RESERVE_REQUIRED')
        workers=resource_plan['workers']
    else:
        workers=workers or 2
        if not 1<=workers<=4:raise QfqGateError('LEGACY_THREAD_WORKER_LIMIT_MUST_BE_1_TO_4')
    if same_asof_ref is not None and any(x is not None for x in (history_extension, tail_delta, archive_additions)):
        raise QfqGateError("SAME_ASOF_REPAIR_MODE_CONFLICT")
    history = (history_extension_binding(history_extension, data_root=data_root, return_root=return_root,
                                        pointers=pointers, publish=publish) if history_extension is not None else None)
    with publication_lock(data_root):
        journal = data_root / "runtime/cache/data_layer_daily_formula_increment_update_v1/qfq_publication.json"
        if history is None:
            recover_pair(journal, pointers)
        snapshot_file = input_path(data_root)
        baseline_file = snapshot_file.with_name("qfq_expected_current.json")
        if publish and not baseline_file.is_file():
            raise QfqGateError(f"EXPECTED_OLD_CURRENT_BINDING_MISSING:{baseline_file}")
        frozen_baseline = json.loads(baseline_file.read_text()) if publish else baseline_binding(pointers)
        check_baseline(pointers, frozen_baseline)
        driver, _ = authorities(driver_path, formula_path)
        retained_history = selected_history_retention(accepted_history_retention(pointers), target=target) if history is None else None
        if retained_native_recovery is not None and retained_history is None:
            raise QfqGateError("RETAINED_NATIVE_HISTORY_CONTEXT_REQUIRED")
        delta_resume_control=None
        if checkpoint_resume is not None:
            from ops.research_panel_delta import fixed_delta_resume_input
            delta_resume_control=fixed_delta_resume_input(globals(),checkpoint_resume,target,snapshot_file)
        if refresh_inputs and delta_resume_control is None:
            required_start = required_a_history(pointers)
            from ops.research_panel_adjustment_inputs import prepare_snapshot
            from ops.research_panel_daily_source import build_cache_configuration
            research_config = (build_cache_configuration(data_root=data_root, tdx_root=tdx_root, target=target,
                codes=list(required_start)) if history is None else None)
            previous_snapshot = None
            if logical_mode and retained_history is not None:
                committed_contracts = [panel_contract(Path(p.read_text().strip())) for p in pointers.values()]
                committed = [contract["adjustment_snapshot"] for contract in committed_contracts]
                if not committed or any(ref != committed[0] for ref in committed):
                    raise QfqGateError("DAILY_NATIVE_PAIRED_BASELINE_SNAPSHOT_CONFLICT")
                previous_snapshot = committed[0]
                if retained_native_recovery is not None:
                    recovery = native_proof_json(retained_native_recovery)
                    generation = native_proof_json(recovery["previous_generation"])
                    if (recovery["previous_snapshot"] != previous_snapshot
                            or any(contract.get("generation_id") != generation["generation_id"] for contract in committed_contracts)):
                        raise QfqGateError("RETAINED_NATIVE_COMMITTED_GENERATION_CONFLICT")
            prepare_snapshot(tdx_root=tdx_root, data_root=data_root, target=target, driver=driver, required_start=required_start,
                             force_refresh=False, research_cache_config_ref=research_config,
                             history_extension=history, retained_history=retained_history,
                             previous_snapshot=previous_snapshot,
                             retained_native_recovery=retained_native_recovery,
                             **({"same_asof_metadata_ref": same_asof_ref} if same_asof_ref is not None and target != 20261110 else {}))
        snapshot = (delta_resume_control.pop('_validated_snapshot') if delta_resume_control is not None else load_snapshot(snapshot_file, target))
        if tail_delta is None and archive_additions is None and snapshot.get("history_retention_binding") != retained_history:
            raise QfqGateError("DAILY_HISTORY_SNAPSHOT_BINDING_CONFLICT")
        if archive_additions is None and snapshot.get("history_extension") != history_extension:
            raise QfqGateError("HISTORY_SNAPSHOT_RUNTIME_BINDING_CONFLICT")
        from ops.research_panel_turnover import load_daily
        from ops.research_qfq_dependency_identity import validate_turnover_before_load
        validate_turnover_before_load(__file__, tdx_root, target)
        turnover = load_daily(data_root, tdx_root, target)
        from ops.research_panel_turnover import POLICY as turnover_policy
        from ops.research_qfq_dependency_identity import observe_turnover
        observe_turnover(__file__, data_root, tdx_root, target, turnover, turnover_policy)
        identity = generation_identity(snapshot, driver_path, formula_path, contract_csv, input_root=snapshot_file.parent)
        identity["turnover_input_sha256"] = turnover.identity
        delta = tail_delta_binding(tail_delta, snapshot=snapshot, pointers=pointers, identity=identity,
                                   target=target, retained_history=retained_history)
        addition = archive_addition_binding(archive_additions, snapshot=snapshot, pointers=pointers, identity=identity,
                                           target=target, retained_history=retained_history)
        incremental = delta or addition
        # One fixed journal owned by the original entry covers crashes between
        # replacing the original two files, even after a new input revision.
        expected = {role: path.read_bytes() for role, path in pointers.items()}
        currents = {role: Path(value.decode("utf-8-sig").strip()) for role, value in expected.items()}
        contracts = {role: panel_contract(path) for role, path in currents.items()}
        if history is not None:
            for role, path in currents.items():
                actual = history_role_identity(path)
                if any(actual[k] != history["roles"][role][k] for k in ("key_sha256", "schema_sha256")):
                    raise QfqGateError(f"HISTORY_BASELINE_KEY_SCHEMA_DRIFT:{role}")
        inherited_quarantine = {}
        for contract in contracts.values():
            if contract.get("quarantine_manifest_path"):
                prior_receipt = json.loads(Path(contract["generation_manifest_path"]).read_text())
                ref = prior_receipt.get("quarantine_manifest")
                if not ref or ref["path"] != contract["quarantine_manifest_path"]:
                    raise QfqGateError("PRIOR_QUARANTINE_MANIFEST_BINDING_MISSING")
                _source(ref, owner="prior-generation quarantine")
                inherited_quarantine[ref["path"]] = ref
        generations = {item.get("generation_id") for item in contracts.values()}
        already_current = (len(generations) == 1 and None not in generations
                           and all(item.get("asof_date") == target and all(item.get(k) == v for k, v in identity.items()) for item in contracts.values()))
        baseline_hashes = {} if already_current else {role: sha(path) for role, path in currents.items()}
        recovered = (checkpoint_recovery(checkpoint_resume, snapshot, identity, baseline_hashes, data_root,
                                        tail_delta=delta) if same_asof_ref is None else {})
        run_id = next(iter(generations)) if already_current else canonical_sha(dict(target=target, baseline_panel_sha256=baseline_hashes, **identity))
        run_dir = return_root / ("qfq_" + run_id[:20])
        run_dir.mkdir(parents=True, exist_ok=True)
        retained_history_sidecars = {}
        if history is not None:
            for role, binding in history["roles"].items():
                retained_history_sidecars[role] = []
                for ref in binding["sidecars"]:
                    source = _source(ref, owner="history sidecar preservation")
                    destination = run_dir / "inherited_sidecars" / role / (ref["sha256"] + ".parquet")
                    if destination.exists():
                        if sha(destination) != ref["sha256"]:
                            raise QfqGateError("IMMUTABLE_HISTORY_SIDECAR_CONFLICT")
                    else:
                        # A same-generation legacy sidecar remains excluded;
                        # byte preservation never promotes unknown basis rows.
                        _write(destination, source.read_bytes())
                    retained_history_sidecars[role].append(dict(original=ref, retained=dict(path=str(destination), sha256=ref["sha256"]),
                        generation_id=history["baseline_generation_id"], excluded_from_accepted=True, byte_identical=True))
        immutable_snapshot = snapshot_file.parent / "adjustment_snapshots" / (sha(snapshot_file) + ".json")
        retained_snapshot = (immutable_snapshot if storage_layout == "arrow_blocks_v1" else run_dir / "adjustment_input_snapshot.json")
        if retained_snapshot.exists():
            if json.loads(retained_snapshot.read_text()) != snapshot:
                raise QfqGateError("IMMUTABLE_GENERATION_INPUT_SNAPSHOT_CONFLICT")
        else:
            _json(retained_snapshot, snapshot)
        refs = snapshot["source_files"] + [ref for item in snapshot["symbols"].values() for ref in item["raw_files"]]
        source_stats = []
        for ref in refs:
            stat = Path(ref["path"]).stat()
            source_stats.append(dict(path=ref["path"], size=stat.st_size, mtime_ns=stat.st_mtime_ns))
        readiness = dict(generation_id=run_id, source_stats=source_stats,
                         factor_cache_identity=factor_cache_identity(data_root, target, snapshot),
                         code_refs=[dict(path=str(p), sha256=sha(p)) for p in (driver_path, formula_path, contract_csv, Path(__file__).with_name("research_panel_logical.py"), Path(__file__).with_name("research_panel_delta.py"))],
                         turnover_watch=turnover_source_watch(data_root, tdx_root, target, turnover))
        if already_current:
            _json(snapshot_file.with_name("qfq_readiness.json"), readiness)
            return dict(status="READY", already_current=True, target_date=target, selector=str(currents["selector"]), backtest=str(currents["backtest"]),
                        selector_pointer_ready=True, backtest_pointer_ready=True, run_dir=str(run_dir),
                        authority=dict(final_status="PASS_QFQ_FULL_HISTORY_IDEMPOTENT", source_sha256=identity["input_sha256"], generation_id=run_id), **FLAGS)
        old_symbols = {role: _panel_symbols(path) for role, path in currents.items()}
        if delta and any(not set(delta["codes"]).issubset(values) for values in old_symbols.values()):
            raise QfqGateError("TAIL_DELTA_CANNOT_ADMIT_NONBASELINE_CODE")
        expected_codes = set().union(*old_symbols.values())
        # The A-share lane must never reprice a foreign market under its basis.
        foreign = {c for c in expected_codes if not CODE.fullmatch(c)}
        legacy_policy = legacy_preservation(snapshot.get("legacy_preservation_policy"))
        legacy_codes = set(snapshot.get("legacy_preservation_codes", [])) & expected_codes
        available = set(snapshot["symbols"])
        retained_history_codes = set(snapshot.get("retained_history_codes", [])) & expected_codes
        if delta and set(delta["codes"]) & (retained_history_codes | legacy_codes | set(snapshot.get("quarantine_symbols", {}))):
            raise QfqGateError("TAIL_DELTA_CHANGED_CODE_CANNOT_BE_EXCLUDED_OR_INACTIVE")
        quarantined = snapshot.get("quarantine_symbols", {})
        from ops.research_panel_adjustment_inputs import existing_day_files
        discovered = {code for code, _ in existing_day_files(tdx_root)}
        missing = sorted((expected_codes | discovered) - foreign - legacy_codes - available - set(quarantined) - retained_history_codes)
        if missing:
            raise QfqGateError(f"MARKETWIDE_ADJUSTMENT_COVERAGE_MISSING:{missing}")
        same_asof = (_same_asof_price_reuse(same_asof_ref, snapshot=snapshot, contracts=contracts,
            currents=currents, baseline_hashes=baseline_hashes, identity=identity, target=target,
            journal=journal, price_field_basis=field_basis_contract(driver)) if same_asof_ref is not None else None)
        if same_asof is not None and checkpoint_resume is not None:
            recovered = checkpoint_recovery(checkpoint_resume, snapshot, identity, baseline_hashes, data_root,
                                            same_asof=same_asof)
        incremental = incremental or same_asof
        meta = dict(schema="a_share_qfq_panel_v1", field_basis=field_basis_contract(driver),
                    checkpoint_recovery=(None if delta_resume_control is not None else checkpoint_resume),
                    delta_checkpoint_resume=(checkpoint_resume if delta_resume_control is not None else None),
                    turnover_input=dict(binding=turnover.binding, failure=turnover.failure, historical_PIT=False),
                    price_basis="MIXED_BY_MARKET" if foreign else "QFQ_ASOF",
                    volume_basis="MIXED_BY_MARKET" if foreign else "QFQ_EVENT_VOLUME", amount_basis="MIXED_BY_MARKET" if foreign else "RAW_TURNOVER",
                    market_basis={"A": dict(price_basis="QFQ_ASOF", volume_basis="QFQ_EVENT_VOLUME", amount_basis="RAW_TURNOVER", asof_date=target),
                                  **{market: dict(price_basis="UNKNOWN_NATIVE", volume_basis="UNKNOWN_NATIVE", amount_basis="UNKNOWN_NATIVE", asof_date=None,
                                                 retained_original_values=True)
                                     for market in sorted({c.rsplit(".", 1)[-1] for c in foreign})}},
                    legacy_preservation_policy=snapshot.get("legacy_preservation_policy"),
                    user_formula_contract=dict(version=USER_FORMULA_VERSION, source_sha256=USER_FORMULA_SHA,
                        signal_fields=list(USER_FORMULA_SIGNAL_FIELDS), numerical_convention="PINNED_ORIGINAL_FULL_PREFIX_ENGINE",
                        level1="B3 OR STRICT_ABOVE_ZERO_SECOND_GOLD", legacy_formula_version=LEGACY_FORMULA_VERSION,
                        legacy_primary="brick_buy2_attack OR B3 OR double_breakout",
                        display_today_rule="CURRBARSCOUNT=1 means target-date row; *_daily is prefix-local historical signal"),
                    schema_contract_version="QFQ_V2_DOUBLE_CORE_EVENT_VOLUME", asof_date=target, generation_id=run_id, snapshot_file_sha256=sha(snapshot_file),
                    baseline_panel_sha256=baseline_hashes,
                    generation_manifest_path=str(run_dir / "candidate_receipt.json"), price_provider="MIXED_TDX_A_AND_RETAINED_ORIGINAL" if foreign else "TDX_DAY",
                    adjustment_snapshot=dict(path=str(retained_snapshot), sha256=sha(retained_snapshot)),
                    adjustment_provider_contract="FUTU_GET_REHAB_WITH_EXPLICIT_TDX_UNSUPPORTED_CONVENTION",
                    quarantine_manifest_path=str(run_dir / "quarantine_manifest.json"),
                    convention=snapshot["convention"], revision=snapshot["revision"], pit_certified=False, **identity, **FLAGS)
        retention_binding = ({key: history[key] for key in ("source_config", "source_policy", "archive_refs", "accepted_evidence")}
                             if history is not None else snapshot["history_retention_binding"] if incremental else retained_history)
        if retention_binding is not None:
            meta.update(history_retention_binding=retention_binding,
                retained_history_codes=sorted(retained_history_codes),
                retained_history_asof={code: next(iter(contracts.values())).get("retained_history_asof", {}).get(
                    code, next(iter(contracts.values())).get("asof_date")) for code in retained_history_codes},
                history_retention_semantics="ACCEPTED_INACTIVE_HISTORY_RETAINS_ORIGINAL_BASIS_ASOF; ACTIVE_TARGET_MEMBERSHIP_SEPARATE")
        if history is not None:
            meta.update(history_extension=history_extension, maximum_claim="DIRECTION_ONLY",
                historical_PIT=False, inherited_history_sidecars=retained_history_sidecars,
                history_source_policy=history["source_policy"], history_source_config=history["source_config"],
                nullable_context_reason="NO_AUTHENTICATED_HISTORICAL_CONTEXT; BARS_OBSERVED_NOT_LISTING_AGE")
        if same_asof:
            if checkpoint_resume is not None:
                original_recovery = json.loads(_source(checkpoint_resume, owner="accepted same-asof pure checkpoint recovery").read_text())
                meta["same_asof_checkpoint_recovery"] = dict(binding_ref=checkpoint_resume,
                    source_identity=original_recovery["source_identity"], source_run=original_recovery["source_run"],
                    recovered_codes=sorted(recovered), recovered_count=len(recovered),
                    original_rebuild_count=len(set(same_asof["codes"]) - set(recovered)),
                    semantics="OLD_COMPUTATION_IDENTITY_RETAINED; NEW_PUBLICATION_IDENTITY_SEPARATE")
            meta.update(same_asof_source_repair=same_asof,
                same_asof_semantics="UNCHANGED_PRICE_FORMULA_ARROW_COPY; ORIGINAL_MISSING_TARGET_TURNOVER_ONLY",
                historical_PIT=False)
        if delta:
            meta.update(tail_delta=tail_delta, maximum_claim="DIRECTION_ONLY", historical_PIT=False,
                        tail_delta_semantics="CHANGED_FULL_PREFIX_ONLY_UNCHANGED_ARROW_ROWS_EXACT",
                        tail_delta_baseline_generation=delta["baseline_generation_id"])
        if addition:
            meta.update(archive_additions=archive_additions, maximum_claim="DIRECTION_ONLY", historical_PIT=False,
                        archive_addition_semantics="NEW_BOUND_ARCHIVE_HISTORY_ONLY_UNCHANGED_ARROW_ROWS_EXACT",
                        archive_addition_baseline_generation=addition["baseline_generation_id"])
        candidates = {
            "selector": data_root / "selector_ready_panels/data_layer_daily_formula_increment_update_v1" / f"selector_ready_current_to_{target}_qfq_{run_id[:16]}" / f"selector_ready_current_to_{target}.parquet",
            "backtest": data_root / "backtest_panels/data_layer_daily_formula_increment_update_v1" / f"tdx_backtest_base_panel_5y_v3_current_to_{target}_qfq_{run_id[:16]}" / "panel" / f"tdx_backtest_base_panel_5y_v3_current_to_{target}.parquet",
        }
        double_core = {"open", "high", "low", "close", "vol", "volume", "pre_close", "pct_chg", "BBI", "bbi", "BBI0", "zge_white_line", "white_line", "zge_yellow_line", "yellow_line", "ma60", "MA60", "ma_close_60", "J", "kdj_j", "zge_j"}
        schemas = {}
        for role, path in currents.items():
            old_schema = pq.ParquetFile(path).schema_arrow
            schemas[role] = pa.schema([pa.field(f.name, pa.float64(), nullable=f.nullable, metadata=f.metadata) if f.name in double_core else f for f in old_schema], metadata=old_schema.metadata)
            additions = [("turnover_rate_pct", pa.float64()), ("float_share_10k", pa.float64()),
                         ("turnover_rate_status", pa.string()), ("turnover_rate_volume_source", pa.string()),
                         ("turnover_rate_denominator_10k", pa.float64())]
            schemas[role] = pa.schema(list(schemas[role]) + [pa.field(name, typ, nullable=True)
                for name, typ in additions if name not in schemas[role].names], metadata=old_schema.metadata)
        # History activation adds explicit user labels. Later daily runs inherit
        # these fields from the accepted schema and recompute them from prefix.
        if history is not None:
            schemas = {role: user_formula_schema(schema) for role, schema in schemas.items()}
        from ops.research_panel_logical import is_logical
        def original_start(path):
            if not is_logical(path): return driver.scan_trade_date_min_max(path)[0]
            return min(int(value) for batch in pq.ParquetFile(path).iter_batches(columns=['trade_date'])
                       for value in batch.column(0).to_pylist())
        role_start = {r: original_start(p) for r,p in currents.items()}
        if storage_layout == "arrow_blocks_v1" and not any(x is not None for x in (history_extension, tail_delta, archive_additions, same_asof_ref)):
            from ops.research_panel_delta import run_delta
            return run_delta(globals(), locals())
        if storage_layout not in {"arrow_blocks_v1", "monolithic"}:
            raise QfqGateError("STORAGE_LAYOUT_UNKNOWN")
        parts_root = run_dir / "symbol_checkpoints"
        parts_root.mkdir(exist_ok=True)
        _json(run_dir / "stage_status.json", dict(status="RUNNING", stage="FULL_HISTORY_QFQ_REBUILD", **meta))
        # Submit only one small batch at a time: memory is bounded by workers x
        # one stock history and two output tables, not the full market frame.
        def one(code: str):
            return _symbol_checkpoint(code, snapshot["symbols"][code], target, identity, parts_root, recovered, driver)
        codes = sorted(incremental["codes"] if incremental else available)
        unchanged_codes = ((expected_codes & available) - set(codes) - foreign - legacy_codes
                                  - set(quarantined) - retained_history_codes) if incremental else set()
        quarantine_reasons = dict(quarantined)
        quarantine_reasons.update({c: dict(reason=legacy_policy["reason"], legacy_non_target=True,
                                          policy=snapshot["legacy_preservation_policy"])
                                   for c in legacy_codes})
        eligible = snapshot.get("original_quarantine_eligible", {})
        def compute_or_quarantine(code):
            try:
                return one(code)
            except QfqGateError as exc:
                if incremental or code not in eligible:
                    raise
                quarantine_reasons[code] = dict(reason=str(exc), original_status=eligible[code])
                return code, None
        checkpoint_files = {}
        try:
            if compute_backend == "process":
                multiprocessing.set_executable(sys.executable)
                pool = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                    initializer=_initialize_symbol_process, initargs=(str(driver_path), str(formula_path)))
            else:
                pool = ThreadPoolExecutor(max_workers=workers)
            with pool as executor:
                for offset in range(0, len(codes), workers):
                    batch = codes[offset:offset + workers]
                    if compute_backend == "process":
                        futures = [executor.submit(_symbol_process_task,
                            (c, snapshot["symbols"][c], target, identity, str(parts_root),
                             {c: recovered[c]} if c in recovered else {})) for c in batch]
                    else:
                        futures = [executor.submit(compute_or_quarantine, c) for c in batch]
                    for future in futures:
                        result = future.result()
                        if compute_backend == "process":
                            code, checkpoint, error = result
                            if error is not None:
                                if incremental or code not in eligible:
                                    raise QfqGateError(error)
                                quarantine_reasons[code] = dict(reason=error, original_status=eligible[code])
                        else:
                            code, checkpoint = result
                        if checkpoint is not None:
                            checkpoint_files[code] = Path(checkpoint)
                    _json(run_dir / "progress.json", dict(completed=min(offset + workers, len(codes)), total=len(codes),
                          generation_id=run_id, compute_backend=compute_backend, workers=workers))
            # Check all old key sets before either role is written. A key absent
            # from raw is a concrete source gap, not permission to drop a row.
            old_spools = {role: spool_current(path, run_dir / ("current_" + role + "_buckets"), baseline_hashes[role])
                          for role, path in currents.items()}
            for role, buckets in old_spools.items():
                for bucket_source in buckets.values():
                    frame = bucket_source.read(columns=["ts_code", "trade_date"]).to_pandas()
                    for code, old_keys in frame.groupby("ts_code"):
                        if code in legacy_codes:
                            approved_role = legacy_policy["roles"][role]
                            actual_dates = sorted(pd.to_numeric(old_keys.trade_date).astype(int).tolist())
                            approved = approved_role["keys"].get(code, {})
                            if (approved_role["original_sha256"] != baseline_hashes[role]
                                    or approved.get("date_sha256") != canonical_sha(actual_dates)
                                    or approved.get("rows") != len(actual_dates)):
                                raise QfqGateError(f"LEGACY_PRESERVATION_KEYS_OR_BASELINE_CHANGED:{role}:{code}")
                        if code in quarantine_reasons or code in foreign or code in retained_history_codes or code in unchanged_codes:
                            continue
                        rebuilt_keys = pq.read_table(checkpoint_files[code], columns=["trade_date"]).column(0).to_pylist()
                        missing_keys = sorted(set(pd.to_numeric(old_keys.trade_date).astype(int)) - set(rebuilt_keys))
                        if missing_keys:
                            if incremental or code not in eligible:
                                raise QfqGateError(f"RAW_HISTORY_KEYS_MISSING:{role}:{code}:{missing_keys[:10]}")
                            quarantine_reasons[code] = dict(reason="RAW_HISTORY_KEYS_MISSING", role=role,
                                missing_dates=missing_keys, original_status=eligible[code])
            codes = [code for code in codes if code not in quarantine_reasons]
            quarantine_artifacts, role_counts, delta_prefix_changes = {}, {}, {}
            for role, candidate in candidates.items():
                old_buckets = old_spools[role]
                candidate.parent.mkdir(parents=True, exist_ok=True)
                schema = schemas[role].with_metadata({**(schemas[role].metadata or {}), META_KEY: json.dumps(meta).encode()})
                temporary = candidate.with_suffix(".pending")
                latest = 0
                rows_written = 0
                latest_codes, old_latest_codes = set(), set()
                quarantine_path = run_dir / "quarantine" / (role + ".parquet")
                quarantine_path.parent.mkdir(parents=True, exist_ok=True)
                legacy_schema = pq.ParquetFile(currents[role]).schema_arrow
                quarantine_schema = legacy_schema.with_metadata({b"quarantine_contract": json.dumps(dict(
                    generation_id=run_id, legacy_basis_unknown=True, excluded_from_accepted=True,
                    original_path=str(currents[role]), original_sha256=baseline_hashes[role])).encode()})
                quarantined_rows = 0
                old_rows, replaced_old_rows, retained_non_a_rows, retained_a_history_rows = 0, 0, 0, 0
                retained_by_market = {}
                unchanged_active_rows = 0
                unchanged_inactive_rows = 0
                retained_turnover_counts = dict(target_rows=0, target_missing_before=0, target_filled=0,
                    target_unknown=0, old_nonnull_preserved=0)
                delta_prefix_changes[role] = []
                with pq.ParquetWriter(temporary, schema, compression="zstd") as writer, pq.ParquetWriter(quarantine_path, quarantine_schema, compression="zstd") as quarantine_writer:
                    for bucket in range(32):
                        old_table = old_buckets[bucket].read() if bucket in old_buckets else None
                        old_frame = old_table.to_pandas() if old_table is not None else pd.DataFrame()
                        old_groups = old_frame.groupby("ts_code", sort=False).indices if not old_frame.empty else {}
                        if not old_frame.empty:
                            old_rows += len(old_frame)
                            old_latest_codes.update(old_frame.loc[pd.to_numeric(old_frame.trade_date).eq(target)
                                & old_frame.ts_code.map(lambda c: bool(CODE.fullmatch(c))), "ts_code"].astype(str))
                            # Arrow copies preserve null/NaN and the original values.
                            # Double promotion is lossless for retained float32 values.
                            old_codes = old_table["ts_code"].to_pylist()
                            excluded = old_table.filter(pa.array([c in quarantine_reasons for c in old_codes]))
                            if len(excluded):
                                quarantine_writer.write_table(excluded.replace_schema_metadata(quarantine_schema.metadata))
                                quarantined_rows += len(excluded)
                            retained = old_table.filter(pa.array([c in foreign or c in retained_history_codes or c in unchanged_codes for c in old_codes]))
                            if len(retained):
                                for field in schema:
                                    if field.name not in retained.schema.names and field.name in set(USER_FORMULA_SIGNAL_FIELDS) | TURNOVER_CONTEXT_FIELDS | {"turnover_rate_pct", "float_share_10k"}:
                                        retained = retained.append_column(field, pa.nulls(len(retained), type=field.type))
                                if incremental and not retained.schema.equals(schema, check_metadata=False):
                                    raise QfqGateError("TAIL_DELTA_UNCHANGED_SCHEMA_CHANGED:" + role)
                                if same_asof:
                                    retained, context_counts = _retained_turnover_context(retained, turnover, schema)
                                    for name in retained_turnover_counts:
                                        retained_turnover_counts[name] += context_counts[name]
                                writer.write_table(retained.replace_schema_metadata(schema.metadata) if incremental else retained.cast(schema))
                                retained_non_a_rows += sum(c in foreign for c in retained["ts_code"].to_pylist())
                                retained_a_history_rows += sum(c in retained_history_codes for c in retained["ts_code"].to_pylist())
                                unchanged_target_here = set(old_frame.loc[pd.to_numeric(old_frame.trade_date).eq(target), "ts_code"]) & unchanged_codes
                                unchanged_active_rows += sum(c in unchanged_target_here for c in retained["ts_code"].to_pylist())
                                unchanged_inactive_rows += sum(c in unchanged_codes - unchanged_target_here for c in retained["ts_code"].to_pylist())
                                if incremental:
                                    for c, d in zip(retained["ts_code"].to_pylist(), retained["trade_date"].to_pylist()):
                                        if CODE.fullmatch(c) and int(d) == target:
                                            latest_codes.add(c)
                                            latest = target
                                for c in retained["ts_code"].to_pylist():
                                    if c not in foreign:
                                        continue
                                    market = c.rsplit(".", 1)[-1]
                                    retained_by_market[market] = retained_by_market.get(market, 0) + 1
                                rows_written += len(retained)
                        for code in (code for code in codes if _bucket(code) == bucket):
                            if code not in old_symbols[role] and role not in snapshot["symbols"][code]["publish_roles"]:
                                continue
                            if code in recovered and recovered[code].get("read_only_original") is True:
                                _partial_checkpoint_file(recovered[code])
                            rebuilt = pq.read_table(checkpoint_files[code]).to_pandas()
                            old = old_frame.iloc[old_groups[code]].copy() if code in old_groups else pd.DataFrame()
                            replaced_old_rows += len(old)
                            if old.empty and history is None and addition is None:
                                rebuilt = rebuilt.loc[rebuilt.trade_date.ge(role_start[role])].copy()
                            if rebuilt.empty:
                                continue
                            frame = merge_rebuilt(old, rebuilt, role=role, driver=driver, history_extension=history is not None or retained_history is not None)
                            frame = turnover.apply_target(code, frame)
                            if role == "selector" and frame.trade_date.eq(target).any():
                                # Same original gate; validation sees generated fields
                                # before output-schema pruning.
                                gate = driver.validate_new_selector_rows(frame.loc[frame.trade_date.eq(target)], schemas[role], target)
                                if gate["status"] != "PASS":
                                    raise QfqGateError(f"ORIGINAL_SELECTOR_FORMULA_GATE_FAILED:{code}:{gate}")
                            table = _table(frame, schema, driver, role, history_extension=history is not None or retained_history is not None)
                            if delta:
                                original = old_table.take(pa.array(old_groups[code]))
                                delta_prefix_changes[role].extend(tail_delta_prefix(original, table, delta["codes"][code]["added_dates"], code))
                            writer.write_table(table)
                            latest = max(latest, int(frame.trade_date.max()))
                            rows_written += len(frame)
                            if frame.trade_date.eq(target).any():
                                latest_codes.add(code)
                if old_rows != replaced_old_rows + quarantined_rows + retained_non_a_rows + retained_a_history_rows + unchanged_active_rows + unchanged_inactive_rows:
                    raise QfqGateError(f"OLD_KEYS_PRESERVATION_COUNT_FAILED:{role}")
                if not old_latest_codes.issubset(latest_codes):
                    raise QfqGateError(f"ORIGINAL_TARGET_ACCEPTED_KEYS_LOST:{role}:{sorted(old_latest_codes-latest_codes)}")
                floor = int(snapshot.get("accepted_target_date_floor", 1))
                if len(latest_codes) < floor:
                    raise QfqGateError(f"ORIGINAL_ACCEPTED_FLOOR_FAILED:{role}:{len(latest_codes)}<{floor}")
                quarantine_artifacts[role] = dict(path=str(quarantine_path), sha256=sha(quarantine_path), rows=quarantined_rows,
                    original_path=str(currents[role]), original_sha256=baseline_hashes[role],
                    old_keys_preservation="REBUILT_A_OR_RETAINED_NON_A_OR_EXACT_LEGACY_QUARANTINE_DISJOINT")
                role_counts[role] = dict(accepted_rows=rows_written - retained_non_a_rows, panel_rows=rows_written, retained_non_a_old_rows=retained_non_a_rows, target_date_symbols=len(latest_codes), quarantined_old_rows=quarantined_rows,
                    original_old_rows=old_rows, replaced_old_rows=replaced_old_rows, retained_a_history_rows=retained_a_history_rows, unchanged_active_rows=unchanged_active_rows, unchanged_inactive_rows=unchanged_inactive_rows, retained_non_a_by_market=retained_by_market, old_key_conservation=True)
                if same_asof:
                    role_counts[role].update(price_reused_symbols=len(unchanged_codes & old_symbols[role]),
                        price_rebuilt_symbols=len(codes), original_rebuild_submitted=len(codes),
                        retained_target_turnover=retained_turnover_counts)
                if history is not None:
                    role_counts[role].update(added_accepted_history_rows=rows_written - retained_non_a_rows - replaced_old_rows,
                        inherited_sidecar_files=len(retained_history_sidecars[role]),
                        inherited_sidecar_preservation="BYTE_IDENTICAL_SEPARATE_EXCLUDED_ARTIFACTS")
                if addition:
                    role_counts[role].update(archive_added_codes=sorted(addition["codes"]),
                                            archive_added_rows=rows_written - old_rows)
                if latest != target:
                    raise QfqGateError(f"PANEL_TARGET_DATE_MISSING:{role}:{latest}")
                if candidate.exists():
                    # Immutable generations: do not replace an existing file.
                    if sha(candidate) != sha(temporary):
                        raise QfqGateError(f"IMMUTABLE_GENERATION_CONFLICT:{candidate}")
                    temporary.unlink()
                else:
                    os.replace(temporary, candidate)
            if delta:
                _json(run_dir / "tail_delta_changes.json", dict(generation_id=run_id, codes=sorted(delta["codes"]),
                    expected_new_keys=sum(len(x["added_dates"]) for x in delta["codes"].values()),
                    prefix_display_or_lineage_changes=delta_prefix_changes,
                    unchanged_active_rows={role: counts["unchanged_active_rows"] for role, counts in role_counts.items()},
                    unchanged_inactive_rows={role: counts["unchanged_inactive_rows"] for role, counts in role_counts.items()},
                    unchanged_row_method="ORIGINAL_ARROW_FILTER_REPLACE_FOOTER_ONLY"))
            # Revalidate source bytes before CURRENT can change.
            partial = [item for item in recovered.values() if item.get("read_only_original") is True]
            if partial:
                recovery_control = json.loads(_source(checkpoint_resume, owner="D11 partial recovery before publication").read_text())
                for key in ("source_core", "original_snapshot"):
                    _source(recovery_control[key], owner="D11 partial original source before publication")
                for item in partial:
                    _partial_checkpoint_file(item)
            if generation_identity(load_snapshot(snapshot_file, target), driver_path, formula_path, contract_csv, input_root=snapshot_file.parent) != {k: v for k, v in identity.items() if k != "turnover_input_sha256"}:
                raise QfqGateError("INPUT_CHANGED_DURING_BUILD")
            turnover.verify_binding()
            if not turnover_watch_unchanged(readiness["turnover_watch"]):
                raise QfqGateError("TURNOVER_INPUT_STATUS_CHANGED_DURING_BUILD")
            if factor_cache_identity(data_root, target, snapshot) != readiness["factor_cache_identity"]:
                raise QfqGateError("FACTOR_CACHE_CHANGED_DURING_BUILD")
            check_baseline(pointers, frozen_baseline)
            if delta:
                _source(tail_delta, owner="tail delta contract before publication")
            if addition:
                _source(archive_additions, owner="archive addition contract before publication")
            if same_asof:
                _source(same_asof_ref, owner="same-asof repair before publication")
            for ref in inherited_quarantine.values():
                _source(ref, owner="prior-generation quarantine")
            _json(run_dir / "quarantine_manifest.json", dict(generation_id=run_id, reasons=quarantine_reasons,
                  artifacts=quarantine_artifacts, counts=role_counts, inherited_quarantine_manifests=list(inherited_quarantine.values()),
                  legacy_basis_unknown=True, excluded_from_accepted=True))
            receipt = dict(status="CANDIDATE_READY", target_date=target, run_dir=str(run_dir), candidates={r: str(p) for r, p in candidates.items()},
                           quarantine_manifest=dict(path=str(run_dir / "quarantine_manifest.json"), sha256=sha(run_dir / "quarantine_manifest.json")),
                           counts=role_counts, candidate_sha256={r: sha(p) for r, p in candidates.items()}, **meta)
            _json(run_dir / "candidate_receipt.json", receipt)
            if publish:
                verify_release_gate(snapshot_file.parent, candidates["selector"], identity, target, snapshot["convention"])
                publish_pair(pointers, candidates, expected, journal, expected_baseline=frozen_baseline)
                _json(baseline_file, baseline_binding(pointers))
                _json(snapshot_file.with_name("qfq_readiness.json"), readiness)
                receipt.update(status="READY", selector_pointer_ready=True, backtest_pointer_ready=True)
            final_status = "PASS_QFQ_FULL_HISTORY" if receipt["status"] == "READY" else "CANDIDATE_READY"
            receipt.update(selector=str(candidates["selector"]), backtest=str(candidates["backtest"]),
                           authority=dict(final_status=final_status, source_sha256=identity["input_sha256"], generation_id=run_id))
            # Preserve the original Mac authority's machine handoff names.
            compatibility = dict(final_status=final_status, run_dir=str(run_dir), latest_trade_date=target,
                                 selector_current_after=str(candidates["selector"]), backtest_current_after=str(candidates["backtest"]),
                                 canonical_rebuild_stage_status="FULL_HISTORY_ORIGINAL_CANONICAL_PURE_FUNCTION", qfq_contract=meta,
                                 formula_processing=dict(worker_context=dict(driver_path=str(driver_path), driver_sha256=sha(driver_path),
                                                                             canonical_formula_path=str(formula_path), canonical_formula_sha256=sha(formula_path))), **FLAGS)
            _json(run_dir / "meta.json", compatibility)
            _json(run_dir / "task_summary.json", compatibility)
            _json(run_dir / "stage_status.json", receipt)
            return receipt
        except BaseException as exc:
            _json(run_dir / "stage_status.json", dict(status="FAILED", error=str(exc), generation_id=run_id, **FLAGS))
            raise
