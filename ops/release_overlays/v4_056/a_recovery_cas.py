"""Explicit receipt admission for the existing research-panel scheduler CAS."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo


def publish(audit, *, date, source: Path, source_sha, root, producer_root, selector, backtest, supersedes):
    from ops.a_qfq_recovery import HEX, RECOVERY_ID, SAFE, _json, _read, _require
    from ops.a_qfq_recovery_publish import PREPARE_SCHEMA, RECEIPT_SCHEMA
    from ops.research_a_daily_physical import pair_reference
    from ops.research_storage_pair import settings
    from ops.research_panel_qfq import panel_contract, sha

    date = audit._date(date)
    producer_root = Path(producer_root)
    parent = producer_root / "qfq_recovery" / date
    _require(source.parent.parent == parent and source.name == "receipt.json"
             and RECOVERY_ID.fullmatch(source.parent.name) and HEX.fullmatch(source_sha or ""),
             "A_RECOVERY_CAS_RECEIPT_SCOPE_INVALID")
    receipt = _json(source, source_sha)
    _require(receipt.get("schema") == RECEIPT_SCHEMA and receipt.get("target_date") == date
             and receipt.get("recovery_id") == source.parent.name
             and receipt.get("status") == "PARTIAL_WITH_ROWS" and receipt.get("authority_status") == "REBUILD_REQUIRED"
             and all(receipt.get(key) == value and type(receipt.get(key)) is type(value) for key, value in SAFE.items())
             and receipt.get("natural_execution_verified") is False and receipt.get("provider_invoked") is False,
             "A_RECOVERY_CAS_RECEIPT_UNBOUND")
    _require(receipt["release_id"] == os.environ["V4_RELEASE_ID"]
             and receipt["release_manifest_sha256"] == os.environ["V4_RELEASE_MANIFEST_SHA256"],
             "A_RECOVERY_CAS_RELEASE_MISMATCH")
    manifest = _json(Path(os.environ["V4_RELEASE_MANIFEST_PATH"]), receipt["release_manifest_sha256"])
    _require(manifest["release_id"] == receipt["release_id"], "A_RECOVERY_CAS_RELEASE_MISMATCH")
    original = receipt["original_failed_receipt"]
    _require(Path(original["path"]) == producer_root / f"a-{date}.json"
             and _json(Path(original["path"]), original["sha256"])["status"] == "FAILED", "A_RECOVERY_CAS_FAILED_ORIGINAL_CHANGED")
    available = datetime.fromisoformat(receipt["available_at"])
    _require(available.utcoffset() is not None and available <= datetime.now(ZoneInfo("Asia/Shanghai"))
             and available.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d") == date,
             "A_RECOVERY_CAS_RECEIPT_TIME_INVALID")
    transaction = receipt["transaction"]
    prepared_path = source.parent / "prepared.json"
    _require(Path(transaction["path"]) == prepared_path, "A_RECOVERY_CAS_TRANSACTION_SCOPE")
    prepared = _json(prepared_path, transaction["sha256"])
    generation = receipt["generation_id"]
    _require(HEX.fullmatch(generation) and prepared.get("schema") == PREPARE_SCHEMA
             and prepared.get("generation_id") == generation
             and prepared.get("intent_sha256") == receipt["intent_sha256"]
             and prepared.get("artifacts") == receipt["artifacts"], "A_RECOVERY_CAS_TRANSACTION_UNBOUND")
    refs = receipt["artifacts"]
    run_path = Path(os.environ["V4_RESEARCH_PANEL_A_RETURN_ROOT"]) / ("qfq_" + generation[:20])
    for key, name in (("stage", "stage_status.json"), ("candidate", "candidate_receipt.json")):
        ref = refs[key]
        _require(Path(ref["path"]) == run_path / name, "A_RECOVERY_CAS_CANDIDATE_SCOPE_INVALID")
        item = _json(Path(ref["path"]), ref["sha256"])
        _require(item["generation_id"] == generation and item["status"] == "CANDIDATE_READY"
                 and item["target_date"] == int(date), "A_RECOVERY_CAS_CANDIDATE_UNBOUND")
    coverage = receipt["coverage"]
    census = item["daily_symbol_coverage"]
    rows, accepted, quarantine, excludes = (coverage[key] for key in
        ("dated_rows", "raw_accepted", "raw_quarantined", "factor_excluded"))
    _require(all(type(n) is int and n > 0 for n in (rows, accepted, quarantine, excludes))
             and accepted == rows + excludes and census["raw_accepted_count"] == accepted
             and len(census["raw_quarantined_target_codes"]) == quarantine
             and len(census["factor_excluded_target_codes"]) == excludes
             and len(census["accepted_target_codes"]) == rows, "A_RECOVERY_CAS_COVERAGE_UNBOUND")
    pair_root, pair_data = settings()
    pair = receipt["pair"]
    pair_path = pair_root / "generations" / (pair["id"] + ".json")
    _require(HEX.fullmatch(pair["id"]) and Path(pair["path"]) == pair_path
             and _json(pair_root / "current.json")["current"] == pair, "A_RECOVERY_CAS_MANAGED_PAIR_CHANGED")
    pair_body = _json(pair_path, pair["sha256"])
    _require(pair_body["identity"]["generation_id"] == generation
             and pair_body["identity"]["asof_date"] == int(date), "A_RECOVERY_CAS_MANAGED_PAIR_UNBOUND")
    authority = {"generation_id": generation, "source_sha256": item["input_sha256"]}
    bound_paths = {role: Path(item["candidates"][role]) for role in ("selector", "backtest")}
    _require(pair_reference(pair_data, int(date), authority, bound_paths, expected_id=pair["id"]) == pair,
             "A_RECOVERY_CAS_MANAGED_PAIR_VALIDATION_FAILED")
    result = audit._base("ashare_research_panel", date, source, source_sha, status="PARTIAL",
                         reason="A_OFFLINE_RECOVERY_REBUILD_REQUIRED")
    for role, pointer in (("selector", selector), ("backtest", backtest)):
        ref = receipt["pointers"][role]
        pointer = Path(pointer)
        _require(Path(ref["path"]) == pointer, "A_RECOVERY_CAS_POINTER_PATH_UNBOUND")
        _read(pointer, ref["sha256"])
        observed = audit._pointer_evidence(pointer, date, role)
        new_path = Path(observed["artifact_path"])
        expected = pair_body["roles"][role]
        _require(expected["path"] == str(new_path) == item["candidates"][role]
                 and expected["sha256"] == observed["artifact_sha256"] == sha(new_path)
                 and item["counts"][role]["target_date_symbols"] == rows
                 and panel_contract(new_path)["generation_id"] == generation, "A_RECOVERY_CAS_POINTER_UNBOUND")
        result.update({role + "_" + key: value for key, value in observed.items()})
    result.update(row_count=rows, coverage_rate=accepted / (accepted + quarantine),
                  row_count_source="A_RECOVERY_EXACT_ROLE_CENSUS", generation_id=generation,
                  origin="RECOVERY", production_switch="NO_GO", pit_certified=False,
                  natural_execution_verified=False)
    output = audit._allowed_data_root(root) / "runtime_graph" / "evidence" / "research_panel_status" / date
    committed = audit._commit_lane(output / "ashare_research_panel.json", result,
                                  supersedes_sha256=audit._supersedes_for_lane(supersedes, "A"))
    _require(committed["publication_status"] in {"PUBLISHED", "NOOP"}, "A_RECOVERY_CAS_NOT_COMMITTED")
    return {"schema_version": audit.SCHEMA, "business_date": date, "lanes": {"A": committed},
            "paths": {"A": str(output / "ashare_research_panel.json")}, **audit.SAFETY_FLAGS}
