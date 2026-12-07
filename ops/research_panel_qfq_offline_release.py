"""One-date release proof for completed 12/07 official-cash offline replay.

The sealed owner and its historical Futu release gate remain byte-identical.
Only the explicit dated operator replay uses this verifier.
"""
import json
import os
from pathlib import Path

from ops.research_panel_qfq_offline import FLAGS, OFFLINE_CASH
from ops.research_panel_factor_cache import RESEARCH_CARRY_LABEL

TARGET = 20261207
PREVIOUS = 20261204
GENERATION = "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79"
PROOF_SCHEMA = "qfq_exact_dated_offline_release_proof.v1"
ADMISSION_SCHEMA = "qfq_exact_dated_offline_release_independent_review.v1"
MUTATED_TUPLE = {"adapter_sha256", "input_adapter_sha256", "factor_cache_sha256"}
CASH = {"000887.SZ": -0.05, "600377.SH": -0.25, "600765.SH": -0.05714,
        "603350.SH": -0.10, "603856.SH": -0.04}


def _require(owner, test, reason):
    if not test:
        raise owner.QfqGateError("DATED_OFFLINE_RELEASE_" + reason)


def _load(owner, ref, who):
    return json.loads(owner._source(ref, owner=who).read_bytes())


def _proof(owner, ref):
    raw = _load(owner, ref, "exact dated offline release proof")
    _require(owner, raw.get("schema") == PROOF_SCHEMA and raw.get("target_date") == TARGET
             and raw.get("generation_id") == GENERATION
             and all(raw.get(k) is v for k, v in FLAGS.items())
             and raw.get("futu_history_calls") == 0
             and raw.get("historical_PIT") is False
             and set(raw["baseline"]) == {"selector", "backtest"},
             "PROOF_SCOPE_UNBOUND")
    return raw


def _historical_gate(owner, original_gate, root, identity, target, convention, proof):
    current_source = Path(owner.__file__).resolve()
    _require(owner, original_gate.__code__.co_name == "verify_release_gate"
             and Path(original_gate.__code__.co_filename).resolve() == current_source
             and owner._release_tuple_bound(), "SEALED_OWNER_GATE_UNBOUND")
    configured = {"path": os.environ.get("V4_QFQ_CONVENTION_ACCEPTANCE_PATH"),
                  "sha256": os.environ.get("V4_QFQ_CONVENTION_ACCEPTANCE_SHA256")}
    _require(owner, configured == proof["historical_acceptance"], "ORIGINAL_ACCEPTANCE_ENV_DRIFT")
    accepted = _load(owner, configured, "original convention acceptance")
    initial = _load(owner, accepted["initial_oracle_receipt"], "original independent display review")
    rows = accepted.get("approved_tuple_entries", [])
    _require(owner, len(rows) == 1 and initial.get("status") == "PASS_FUTU_DISPLAY_ORACLE"
             and initial.get("asof_date") == accepted.get("initial_asof_date")
             and initial.get("historical_PIT") is False
             and all(initial.get(k) is v for k, v in FLAGS.items()), "HISTORICAL_AUTHORITY_UNBOUND")
    entry = rows[0]
    ancestor = entry["code_binding"]
    review = _load(owner, entry["equivalence_receipt"], "independent original owner equivalence")
    candidate = owner._code_binding(identity)
    difference = {key for key in candidate if candidate[key] != ancestor.get(key)}
    _require(owner, difference == MUTATED_TUPLE
             and review.get("candidate_owner", {}).get("sha256") == ancestor["adapter_sha256"]
             and review.get("baseline_owner", {}).get("sha256") == accepted["code_binding"]["adapter_sha256"]
             and review.get("initial_displayed_oracle_receipt") == accepted["initial_oracle_receipt"]
             and review.get("independent_review_status") == "PASS"
             and review.get("reviewer_id") == entry["reviewer_id"] != review.get("author_id")
             and review.get("provider_calls") == 0 and review.get("new_displayed_oracle") is False,
             "HISTORICAL_EQUIVALENCE_UNBOUND")
    previous_source = owner._source(review["candidate_owner"], owner="accepted historical ancestor")
    kernel = owner.computation_kernel_sha(current_source)
    _require(owner, owner.sha(current_source) == candidate["adapter_sha256"]
             and owner.sha(current_source.with_name("research_panel_adjustment_inputs.py")) == candidate["input_adapter_sha256"]
             and owner.sha(current_source.with_name("research_panel_factor_cache.py")) == candidate["factor_cache_sha256"]
             and kernel == owner.computation_kernel_sha(previous_source)
             == review.get("candidate_kernel_sha256") == review.get("baseline_kernel_sha256"),
             "COMPUTATION_KERNEL_DRIFT")
    oracle_path = Path(root) / "qfq_futu_oracle.json"
    oracle = _load(owner, initial["oracle"], "original historical display oracle")
    # An available same-date oracle retains its original precedence and cannot
    # be superseded by the earlier acceptance or the dates below.
    if oracle_path.is_file() and json.loads(oracle_path.read_bytes()).get("asof_date") == target:
        return oracle, initial, identity, kernel
    _require(owner, oracle_path.is_file() and owner.sha(oracle_path) == initial["oracle"]["sha256"],
             "ORIGINAL_WORKSPACE_ORACLE_BYTES_DRIFT")
    return oracle, initial, {**identity, **ancestor}, kernel


