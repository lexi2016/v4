"""Publish an offline A-share candidate and retain its exact recovery transaction."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo


ZONE = ZoneInfo("Asia/Shanghai")
BEFORE_ROLES = ("selector", "backtest", "contract", "journal", "baseline", "readiness", "managed")
PREPARE_SCHEMA = "v4.a_qfq_recovery_transaction.v1"
RECEIPT_SCHEMA = "v4.a_qfq_recovery_receipt.v1"


def _bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _ref(path, data):
    from ops.a_qfq_recovery import _digest

    return {"path": str(path), "sha256": _digest(data)}


def _optional(path):
    from ops.a_qfq_recovery import _read

    try:
        return _read(path)
    except FileNotFoundError:
        return None


def _encoded(data):
    return None if data is None else base64.b64encode(data).decode("ascii")


def _decoded(value):
    return None if value is None else base64.b64decode(value, validate=True)


def _append(path, value):
    from infrastructure.owned_io import SafeRoot

    raw = _bytes(value)
    SafeRoot(path.parent).write_bytes(path.name, raw, require_absent=True)
    return _ref(path, raw)


def _validate_candidate(owner, snapshot, identity):
    import pyarrow as pa

    from ops.a_qfq_recovery import _read, _require
    from ops.research_panel_logical import parquet

    qfq = owner.qfq
    candidate_file = owner.run_path / "candidate_receipt.json"
    stage_file = owner.run_path / "stage_status.json"
    candidate_bytes, stage_bytes = _read(candidate_file), _read(stage_file)
    candidate, stage = json.loads(candidate_bytes), json.loads(stage_bytes)
    paths = {role: Path(candidate["candidates"][role]) for role in ("selector", "backtest")}
    for raw in (candidate, stage):
        _require(raw.get("status") == "CANDIDATE_READY" and raw.get("target_date") == owner.target
                 and raw.get("run_dir") == str(owner.run_path)
                 and raw.get("generation_id") == owner.intent["generation_id"]
                 and raw.get("snapshot_file_sha256") == owner.intent["snapshot_sha256"]
                 and raw.get("daily_symbol_coverage") == snapshot["daily_symbol_coverage"]
                 and all(raw.get(key) == value for key, value in identity.items()),
                 "A_RECOVERY_CANDIDATE_IDENTITY_UNBOUND")
    pair = owner.pair.describe(paths)
    symbols = set(snapshot["daily_symbol_coverage"]["accepted_target_codes"])
    for role, path in paths.items():
        date_type = parquet.read_schema(path).field("trade_date").type
        _require(pa.types.is_string(date_type) or pa.types.is_integer(date_type),
                 "A_RECOVERY_CANDIDATE_TRADE_DATE_TYPE_UNSUPPORTED")
        value = str(owner.target) if pa.types.is_string(date_type) else owner.target
        date = pa.scalar(value, type=date_type)
        observed = parquet.read_table(path, columns=["ts_code"], filters=[("trade_date", "=", date)])
        codes = observed.column("ts_code").to_pylist()
        _require(qfq.sha(path) == candidate["candidate_sha256"][role] == pair["roles"][role]["sha256"]
                 and stage["candidate_sha256"][role] == candidate["candidate_sha256"][role]
                 and set(codes) == symbols and len(codes) == len(symbols)
                 and candidate["counts"][role]["target_date_symbols"] == len(symbols),
                 "A_RECOVERY_CANDIDATE_ARTIFACT_SCOPE_UNBOUND")
    qfq.verify_release_gate(owner.snapshot_path.parent, paths["selector"], identity, owner.target, snapshot["convention"])
    return paths, pair, {"candidate": _ref(candidate_file, candidate_bytes), "stage": _ref(stage_file, stage_bytes)}


def _readiness(owner, snapshot, turnover):
    qfq = owner.qfq
    refs = snapshot["source_files"] + [ref for row in snapshot["symbols"].values() for ref in row["raw_files"]]
    source_stats = []
    for ref in refs:
        stat = Path(ref["path"]).stat()
        source_stats.append({"path": ref["path"], "size": stat.st_size, "mtime_ns": stat.st_mtime_ns})
    modules = [*owner.formula_args.values(), Path(qfq.__file__).with_name("research_panel_logical.py"),
               Path(qfq.__file__).with_name("research_panel_delta.py")]
    return {"generation_id": owner.intent["generation_id"], "source_stats": source_stats,
            "factor_cache_identity": qfq.factor_cache_identity(owner.data_root, owner.target, snapshot),
            "code_refs": [{"path": str(p), "sha256": qfq.sha(p)} for p in modules],
            "turnover_watch": qfq.turnover_source_watch(owner.data_root, owner.tdx_root, owner.target, turnover)}


def _controls(owner):
    from ops.selector_pointer_contract import canonical_contract_path

    return {**owner.pointers, "contract": canonical_contract_path(owner.pointers["selector"]),
            "journal": owner.journal_path, "baseline": owner.snapshot_path.with_name("qfq_expected_current.json"),
            "readiness": owner.snapshot_path.with_name("qfq_readiness.json"), "managed": owner.current_path}


def _journal(before, paths, controls):
    return {"status": "PREPARED", "pointers": {r: str(controls[r]) for r in paths},
            "before_base64": {r: _encoded(before[r]) for r in paths},
            "after": {r: str(path) + "\n" for r, path in paths.items()}}


def _expected(owner, snapshot, turnover, paths, pair, refs, controls, before, prepared_at):
    from ops.a_qfq_recovery import _digest, _require
    from ops.selector_pointer_contract import build_selector_pointer_contract, next_trading_day

    original = json.loads(before["baseline"])
    previous = json.loads(before["managed"])
    now = datetime.fromisoformat(prepared_at)
    observed_hashes = {key: None if value is None else _digest(value) for key, value in before.items()}
    _require(observed_hashes == owner.intent["control_predecessor_sha256"]
             and observed_hashes["managed"] == owner.intent["managed_current_sha256"]
             and owner.qfq.canonical_sha(original) == owner.intent["baseline_sha256"],
             "A_RECOVERY_TRANSACTION_PREDECESSOR_SHA_MISMATCH")
    date = str(owner.target)
    _require(now.strftime("%Y%m%d") == date, "A_RECOVERY_SAME_SIGNAL_DATE_CUTOFF_ELAPSED")
    calendar = Path(os.environ.get("V4_REVIEW_CORE_CALENDAR_PATH") or
                    str(Path(owner.qfq.__file__).parents[1] / "contracts/market_calendar_2026.json"))
    contract = build_selector_pointer_contract(selector_path=paths["selector"], source_date=date,
        target_trade_date=next_trading_day(date, calendar), cutoff=now.isoformat(),
        generation=owner.intent["generation_id"], producer="ops.a_qfq_recovery_publish",
        source_manifest_path=Path(refs["candidate"]["path"]), source_manifest_sha256=refs["candidate"]["sha256"],
        expected_sha256=pair["roles"]["selector"]["sha256"], published_at=now.isoformat(),
        extra_metadata={"origin": "RECOVERY", "pit_certified": False, "natural_execution_verified": False})
    contract.update(signal="RECOVERY_RESEARCH_ONLY", pit_safe=False, temporal_cutoff_safe=False,
                    published_at=None, cutoff=None, cutoff_at=None, recovery_prepared_at=now.isoformat())
    journal = _journal(before, paths, controls)
    new_baseline = {"schema": original["schema"], "roles": {
        role: {"pointer_path": str(controls[role]), "pointer_sha256": _digest(journal["after"][role].encode()),
               "target_path": str(path), "target_sha256": pair["roles"][role]["sha256"]}
        for role, path in paths.items()}}
    pair_path = owner.pair_root / "generations" / (pair["id"] + ".json")
    next_managed = {"schema": owner.pair.SCHEMA, "current": _ref(pair_path, _bytes(pair)) | {"id": pair["id"]},
                    "rollback": previous["current"]}
    after = {role: journal["after"][role].encode() for role in paths}
    after.update(contract=_bytes(contract), journal=_bytes({**journal, "status": "COMMITTED"}),
                 baseline=_bytes(new_baseline), readiness=_bytes(_readiness(owner, snapshot, turnover)),
                 managed=_bytes(next_managed))
    prepared = {"schema": PREPARE_SCHEMA, "intent_sha256": os.environ["V4_A_QFQ_RECOVERY_INTENT_SHA256"],
                "prepared_at": now.isoformat(), "generation_id": owner.intent["generation_id"], "artifacts": refs,
                "controls": {key: str(path) for key, path in controls.items()},
                "before": {key: _encoded(raw) for key, raw in before.items()},
                "after": {key: _encoded(raw) for key, raw in after.items()}, "selector_contract": contract}
    return prepared


def _restore(owner, controls, observed, before):
    for key in BEFORE_ROLES[:-1]:
        if observed[key] == before[key]:
            continue
        if before[key] is None:
            controls[key].unlink()
            from ops.research_storage_retention import fsync_dir
            fsync_dir(controls[key].parent)
        else:
            owner.qfq._write(controls[key], before[key])


def _observed(controls, before, after, possible_journals):
    from ops.a_qfq_recovery import _require

    observed = {key: _optional(path) for key, path in controls.items()}
    for key in BEFORE_ROLES:
        acceptable = (possible_journals if key == "journal" else set()) | {before[key], after[key]}
        _require(observed[key] in acceptable, "A_RECOVERY_TRANSACTION_CONCURRENT_CHANGE:" + key)
    return observed


@contextmanager
def _recovery_sidecar(owner, controls, paths, contract):
    from ops.a_qfq_recovery import _require
    from ops import selector_pointer_contract as stock

    original = stock.write_selector_pointer_contract_atomic
    def write_recovery(pointer, path, binding):
        _require(pointer == controls["selector"] and path == paths["selector"] and binding == contract
                 and contract["signal"] == "RECOVERY_RESEARCH_ONLY" and contract["pit_safe"] is False
                 and contract["temporal_cutoff_safe"] is False
                 and all(not other.exists() and not other.is_symlink() for other in stock.forbidden_drift_sidecars(pointer)),
                 "A_RECOVERY_SELECTOR_SIDECAR_SCOPE_INVALID")
        # The stock publisher retains its expected-byte CAS and journal.
        # A dated research pointer is usable without issuing a PIT-safe slot.
        owner.qfq._write(controls["contract"], _bytes(contract))
        owner.qfq._write(pointer, (str(path) + "\n").encode())

    stock.write_selector_pointer_contract_atomic = write_recovery
    try:
        yield
    finally:
        stock.write_selector_pointer_contract_atomic = original


def _advance(owner, paths, controls, prepared):
    from ops.a_qfq_recovery import _require

    before = {key: _decoded(value) for key, value in prepared["before"].items()}
    after = {key: _decoded(value) for key, value in prepared["after"].items()}
    journal = _journal(before, paths, controls)
    possible_journals = {_bytes({**journal, "status": status}) for status in
                         ("PREPARED", "ROLLED_BACK", "ROLLED_BACK_AFTER_INTERRUPTION")}
    observed = _observed(controls, before, after, possible_journals)
    if observed["managed"] != after["managed"]:
        # Safe recovery of stock PREPARED includes its selector sidecar and any
        # compatibility metadata, not just the pointer text files.
        _restore(owner, controls, observed, before)
        try:
            with _recovery_sidecar(owner, controls, paths, prepared["selector_contract"]):
                owner.qfq.publish_pair(owner.pointers, paths, {r: before[r] for r in paths}, owner.journal_path,
                                       expected_baseline=json.loads(before["baseline"]),
                                       selector_contract=prepared["selector_contract"])
            owner.qfq._write(controls["baseline"], after["baseline"])
            owner.qfq._write(controls["readiness"], after["readiness"])
            _require(owner.qfq.pointer_ready(owner.pointers["selector"], owner.target, owner.snapshot_path),
                     "A_RECOVERY_STOCK_POINTER_NOT_READY")
            owner.pair.publish_configured(paths)
        except Exception:
            observed = _observed(controls, before, after, possible_journals)
            if observed["managed"] == before["managed"]:
                _restore(owner, controls, observed, before)
            raise
    _require(all(_optional(controls[key]) == after[key] for key in BEFORE_ROLES),
             "A_RECOVERY_COMMITTED_CONTROL_READBACK_MISMATCH")


def publish(owner):
    from ops.a_qfq_recovery import SAFE, _json, _read, _require

    snapshot, identity, proof, turnover = owner.source()
    out = owner.receipt_root / "qfq_recovery" / str(owner.target) / owner.intent["recovery_id"]
    transaction_path, receipt_path = out / "prepared.json", out / "receipt.json"
    controls = _controls(owner)
    with owner.qfq.publication_lock(owner.data_root):
        _require(owner.qfq.sha(owner.snapshot_path) == owner.intent["snapshot_sha256"],
                 "A_RECOVERY_FROZEN_SNAPSHOT_CHANGED")
        paths, pair, refs = _validate_candidate(owner, snapshot, identity)
        if _optional(transaction_path) is None:
            owner.baseline(snapshot.get("history_retention_binding"), identity)
            before = {key: _optional(path) for key, path in controls.items()}
            prepared = _expected(owner, snapshot, turnover, paths, pair, refs, controls, before,
                                 datetime.now(ZONE).isoformat())
            _append(transaction_path, prepared)
        else:
            prepared = _json(transaction_path)
            before = {key: _decoded(raw) for key, raw in prepared["before"].items()}
            expected = _expected(owner, snapshot, turnover, paths, pair, refs, controls, before, prepared["prepared_at"])
            _require(prepared == expected, "A_RECOVERY_TRANSACTION_IDENTITY_UNBOUND")
        receipt_exists = _optional(receipt_path)
        if receipt_exists is None:
            _advance(owner, paths, controls, prepared)
        else:
            _require(all(_optional(controls[key]) == _decoded(prepared["after"][key]) for key in BEFORE_ROLES),
                     "A_RECOVERY_PUBLISHED_CONTROL_CHANGED")
        _require(owner.qfq.pointer_ready(owner.pointers["selector"], owner.target, owner.snapshot_path),
                 "A_RECOVERY_STOCK_POINTER_NOT_READY")
        managed = _json(owner.current_path)["current"]
        _require(managed["id"] == pair["id"] and _json(Path(managed["path"]), managed["sha256"]) == pair,
                 "A_RECOVERY_MANAGED_PAIR_READBACK_FAILED")
        published_at = datetime.now(ZONE).isoformat()
        if receipt_exists is not None:
            published_at = json.loads(receipt_exists)["available_at"]
        _require(datetime.fromisoformat(prepared["prepared_at"]) <= datetime.fromisoformat(published_at) <= datetime.now(ZONE),
                 "A_RECOVERY_RECEIPT_TIME_UNBOUND")
        value = {"schema": RECEIPT_SCHEMA, "status": "PARTIAL_WITH_ROWS", "authority_status": "REBUILD_REQUIRED",
                 "target_date": str(owner.target), "generation_id": owner.intent["generation_id"],
                 "release_id": owner.intent["release_id"], "release_manifest_sha256": owner.intent["release_manifest_sha256"],
                 "recovery_id": owner.intent["recovery_id"], "intent_sha256": prepared["intent_sha256"],
                 "available_at": published_at, "artifacts": refs,
                 "pointers": {r: _ref(controls[r], _read(controls[r])) for r in paths},
                 "pair": managed, "transaction": _ref(transaction_path, _read(transaction_path)),
                 "natural_execution_verified": False, "provider_invoked": False, **proof, **SAFE}
        if receipt_exists is None:
            receipt_ref = _append(receipt_path, value)
        else:
            _require(json.loads(receipt_exists) == value, "A_RECOVERY_EXISTING_RECEIPT_CONFLICT")
            receipt_ref = _ref(receipt_path, receipt_exists)
        return {"status": "PUBLISHED" if receipt_exists is None else "ALREADY_PUBLISHED", "receipt": receipt_ref, **SAFE}


def main(argv=None):
    from ops.a_qfq_recovery import HEX, Recovery, SAFE, _json, _network_fenced, _read, _require, _validate_intent

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("publish",))
    parser.add_argument("--intent", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        expected = os.environ["V4_A_QFQ_RECOVERY_INTENT_SHA256"]
        entry_sha = os.environ["V4_A_QFQ_RECOVERY_ENTRY_SHA256"]
        entry = Path(__file__).absolute()
        _read(entry, entry_sha)
        intent = _validate_intent(_json(args.intent, expected))
        predecessors = intent["control_predecessor_sha256"]
        _require(HEX.fullmatch(expected) and HEX.fullmatch(entry_sha) and set(predecessors) == set(BEFORE_ROLES)
                 and all(value is None or HEX.fullmatch(value) for value in predecessors.values()),
                 "A_RECOVERY_PUBLISH_INTENT_UNBOUND")
        app = Path(os.environ["V4_APP_ROOT"])
        relative = "ops/a_qfq_recovery_publish.py"
        manifest = _json(Path(os.environ["V4_RELEASE_MANIFEST_PATH"]), intent["release_manifest_sha256"])
        member = [row for row in manifest["application_inventory"]["entries"] if row["path"] == relative]
        _require(entry == app / relative and len(member) == 1 and member[0]["sha256"] == entry_sha,
                 "A_RECOVERY_PUBLISH_ENTRY_NOT_SEALED")
        _network_fenced()
        result = publish(Recovery(intent, os.environ))
    except Exception as error:
        print(json.dumps({"status": "CANNOT_CONFIRM", **SAFE, "error": f"{type(error).__name__}:{error}"}), flush=True)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
