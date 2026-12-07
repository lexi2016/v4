"""Finish one precomputed 12/07 generation inside the original owner's lock."""
import json
from pathlib import Path

from ops.research_panel_qfq_offline import FLAGS


TARGET = 20261207
GENERATION = "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79"
CANDIDATE_RECEIPT_SHA = "b552f76f8aff4bec9bc1bb47645aa70005ead96350ab4ac32af395dae8d5e8a4"


def _require(owner, condition, name):
    if not condition:
        raise owner.QfqGateError("DATED_OFFLINE_COMPLETION_" + name)


def make_dated_completion(owner, original_delta, *, proof_ref, approved_gate):
    """Use the current owner context at its existing delta call site.

    Callers opt in from a dated operator replay only. The actual owner builds
    the context and owns locking, baseline/CAS, metadata and publication.
    """
    delta_source = Path(original_delta.__code__.co_filename).resolve()
    _require(owner, original_delta.__code__.co_name == "run_delta"
             and delta_source == Path(owner.__file__).resolve().with_name("research_panel_delta.py")
             and callable(approved_gate), "OWNER_ENTRY_UNBOUND")
    proof = json.loads(owner._source(proof_ref, owner="dated completion immutable proof").read_bytes())
    receipt_ref = proof["candidate_receipt"]
    _require(owner, receipt_ref.get("sha256") == CANDIDATE_RECEIPT_SHA
             and proof.get("target_date") == TARGET and proof.get("generation_id") == GENERATION
             and proof.get("futu_history_calls") == 0 and all(proof.get(k) is v for k, v in FLAGS.items()),
             "PROOF_SCOPE_UNBOUND")
    frozen = json.loads(owner._source(receipt_ref, owner="dated unmodified candidate receipt").read_bytes())

    def complete(q, c):
        from ops import research_panel_logical as logical

        _require(owner, q is vars(owner) and c["target"] == TARGET and c["run_id"] == GENERATION
                 and c["publish"] is True and c["storage_layout"] == "arrow_blocks_v1"
                 and c.get("checkpoint_resume") is None and c.get("history_extension") is None
                 and c.get("tail_delta") is None and c.get("archive_additions") is None
                 and c.get("same_asof_ref") is None and not c.get("recovered")
                 and c["readiness"]["generation_id"] == GENERATION, "LOCKED_OWNER_CONTEXT_UNBOUND")
        run = c["run_dir"]
        candidate_receipt = run / "candidate_receipt.json"
        _require(owner, owner.sha(candidate_receipt) == CANDIDATE_RECEIPT_SHA
                 and frozen.get("status") == "CANDIDATE_READY"
                 and frozen.get("storage_layout") == "ARROW_BLOCKS_V1"
                 and frozen.get("generation_id") == GENERATION and frozen.get("run_dir") == str(run)
                 and frozen.get("target_date") == frozen.get("asof_date") == TARGET
                 and frozen.get("baseline_panel_sha256") == c["baseline_hashes"]
                 and all(frozen.get(k) == v for k, v in c["identity"].items())
                 and frozen.get("candidates") == {role: str(path) for role, path in c["candidates"].items()}
                 and frozen.get("snapshot_file_sha256") == owner.sha(c["snapshot_file"])
                 and all(frozen.get(k) is v for k, v in FLAGS.items()), "FROZEN_CANDIDATE_DRIFT")
        _require(owner, set(c["candidates"]) == set(c["pointers"]) == {"selector", "backtest"}
                 and c["frozen_baseline"] == owner.baseline_binding(c["pointers"]),
                 "ORIGINAL_BASELINE_DRIFT")
        for role, path in c["candidates"].items():
            _require(owner, owner.sha(path) == frozen["candidate_sha256"][role]
                     and frozen["counts"][role]["target_date_symbols"] == 5574
                     and frozen["counts"][role]["old_key_conservation"] is True,
                     "IMMUTABLE_ANCHOR_OR_CENSUS_DRIFT:" + role)
            logical.validate_closure(path)
        owner._source(frozen["quarantine_manifest"], owner="dated original quarantine")
        for ref in c["inherited_quarantine"].values():
            owner._source(ref, owner="prior-generation quarantine before publication")
        selector = c["candidates"]["selector"]
        gate_root = c["snapshot_file"].parent
        approved_gate(gate_root, selector, c["identity"], TARGET, c["snapshot"]["convention"])

        # These are the original post-build input, turnover, cache and CAS
        # checks. Keep them after the release gate and before any pointer write.
        snapshot = owner.load_snapshot(c["snapshot_file"], TARGET)
        actual = owner.generation_identity(snapshot, c["driver_path"], c["formula_path"],
                                           c["contract_csv"], input_root=gate_root)
        _require(owner, actual == {k: v for k, v in c["identity"].items() if k != "turnover_input_sha256"},
                 "INPUT_CHANGED_BEFORE_POINTER")
        c["turnover"].verify_binding()
        _require(owner, owner.turnover_watch_unchanged(c["readiness"]["turnover_watch"])
                 and owner.factor_cache_identity(c["data_root"], TARGET, snapshot) == c["readiness"]["factor_cache_identity"],
                 "FACTOR_OR_TURNOVER_CHANGED_BEFORE_POINTER")
        owner.check_baseline(c["pointers"], c["frozen_baseline"])
        owner.publish_pair(c["pointers"], c["candidates"], c["expected"], c["journal"],
                           expected_baseline=c["frozen_baseline"])

        owner._json(c["baseline_file"], owner.baseline_binding(c["pointers"]))
        owner._json(gate_root / "qfq_readiness.json", c["readiness"])
        selector_path, backtest_path = (str(c["candidates"][role]) for role in ("selector", "backtest"))
        authority = dict(final_status="PASS_QFQ_FULL_HISTORY", source_sha256=c["identity"]["input_sha256"],
                         generation_id=GENERATION)
        published = {**frozen, "status": "READY", "selector_pointer_ready": True, "backtest_pointer_ready": True,
                     "selector": selector_path, "backtest": backtest_path, "authority": authority}
        compatibility = dict(published, final_status=authority["final_status"], latest_trade_date=TARGET,
                             selector_current_after=selector_path, backtest_current_after=backtest_path,
                             qfq_contract=owner.panel_contract(selector),
                             canonical_rebuild_stage_status="FULL_LOGICAL_HISTORY_ORIGINAL_CANONICAL_PURE_FUNCTION",
                             formula_processing=dict(worker_context=dict(driver_path=str(c["driver_path"]),
                                 driver_sha256=c["identity"]["driver_sha256"], canonical_formula_path=str(c["formula_path"]),
                                 canonical_formula_sha256=c["identity"]["formula_sha256"])))
        owner._json(run / "meta.json", compatibility)
        owner._json(run / "task_summary.json", compatibility)
        owner._json(run / "stage_status.json", published)
        return published

    return complete