def _cash_scope(owner, snapshot):
    records = snapshot["research_factor_receipts"]
    scopes = records.get("offline_refresh_codes", [])
    states = {k: records["symbols"][k]["status"] for k in scopes}
    _require(owner, len(scopes) == len(set(scopes)) == 63
             and records.get("provider_call_count") == records.get("invocation_provider_call_count") == 0
             and records.get("refresh_required_codes") == []
             and snapshot.get("offline_factor_excluded_target_codes") == []
             and {k for k, status in states.items() if status == OFFLINE_CASH} == set(CASH)
             and sum(v == RESEARCH_CARRY_LABEL for v in states.values()) == 58,
             "FACTOR_SCOPE_DRIFT")
    for symbol, b in CASH.items():
        factor = records["symbols"][symbol]
        expected = {"ex_date": TARGET, "a": 1.0, "b": b, "volume_a": 1.0}
        symbol_input = snapshot["symbols"][symbol]
        _require(owner, factor["official_cash_event"] == expected
                 and symbol_input["source_method"] == OFFLINE_CASH
                 and symbol_input["events"][-1] == expected
                 and len([row for row in symbol_input["events"] if row["ex_date"] > PREVIOUS]) == 1,
                 "CASH_EVENT_DRIFT:" + symbol)
    return dict(carried=58, exact_official_cash=5, factor_exclusions=0)


def _candidate_panel(owner, receipt, role, ref, generation):
    previous = owner._source(ref, owner="dated replay existing baseline " + role)
    candidate = owner._source({"path": receipt["candidates"][role], "sha256": receipt["candidate_sha256"][role]},
                              owner="dated replay completed output " + role)
    original_meta = owner.panel_contract(previous)
    new_meta = owner.panel_contract(candidate)
    counts = receipt["counts"][role]
    _require(owner, original_meta.get("asof_date") == PREVIOUS and new_meta.get("asof_date") == TARGET
             and new_meta.get("generation_id") == generation and new_meta.get("input_sha256") == receipt["input_sha256"]
             and new_meta.get("snapshot_file_sha256") == receipt["snapshot_file_sha256"]
             and counts.get("old_key_conservation") is True and counts.get("target_date_symbols") == 5574
             and counts.get("appended_rows") == 5574 and counts.get("panel_rows") > 17_000_000,
             "PANEL_ROLE_UNBOUND:" + role)
    return previous, candidate


def _cash_readback(owner, previous, candidate, role):
    volume = "volume" if role == "selector" else "vol"
    columns = ["ts_code", "trade_date", "close", volume]
    def read(path):
        schema = owner.pq.ParquetFile(path).schema_arrow.field("trade_date").type
        day = str(PREVIOUS) if owner.pa.types.is_string(schema) or owner.pa.types.is_large_string(schema) else PREVIOUS
        frame = owner.pq.read_table(path, columns=columns,
                                    filters=[("ts_code", "in", list(CASH)), ("trade_date", "=", day)]).to_pylist()
        return {row["ts_code"]: row for row in frame}
    first, second = read(previous), read(candidate)
    _require(owner, set(first) == set(second) == set(CASH), "CASH_READBACK_KEYS_UNBOUND")
    for symbol, b in CASH.items():
        old, new = first[symbol], second[symbol]
        # Binary arithmetic may place the same source expression on either
        # side of a machine ULP during affine composition, never a tick.
        tolerance = 8 * max(abs(old["close"]), 1.0) * 2**-52
        _require(owner, abs(new["close"] - (old["close"] + b)) <= tolerance
                 and new[volume] == old[volume], "CASH_PREFIX_READBACK_DRIFT:" + symbol)


