"""Explicit offline continuation of the sealed A-share logical-generation owner."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import sys


SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
        "orders_sent": False, "pit_certified": False, "origin": "RECOVERY", "fit_count": 0,
        "production_switch": "NO_GO", "NO_PARAMETER_TUNING": True, "futu_history_calls": 0}
TERMINAL = {"COMMITTED", "ROLLED_BACK", "ROLLED_BACK_AFTER_INTERRUPTION"}
ROLES = ("selector", "backtest")
HEX = re.compile(r"[0-9a-f]{64}")
RECOVERY_ID = re.compile(r"[0-9a-f]{32}")
_CANDIDATE = "CANDIDATE_READY"


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _read(path, expected=None, *, limit=160 * 1024**2):
    info = path.lstat()
    _require(path.is_absolute() and path.resolve() == path and path.is_file()
             and not path.is_symlink() and 0 < info.st_size <= limit, "A_RECOVERY_INPUT_FILE_INVALID")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    current = path.lstat()
    _require((current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size)
             == (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
             and len(data) == info.st_size, "A_RECOVERY_INPUT_CHANGED_DURING_READ")
    if expected is not None:
        _require(_digest(data) == expected, "A_RECOVERY_INPUT_SHA_MISMATCH")
    return data


def _json(path, expected=None):
    value = json.loads(_read(path, expected))
    _require(isinstance(value, dict), "A_RECOVERY_INPUT_SCHEMA_INVALID")
    return value


def _sealed_entry(intent_path, env):
    expected = env.get("V4_A_QFQ_RECOVERY_INTENT_SHA256", "")
    _require(HEX.fullmatch(expected), "A_RECOVERY_INTENT_NOT_SEALED")
    entry_sha = env.get("V4_A_QFQ_RECOVERY_ENTRY_SHA256", "")
    _require(HEX.fullmatch(entry_sha), "A_RECOVERY_ENTRY_NOT_SEALED")
    _read(Path(__file__).absolute(), entry_sha)
    return _validate_intent(_json(intent_path, expected))


def _validate_intent(intent):
    _require(intent.get("schema") == "v4.a_qfq_recovery_intent.v1"
             and RECOVERY_ID.fullmatch(str(intent.get("recovery_id", "")))
             and type(intent.get("target_date")) is int
             and type(intent.get("previous_date")) is int
             and intent["previous_date"] < intent["target_date"]
             and all(HEX.fullmatch(str(intent.get(key, ""))) for key in (
                 "generation_id", "computation_dependency_sha256", "baseline_sha256", "managed_current_sha256",
                 "snapshot_sha256", "failed_receipt_sha256", "sync_receipt_sha256", "release_manifest_sha256")),
             "A_RECOVERY_INTENT_SCHEMA_INVALID")
    return intent


def _network_fenced():
    _require(sys.platform == "darwin", "A_RECOVERY_NETWORK_FENCE_UNAVAILABLE")
    checker = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
    _require(all(checker(os.getpid(), op, 0) == 1 for op in
                 (b"network-outbound", b"network-inbound", b"network-bind")), "A_RECOVERY_NETWORK_FENCE_REQUIRED")


def _validate_release(env, intent, qfq, *, install_required):
    app = Path(env["V4_APP_ROOT"])
    manifest_path = Path(env["V4_RELEASE_MANIFEST_PATH"])
    _require(Path(qfq.__file__).resolve().parents[1] == app and app.resolve() == app
             and manifest_path == app.parent / "startup-manifest.json"
             and intent["release_manifest_sha256"] == env["V4_RELEASE_MANIFEST_SHA256"],
             "A_RECOVERY_RELEASE_PATH_UNBOUND")
    manifest = _json(manifest_path, intent["release_manifest_sha256"])
    _require(manifest.get("release_id") == env["V4_RELEASE_ID"] == intent["release_id"]
             and manifest.get("app_root") == str(app)
             and all(manifest.get(flag) is SAFE[flag] for flag in (
                 "RESEARCH_ONLY", "production_allowed", "buy_gate_updated", "orders_sent")),
             "A_RECOVERY_RELEASE_IDENTITY_UNBOUND")
    if install_required:
        relative = "ops/a_qfq_recovery.py"
        members = [row for row in manifest["application_inventory"]["entries"] if row["path"] == relative]
        _require(Path(__file__).absolute() == app / relative and len(members) == 1
                 and members[0]["sha256"] == env["V4_A_QFQ_RECOVERY_ENTRY_SHA256"],
                 "A_RECOVERY_INSTALLED_ENTRY_NOT_SEALED")
    return app


def _validate_source(intent, receipt_root, snapshot, qfq):
    from ops._a_share_daily_sync_parts.official_daily_package import OfficialDailyPackage

    target = intent["target_date"]
    failed_path = receipt_root / f"a-{target}.json"
    failed = _json(failed_path, intent["failed_receipt_sha256"])
    _require(failed.get("schema_version") == "v3.macos.research_panel_receipt.v1"
             and failed.get("lane") == "A" and failed.get("target_date") == str(target)
             and failed.get("status") == "FAILED", "A_RECOVERY_ORIGINAL_FAILURE_UNBOUND")
    sync_path = receipt_root / "a_sync_authority.json"
    sync = _json(sync_path, intent["sync_receipt_sha256"])
    coverage = snapshot["daily_symbol_coverage"]
    raw = coverage["original_sync"]
    # Frozen load_snapshot already checks the typed symbol reconciliation,
    # exact accepted/factor sets and ZERO provider calls. Repeat the closed raw
    # census through its existing reader and link the historical wrapper.
    original_sync, _, accepted = qfq.daily_sync_coverage(raw, target)
    official = original_sync["official_daily_source"]
    source_input = coverage["official_daily_input"]
    package = OfficialDailyPackage(source_input, target)
    counts = {"raw_accepted": len(accepted),
              "raw_quarantined": len(coverage["raw_quarantined_target_codes"]),
              "factor_excluded": len(coverage["factor_excluded_target_codes"]),
              "dated_rows": len(coverage["accepted_target_codes"])}
    _require(coverage.get("target_date") == target
             and official["input_ref"] == source_input
             and official["package"] == package.package_ref == coverage["official_daily_package"]
             and original_sync == sync["authority"]
             and original_sync.get("status") == "FAILED" and original_sync.get("exit_code") == 2
             and original_sync.get("authority_status") == "REBUILD_REQUIRED"
             and original_sync.get("pending_count") == 0
             and original_sync.get("timeout") is False and original_sync.get("interrupted") is False
             and sync.get("target_date") == target and sync.get("status") == "READY"
             and sync.get("formula_input_mode") == "ACCEPTED_ONLY"
             and sync.get("authority_status") == "REBUILD_REQUIRED"
             and sync.get("accepted_count") == sync.get("accepted_target_date_file_count") == counts["raw_accepted"]
             and counts == intent["coverage"]
             and coverage["raw_accepted_count"] == counts["raw_accepted"]
             and sync["quarantine_count"] == counts["raw_quarantined"]
             and counts["raw_accepted"] == counts["factor_excluded"] + counts["dated_rows"],
             "A_RECOVERY_OFFICIAL_SCOPE_UNBOUND")
    return {"original_failed_receipt": {"path": str(failed_path), "sha256": intent["failed_receipt_sha256"]},
            "accepted_only_sync": {"path": str(sync_path), "sha256": intent["sync_receipt_sha256"]},
            "raw_sync": raw, "official_input": source_input, "official_package": package.package_ref,
            "coverage": counts}


class Recovery:
    def __init__(self, intent, env, *, install_required=False):
        from ops import research_panel_qfq as qfq
        from ops import research_storage_pair as pair
        from ops.research_a_daily_physical import physical_mode, require_configured_space

        _require(physical_mode(), "A_RECOVERY_PHYSICAL_OWNER_REQUIRED")
        require_configured_space()
        self.intent, self.qfq, self.pair = intent, qfq, pair
        self.target = intent["target_date"]
        app = _validate_release(env, intent, qfq, install_required=install_required)
        self.receipt_root = Path(env["V4_RESEARCH_PANEL_RECEIPT_ROOT"])
        self.data_root = Path(env["V4_RESEARCH_PANEL_A_DATA_ROOT"])
        self.tdx_root = Path(env["V4_RESEARCH_PANEL_A_TDX_ROOT"])
        self.run_root = Path(env["V4_RESEARCH_PANEL_A_RETURN_ROOT"])
        self.pointers = {r: Path(env[f"V4_RESEARCH_PANEL_A_{r.upper()}_POINTER"]) for r in ROLES}
        self.formula_args = {
            "driver_path": app / "ops/vendor/data_layer_daily_formula_increment_update_v1.py",
            "formula_path": Path(env["V4_RESEARCH_PANEL_A_CANONICAL_FORMULA"]),
            "contract_csv": Path(env["V4_RESEARCH_PANEL_A_CONTRACT_CSV"]),
        }
        self.pair_root, _ = pair.settings(self.data_root)
        self.snapshot_path = qfq.input_path(self.data_root)
        self.journal_path = self.snapshot_path.with_name("qfq_publication.json")
        self.current_path = self.pair_root / "current.json"
        self.run_path = self.run_root / ("qfq_" + intent["generation_id"][:20])
        _require(self.pointers == pair.pointers(self.data_root), "A_RECOVERY_POINTER_SCOPE_UNBOUND")

    def source(self):
        from ops.research_panel_turnover import load_daily

        _require(self.qfq.sha(self.snapshot_path) == self.intent["snapshot_sha256"],
                 "A_RECOVERY_FROZEN_SNAPSHOT_CHANGED")
        snapshot = self.qfq.load_snapshot(self.snapshot_path, self.target)
        _require(self.qfq.sha(self.snapshot_path) == self.intent["snapshot_sha256"]
                 and self.qfq._same_asof_repair_reference(self.target) is None,
                 "A_RECOVERY_FROZEN_SNAPSHOT_CHANGED")
        proof = _validate_source(self.intent, self.receipt_root, snapshot, self.qfq)
        identity = self.qfq.generation_identity(snapshot, **self.formula_args, input_root=self.snapshot_path.parent)
        turnover = load_daily(self.data_root, self.tdx_root, self.target)
        turnover.verify_binding()
        _require(turnover.failure is None and turnover.binding["package"] == proof["official_package"],
                 "A_RECOVERY_TURNOVER_SOURCE_UNBOUND")
        identity["turnover_input_sha256"] = turnover.identity
        _require(identity["computation_dependency_sha256"] == self.intent["computation_dependency_sha256"],
                 "A_RECOVERY_COMPUTATION_CLOSURE_MISMATCH")
        return snapshot, identity, proof, turnover

    def baseline(self, history_binding, identity):
        qfq = self.qfq
        stock = _json(self.journal_path)
        _require(stock.get("status") in TERMINAL, "A_RECOVERY_STOCK_JOURNAL_NOT_TERMINAL")
        baseline = qfq.baseline_binding(self.pointers)
        _require(qfq.canonical_sha(baseline) == self.intent["baseline_sha256"], "A_RECOVERY_BASELINE_MISMATCH")
        qfq.check_baseline(self.pointers, _json(self.snapshot_path.with_name("qfq_expected_current.json")))
        current = _json(self.current_path, self.intent["managed_current_sha256"])
        paths = {r: Path(baseline["roles"][r]["target_path"]) for r in ROLES}
        previous = self.pair.describe(paths)
        _require(current["current"]["id"] == previous["id"]
                 and _json(Path(current["current"]["path"]), current["current"]["sha256"]) == previous
                 and previous["identity"]["asof_date"] == self.intent["previous_date"], "A_RECOVERY_MANAGED_CURRENT_UNBOUND")
        history = qfq.selected_history_retention(qfq.accepted_history_retention(self.pointers), target=self.target)
        _require(history_binding == history, "A_RECOVERY_HISTORY_INPUT_CHANGED")
        baseline_hashes = {r: baseline["roles"][r]["target_sha256"] for r in ROLES}
        generation = qfq.canonical_sha(dict(target=self.target, baseline_panel_sha256=baseline_hashes, **identity))
        _require(generation == self.intent["generation_id"], "A_RECOVERY_GENERATION_ID_MISMATCH")
        return baseline

    def assert_fresh(self):
        try:
            self.run_path.lstat()
        except FileNotFoundError:
            return
        raise ValueError("A_RECOVERY_GENERATION_ALREADY_EXISTS")

    def preflight(self):
        snapshot, identity, proof, _ = self.source()
        self.assert_fresh()
        self.baseline(snapshot.get("history_retention_binding"), identity)
        return {"status": "PREFLIGHT_PASS", **proof}

    def build(self):
        from types import SimpleNamespace
        from ops.research_qfq_dependency_identity import computation_scope

        qfq = self.qfq
        stock_lock, stock_identity = qfq.publication_lock, qfq.generation_identity
        snapshot, identity, proof, turnover = self.source()
        history_binding = snapshot.get("history_retention_binding")
        del snapshot
        calls = 0
        observation = SimpleNamespace(qfq_dependency_context={"kwargs": {"tdx_root": self.tdx_root}})

        @contextmanager
        def fresh_generation_lock(data_root):
            nonlocal calls
            _require(data_root == self.data_root and calls == 0, "A_RECOVERY_OWNER_LOCK_SCOPE_INVALID")
            calls += 1
            with stock_lock(data_root):
                self.assert_fresh()
                self.baseline(history_binding, identity)
                _require(qfq.sha(self.snapshot_path) == self.intent["snapshot_sha256"],
                         "A_RECOVERY_FROZEN_SNAPSHOT_CHANGED")
                yield

        def exact_generation_identity(*args, **kwargs):
            observed = stock_identity(*args, **kwargs)
            turnover.verify_binding()
            witness = getattr(observation, "qfq_turnover_evidence", {})
            _require(witness.get("state") == "BOUND" and witness.get("identity") == turnover.identity
                     and {**observed, "turnover_input_sha256": witness["identity"]} == identity,
                     "A_RECOVERY_BUILD_IDENTITY_CHANGED")
            return observed

        # The same one-shot owner now checks absence while holding its original
        # lock, before its ordinary mkdir(exist_ok=True) or recovery seam.
        qfq.publication_lock = fresh_generation_lock
        qfq.generation_identity = exact_generation_identity
        try:
            with computation_scope(observation):
                stock = qfq.run_daily_rebuild(
                    **self.formula_args, tdx_root=self.tdx_root, data_root=self.data_root,
                    pointers=self.pointers, return_root=self.run_root, target=self.target,
                    publish=False, refresh_inputs=False, storage_layout="arrow_blocks_v1",
                )
        finally:
            qfq.publication_lock, qfq.generation_identity = stock_lock, stock_identity
        _require(calls == 1 and stock.get("status") == _CANDIDATE and stock.get("run_dir") == str(self.run_path)
                 and stock.get("generation_id") == self.intent["generation_id"], "A_RECOVERY_BUILD_RESULT_UNBOUND")
        return {"status": _CANDIDATE, "run_dir": str(self.run_path), **proof}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "build"))
    parser.add_argument("--intent", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        intent = _sealed_entry(args.intent, os.environ)
        _network_fenced()
        result = getattr(Recovery(intent, os.environ, install_required=args.action == "build"), args.action)()
        result = {**result, **SAFE, "target_date": intent["target_date"], "generation_id": intent["generation_id"],
                  "recovery_id": intent["recovery_id"]}
    except Exception as error:
        print(json.dumps({"status": "CANNOT_CONFIRM", **SAFE, "error": f"{type(error).__name__}:{error}"}), flush=True)
        return 2
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
