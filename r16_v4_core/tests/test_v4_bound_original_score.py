from hashlib import sha256

import pytest

from v4_core.contracts.workbench import SAFETY_FLAGS
from v4_core.read_models import workbench_native as reader
from v4_core.runner.state import json_bytes


@pytest.mark.parametrize("variant", (
    "complete", "partial", "existing", "wrong_sha", "wrong_numeric", "wrong_symbol",
    "wrong_rule", "unsafe", "fabricated_total", "wrong_prefix", "not_eligible",
))
def test_bound_original_score_uses_signed_date_and_rules(tmp_path, variant):
    header = {"source_date": "2026-12-07", "observation_date": "2026-12-08", "source_input_sha256": "1" * 64,
              "authority_panel": {"generation": "2" * 64, "input_sha256": "3" * 64, "sha256": "4" * 64},
              "selector_sha256": "5" * 64, "history_price_basis": "QFQ_ASOF_20261207",
              "history_volume_basis": "QFQ_EVENT_VOLUME"}
    day, symbol = header["source_date"], "002541.SZ"
    day_number = day.replace("-", "")
    authority = header["authority_panel"]
    numeric_sha = "5a34fef0b6adf0246589a7dd168a48dd2b80e3a17927300941c3fee912c3fbdd"
    action = "a_share_kb_action_v1.json"
    hold = "a_share_kb_hold_score_v1.json"
    rules = {action: "a" * 64, hold: "b" * 64}
    basis = {"asof_date": int(day_number), "amount_basis": "RAW_TURNOVER", "price_basis": "QFQ_ASOF",
             "volume_basis": "QFQ_EVENT_VOLUME"}
    candidate = {"symbol": symbol, "eligible_candidate": variant != "not_eligible"}
    payload = {**SAFETY_FLAGS, "observation_date": header["observation_date"], "authority_panel": authority,
               "source_refs": {"selector_close": {"sha256": header["selector_sha256"]}, "formula_evaluation": {
                   "numeric_manifest_sha256": numeric_sha, "numeric_input_sha256": authority["input_sha256"],
                   "numeric_selector_sha256": header["selector_sha256"]}},
               "rows": [candidate], "security_names": {symbol: "测试证券"}, "history_sha256": {}, "daily_scores": {},
               "history_price_basis": header["history_price_basis"], "history_volume_basis": header["history_volume_basis"]}
    record = {"trade_date": day, "input_sha256": header["source_input_sha256"], "publication_id": "1" * 64, "payload": payload}
    score = {"kb_hold_score": 4, "kb_hold_score_min": 4, "kb_hold_score_max": 4, "kb_hold_score_status": "COMPLETE"}
    cache = {"symbol": symbol, "trade_date": day_number, "price_basis": basis, "rules": dict(rules), "prefix_sha256": "2" * 64,
             "qualification": {"status": "CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH", "evidence_sha256": "3" * 64}}
    row = {**SAFETY_FLAGS, "symbol": symbol, "trade_date": day_number, "status": "MATERIALIZED", "historical_PIT": False,
           "hold_score": score, "cache_identity": cache, "kb": {}, "n_structure": {},
           "action": {"kb_action_rule_sha256": rules[action]},
           "writer_provenance": {"module": "materialize_workbench_score_action.py",
                                 "sha256": "5c3df10a228ef220d2167dfd087a4fbbac3e9dec545821aa29301a5970b5ed5f"}}
    bundle = {
        **SAFETY_FLAGS, "schema": "v4.workbench_bound_original_score_projection.v1", "source_date": day,
        "observation_date": header["observation_date"], "source_input_sha256": record["input_sha256"],
        "source_generation": authority["generation"], "authority_input_sha256": authority["input_sha256"],
        "numeric_manifest_sha256": numeric_sha, "selector_sha256": header["selector_sha256"], "price_basis": basis,
        "rules": rules, "members": {symbol: row},
    }
    if variant in {"partial", "fabricated_total"}:
        score.update(kb_hold_score=None if variant == "partial" else 4, kb_hold_score_max=5, kb_hold_score_status="PARTIAL_UNKNOWN")
    if variant == "wrong_numeric":
        bundle["numeric_manifest_sha256"] = "9" * 64
    if variant == "wrong_symbol":
        row["symbol"] = "300015.SZ"
    if variant == "wrong_rule":
        cache["rules"][action] = "9" * 64
    if variant == "unsafe":
        row["production_allowed"] = True
    if variant == "wrong_prefix":
        cache["prefix_sha256"] = "missing"
    if variant == "existing":
        payload["daily_scores"] = {symbol: {**row, "hold_score": {**score, "kb_hold_score": 3},
                                              "cache_identity": {**cache, "history_sha256": "9" * 64}}}
        payload["history_sha256"] = {symbol: "9" * 64}
    raw = json_bytes(bundle)
    digest = sha256(raw).hexdigest()
    path = tmp_path / "assets/scores.json"
    path.parent.mkdir()
    path.write_bytes(raw)
    projections = reader.WorkbenchReleaseProjections(tmp_path, {
        "original_scores": {"path": "assets/scores.json", "sha256": digest},
    })
    if variant == "wrong_sha":
        path.write_bytes(raw + b"\n")
    result = reader.single_research_view(record, symbol, release_projections=projections)
    if variant in {"complete", "partial"}:
        assert result["status"] == "MATERIALIZED" and result["row"] == row
        assert result["score_projection"]["sha256"] == digest and result["score_row_sha256"] == sha256(json_bytes(row)).hexdigest()
        assert result["row"]["hold_score"]["kb_hold_score"] == (None if variant == "partial" else 4)
    elif variant == "existing":
        assert result["status"] == "MATERIALIZED" and "score_projection" not in result
        assert result["row"]["hold_score"]["kb_hold_score"] == 3
    else:
        assert result["status"] == "CANNOT_CONFIRM" and result["row"] is None