def verify_dated_release(owner, original_gate, root, output, identity, target, convention,
                         *, proof_ref, approval_ref=None):
    """Verify sealed real data without writing; approval is required at replay."""
    proof = _proof(owner, proof_ref)
    _require(owner, target == TARGET and proof["convention"] == convention, "TARGET_OR_CONVENTION_DRIFT")
    if approval_ref is not None:
        approval = _load(owner, approval_ref, "independent dated offline release review")
        _require(owner, approval.get("schema") == ADMISSION_SCHEMA
                 and approval.get("status") == "PASS_EXACT_OFFLINE_QFQ_RELEASE_GATE"
                 and approval.get("proof_sha256") == proof_ref["sha256"]
                 and approval.get("implementation_sha256") == owner.sha(Path(__file__).resolve())
                 and approval.get("target_date") == TARGET and approval.get("generation_id") == GENERATION
                 and isinstance(approval.get("reviewer_id"), str) and approval["reviewer_id"]
                 and approval["reviewer_id"] != approval.get("writer_id")
                 and all(approval.get(k) is v for k, v in FLAGS.items()),
                 "INDEPENDENT_ADMISSION_UNBOUND")
    receipt = _load(owner, proof["candidate_receipt"], "sealed completed dated replay receipt")
    _require(owner, receipt.get("status") == "CANDIDATE_READY" and receipt.get("generation_id") == GENERATION
             and receipt.get("asof_date") == receipt.get("target_date") == TARGET
             and receipt.get("storage_layout") == "ARROW_BLOCKS_V1" and receipt.get("convention") == convention
             and Path(output) == Path(receipt["candidates"]["selector"])
             and all(receipt.get(k) == v for k, v in identity.items())
             and receipt.get("baseline_panel_sha256") == {key: ref["sha256"] for key, ref in proof["baseline"].items()},
             "COMPLETED_GENERATION_UNBOUND")
    generation = owner.canonical_sha(dict(target=TARGET, baseline_panel_sha256=receipt["baseline_panel_sha256"], **identity))
    _require(owner, generation == GENERATION, "GENERATION_ADDRESS_DRIFT")
    snapshot_path = owner._source(receipt["adjustment_snapshot"], owner="completed dated adjustment snapshot")
    snapshot = owner.load_snapshot(snapshot_path, TARGET)
    _require(owner, receipt["snapshot_file_sha256"] == receipt["adjustment_snapshot"]["sha256"]
             and owner.canonical_sha(snapshot) == identity["input_sha256"]
             and snapshot.get("offline_factor_scope") == proof["factor_scope"],
             "ADJUSTMENT_SNAPSHOT_DRIFT")
    scope = _cash_scope(owner, snapshot)
    oracle, initial, accepted_identity, kernel = _historical_gate(
        owner, original_gate, root, identity, target, convention, proof)
    _require(owner, {row["ts_code"] for row in oracle["rows"]}.isdisjoint(CASH)
             and oracle["input_sha256"] == initial["input_sha256"]
             and oracle["asof_date"] == initial["asof_date"],
             "HISTORICAL_ORACLE_SCOPE_CONFLICT")
    for role in ("selector", "backtest"):
        previous, candidate = _candidate_panel(owner, receipt, role, proof["baseline"][role], generation)
        _cash_readback(owner, previous, candidate, role)
    original_gate(root, output, accepted_identity, target, convention)
    owner.verify_display_oracle(oracle, output, {"input_sha256": initial["input_sha256"]}, initial["asof_date"])
    return dict(status="PASS_EXACT_OFFLINE_QFQ_RELEASE_GATE", generation_id=generation,
                original_gate="PASS", old_display_oracle_rows=len(oracle["rows"]),
                computation_kernel_sha256=kernel, **scope, **FLAGS)


def make_dated_release_gate(owner, original_gate, *, proof_ref, approval_ref):
    """Return an explicitly scoped operator gate, never a default fallback."""
    if not approval_ref:
        raise owner.QfqGateError("DATED_OFFLINE_RELEASE_INDEPENDENT_ADMISSION_REQUIRED")

    def dated_gate(root, output, identity, target, convention):
        result = verify_dated_release(owner, original_gate, root, output, identity, target, convention,
                                      proof_ref=proof_ref, approval_ref=approval_ref)
        print(json.dumps(result, sort_keys=True), flush=True)

    return dated_gate
