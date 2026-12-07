"""Read-only migration uses original owner bytes and exact native lineage."""
from hashlib import sha256
import json

from v4_core.read_models.legacy_workbench_score_action import FLAGS
from v4_core.read_models.workbench_owner_evidence import WorkbenchOwnerEvidence


DAY = "2026-12-04"
COMPACT = "20261204"
SYMBOL = "600004.SH"
GENERATION = "a" * 64
INPUT = "b" * 64
SELECTOR = "c" * 64


def fixture(tmp_path):
    root = tmp_path / "owner"
    root.mkdir()

    def put(name, payload):
        path = root / name
        raw = json.dumps({**payload, **FLAGS}, ensure_ascii=False).encode()
        path.write_bytes(raw)
        return {"path": str(path), "sha256": sha256(raw).hexdigest()}

    identity = dict(data_date=COMPACT, source_generation=GENERATION, input_sha256=INPUT)
    manifest = put("manifest.json", {**identity, "schema_version": "v4.a_share.daily_product_manifest.v1",
                                    "sample_only": False, "status": "READY"})
    stock = put("f10-stock.json", {"symbol": SYMBOL, "status": "OBSERVED", "historical_PIT": False,
                                 "concept_status": "OBSERVED", "captured_at": "2026-12-04T09:43:00+00:00",
                                 "source_updated_date": "2026-12-04", "finance_updated_date": None,
                                 "source_text_sha256": "d" * 64, "concepts": [{"name": "港口"}]})
    checkpoint = put("checkpoint.json", {"identity": {**identity, "selector_sha256": SELECTOR},
                                        "items": {SYMBOL: stock}})
    f10 = put("receipt.json", {**identity, "schema":"v4.a_share.f10_daily_receipt.v1",
                              "numeric_manifest": manifest, "selector_sha256": SELECTOR, "status": "PARTIAL",
                              "historical_PIT": False, "captured_as_current_knowledge": True,
                              "checkpoint": checkpoint})
    rules = {"a_share_kb_action_v1.json": "e" * 64, "a_share_kb_hold_score_v1.json": "f" * 64}
    basis = "QFQ_ASOF_20261204"
    score_row = {"status": "MATERIALIZED", "symbol": SYMBOL, "trade_date": COMPACT,
                 "historical_PIT": False, "hold_score": {"kb_hold_score": 4},
                 "cache_identity": {"rules": rules, "price_basis": basis}, **FLAGS}
    score = put("score-row.json", score_row)
    score_index = put("score-index.json", {**identity, "numeric_manifest": manifest,
                                         "schema": "v4.workbench.daily_score_action.v1", "historical_PIT": False,
                                         "source_selector_sha256": SELECTOR, "items": {SYMBOL: score},
                                         "rules": rules, "price_basis": basis})
    descriptor = {**identity, **FLAGS, "numeric_manifest": manifest, "index": score_index}
    binding = {"root": str(root), "days": {DAY: {"numeric_manifest": manifest, "f10_receipt": f10,
                                                "score_action": descriptor}}}
    record = {"trade_date": DAY, "payload": {"source_refs": {
        "formula_evaluation": {"evaluation_date": DAY, "numeric_generation": GENERATION,
                               "numeric_input_sha256": INPUT, "numeric_manifest_sha256": manifest["sha256"],
                               "numeric_selector_sha256": SELECTOR},
        "selector_close": {"sha256": SELECTOR}}, "rows": []}}
    return root, binding, record, score_row


def test_exact_owner_f10_and_score_projection_without_mutable_owner_index(tmp_path):
    root, spec, record, original_score = fixture(tmp_path)
    reader = WorkbenchOwnerEvidence(spec, tmp_path / "private")
    f10 = reader.f10(record, SYMBOL)
    assert f10["status"] == "OBSERVED"
    assert f10["f10"]["concepts"] == [{"name": "港口"}]
    assert f10["f10"]["captured_at"] == "2026-12-04T09:43:00+00:00"
    assert f10["owner_evidence"]["input_sha256"] == INPUT
    score = reader.score(record, SYMBOL)
    assert score["row"] == original_score
    assert score["hold_score_contract_sha256"] == original_score["cache_identity"]["rules"]["a_share_kb_hold_score_v1.json"]
    (root / "index.json").write_text("{}")
    assert reader.score(record, SYMBOL) == score
    assert reader.f10(record, SYMBOL) == f10


def test_missing_and_drifted_owner_evidence_fails_closed(tmp_path):
    root, spec, record, _ = fixture(tmp_path)
    reader = WorkbenchOwnerEvidence(spec, tmp_path / "private")
    assert reader.f10(record, "600060.SH")["status"] == "CANNOT_CONFIRM_SOURCE_GAP"
    assert reader.score(record, "600060.SH")["reason"] == "SYMBOL_NOT_MATERIALIZED_FOR_DATE"
    assert reader.score({"trade_date": "2026-12-07"}, SYMBOL) is None
    (root / "f10-stock.json").write_text("{}")
    assert reader.f10(record, SYMBOL)["f10"] is None
    record["payload"]["source_refs"]["formula_evaluation"]["numeric_input_sha256"] = "0" * 64
    assert reader.score(record, SYMBOL) == {"status": "CANNOT_CONFIRM", "row": None,
                                           "reason": "BOUND_ORIGINAL_SCORE_EVIDENCE_INVALID"}
