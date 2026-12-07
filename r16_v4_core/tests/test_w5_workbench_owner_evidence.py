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


def test_rule_projection_isolates_unknown_groups_and_reads_one_signed_row(tmp_path):
    root, spec, record, _ = fixture(tmp_path)

    def seal(name, value):
        path = root / name
        raw = json.dumps({**value, **FLAGS}).encode()
        path.write_bytes(raw)
        return {"path": str(path), "sha256": sha256(raw).hexdigest()}

    anchor_symbol = "000028.SZ"
    gap_symbol = "000009.SZ"
    source_gap = "002717.SZ"
    row_refs = {}
    for symbol, status, reason in (
        (anchor_symbol, "UNKNOWN", "OLD_DESCRIPTOR_AND_NEW_FILTER_ANCHOR_DIFFER"),
        (gap_symbol, "UNKNOWN", "RISK_APPLICABILITY_OR_INPUT_PENDING"),
        (source_gap, "UNKNOWN", "UNKNOWN_SOURCE_ADMISSION"),
        (SYMBOL, "FALSE", "REDGREEN_FALSE"),
    ):
        eligible = "UNKNOWN" if symbol == source_gap else "TRUE"
        definitions = {group: {"status": eligible, "reasons": [reason] if eligible == "UNKNOWN" else []}
                       for group in ("nav_breakout", "nav_pullback", "nav_smallk", "original")}
        definitions["nav_pullback"] = {"status": status, "reasons": [reason]}
        row_refs[symbol] = seal(f"{symbol}.json", {
            "symbol": symbol, "data_date": COMPACT,
            "pending_groups": "|".join(group for group, v in definitions.items() if v["status"] == "UNKNOWN"),
            "evaluation": {"symbol": symbol, "asof": COMPACT, "layers": definitions},
        })
    product = seal("rules-product.json", {
        "schema_version": "v4.a_share.daily_product.v1", "sample_only": False, "status": "PARTIAL_WITH_ROWS",
        "data_date": COMPACT, "source_generation": GENERATION, "row_refs": row_refs,
        "source_identity": {"generation": GENERATION, "asof": int(COMPACT), "input_sha256": INPUT,
                            "selector_artifact_sha256": SELECTOR},
    })
    original = json.loads((root / "manifest.json").read_bytes())
    numeric = seal("rules-manifest.json", {**original, "status": "PARTIAL_WITH_ROWS", "artifact": product})
    spec["days"][DAY]["numeric_manifest"] = numeric
    record["payload"]["source_refs"]["formula_evaluation"]["numeric_manifest_sha256"] = numeric["sha256"]
    reader = WorkbenchOwnerEvidence(spec, tmp_path / "private")

    assert reader.rules(record, anchor_symbol)["status"] == "ANCHOR_APPLICABILITY_PENDING"
    gap = reader.rules(record, gap_symbol)
    assert gap["status"] == "NUMERIC_OR_RISK_EVIDENCE_PENDING"
    assert gap["groups"]["original"] == {"status": "TRUE", "reason_codes": []}
    assert gap["groups"]["nav_pullback"]["status"] == "UNKNOWN"
    assert gap["row_sha256"] == row_refs[gap_symbol]["sha256"]
    assert gap["numeric_manifest_sha256"] == numeric["sha256"]
    assert reader.rules(record, source_gap)["formal_exemption_status"] == "CANNOT_CONFIRM"
    assert reader.rules(record, SYMBOL)["status"] == "RULES_ASSESSED"
    assert reader.rules(record, "600000.SH")["cannot_confirm"] == ["SYMBOL_NOT_IN_BOUND_NUMERIC_PRODUCT"]
    (root / f"{gap_symbol}.json").write_text("{}")
    assert reader.rules(record, gap_symbol)["status"] == "CANNOT_CONFIRM"
    assert reader.rules(record, SYMBOL)["status"] == "RULES_ASSESSED"


def test_daily_product_keeps_score_contract_and_adds_only_requested_rule_evidence(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from v4_core.api.routes_workbench import build_workbench_router
    from v4_core.read_models import workbench_native

    revision = "e" * 64
    record = {"trade_date": DAY, "kind": workbench_native.KIND,
              "payload": {"daily_scores": {SYMBOL: {"symbol": SYMBOL, "score": 4}}}}
    binding = SimpleNamespace(record=record, requested_owner_id=None, identity=lambda: {"revision": revision})
    calls = []

    def rules(requested_record, symbol):
        assert requested_record is record
        calls.append(symbol)
        return {"symbol": symbol, "status": "NUMERIC_OR_RISK_EVIDENCE_PENDING"}

    monkeypatch.setattr(workbench_native, "bind_workbench", lambda *args: binding)
    app = FastAPI()
    index = SimpleNamespace(native=SimpleNamespace(manifests=SimpleNamespace(claimed=lambda: True)))
    app.include_router(build_workbench_router(SimpleNamespace(db_path=tmp_path / "test.sqlite"), index, native=True,
                                             workbench_owner_evidence=SimpleNamespace(rules=rules)))
    with TestClient(app) as client:
        endpoint = f"/api/v4/research/a-share/daily-product?date={COMPACT}"
        aggregate = client.get(endpoint).json()
        assert aggregate["status"] == "READY" and aggregate["count"] == 1
        assert "rule_evidence" not in aggregate and calls == []
        assessed = client.get(f"{endpoint}&symbol={SYMBOL}").json()
        assert assessed["rows"] == aggregate["rows"]
        assert assessed["status"] == "READY"
        assert assessed["rule_evidence"]["status"] == "NUMERIC_OR_RISK_EVIDENCE_PENDING"
        missing = client.get(f"{endpoint}&symbol=000009.SZ").json()
        assert missing["status"] == "CANNOT_CONFIRM" and missing["count"] == 0
        assert missing["rule_evidence"]["symbol"] == "000009.SZ"
        assert calls == [SYMBOL, "000009.SZ"]
