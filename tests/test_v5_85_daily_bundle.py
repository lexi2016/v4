from copy import deepcopy
import json

import pytest

from ops import v5_85_daily_bundle as v5


def make_symbol(number):
    return f"{number:06}.SZ"


def feature(number, l2="L2_A", **changes):
    symbol = make_symbol(number)
    return {"symbol": symbol, "l2": l2, "amplitude60": 0.03, "mature60": 10, "stabilized60": 6,
            "t04": True, "t09": False, "v01_trap": False,
            "evidence_refs": {field: f"native#/{symbol}/{field}" for field in v5.REQUIRED_REFS}, **changes}


def regime(width):
    return {"market_regime": {"width_ratio": width, "source_ref": "frozen-1202-breadth"}}


def test_shadow_pending_and_exact_breadth_boundary():
    active = {make_symbol(1), make_symbol(2)}
    p = v5.build_probe(regime(0.18059088241048718), active, {})
    assert p["status"] == "PENDING_EXACT_FEATURES" and p["rows"] == []
    assert p["dispositions"] == {"UNKNOWN": 2}
    assert p["breadth"]["cold"] is True and p["mode"] == "SHADOW_ONLY"
    assert v5.build_probe(regime(.20), active, {})["status"] == "NOT_TRIGGERED"
    assert v5.build_probe(regime(None), active, {})["status"] == "UNKNOWN_BREADTH"


def test_filters_with_exact_evidence_boolean_and_inclusive_band():
    assert v5.classify_feature(feature(1, amplitude60=.022))[0] == "ELIGIBLE"
    assert v5.classify_feature(feature(1, amplitude60=.065))[0] == "ELIGIBLE"
    assert v5.classify_feature(feature(1, amplitude60=.021999))[0] == "OUTSIDE_AMPLITUDE_BAND"
    assert v5.classify_feature(feature(1, amplitude60=.065001))[0] == "OUTSIDE_AMPLITUDE_BAND"
    assert v5.classify_feature(feature(1, t04=False, t09=False))[0] == "NO_T04_T09_CONFIRMATION"
    assert v5.classify_feature(feature(1, t04=False, t09=True, v01_trap=True))[0] == "V01_NATIVE_TRAP"
    assert v5.classify_feature(feature(1, t09=None))[0] == "UNKNOWN"
    assert v5.classify_feature(feature(1, t09=0))[0] == "UNKNOWN"
    assert v5.classify_feature(feature(1, evidence_refs={}))[0] == "UNKNOWN"
    assert v5.classify_feature(feature(1, mature60=0, stabilized60=1))[0] == "UNKNOWN"


def test_tactic_precedes_support_and_known_zero_precedes_unobservable():
    candidates = [feature(1, t04=False, t09=True, stabilized60=10), feature(2, mature60=0, stabilized60=0),
                  feature(3, mature60=3, stabilized60=0), feature(4, mature60=5, stabilized60=4)]
    evaluated = [v5.classify_feature(candidate)[1] for candidate in candidates]
    assert [row["symbol"] for row in v5.rank_candidates(evaluated)] == [make_symbol(i) for i in (4, 3, 2, 1)]


def test_full_and_partial_seats_obey_actual_l2_cap():
    indexed = {make_symbol(i): feature(i, f"L2_{i % 7}") for i in range(1, 41)}
    full = v5.build_probe(regime(.19), set(indexed), indexed)
    assert full["status"] == "TOP30_READY" and full["selected_count"] == 30
    assert max(full["l2_counts"].values()) <= 9
    short_labels = ["A"] * 6 + ["B"] * 3 + ["C"] * 2 + ["D"]
    short_rows = {make_symbol(i): feature(i, label) for i, label in enumerate(short_labels, 1)}
    short = v5.build_probe(regime(.19), set(short_rows), short_rows)
    assert short["status"] == "PARTIAL_SEATS" and short["selected_count"] == 7
    assert max(short["l2_counts"].values()) * 10 <= 3 * short["selected_count"]
    one_group = {key: {**value, "l2": "ONE"} for key, value in indexed.items()}
    assert v5.build_probe(regime(.19), set(one_group), one_group)["status"] == "INSUFFICIENT_L2_DIVERSITY"


def frozen_inputs():
    selection = {key: [key] for key in v5.contract.OVERNIGHT_RULE_FIELDS}
    mother_ref = {"sha256": v5.MOTHER_SHA256, "size_bytes": 100, "name": "original_mother.json"}
    origin = {"pair_sha256": "1" * 64, "selector_sha256": "2" * 64, "producer_receipt_sha256": "3" * 64,
              "generation_id": "4" * 64, "sector_taxonomy_sha256": "5" * 64}
    stocks, native_decisions = [], {}
    for i in range(1, 201):
        code = make_symbol(i)
        ref = f"#/decisions/{code}/evidence"
        item = {"ts_code": code, "name": code, "mother_rank": i, "rule_code": "IN_CORE_8", "reason_ref": ref,
                "industry_label": "其他公用事业" if i <= 2 else "其他", "industry_label_basis": "bound_native_tag"}
        stocks.append(item)
        native_decisions[code] = {"status": "SELECTED", "reason_ref": ref, "rule_code": "IN_CORE_8",
                                  "evidence": {"source": "native", "score": 6.0}}
    mother = {**v5.contract.LOCKS, "D": v5.FEATURE_DATE, "trade_date": v5.TARGET_SESSION,
              "total_count": 200, "selection_contract": selection, "sources": origin,
              "rules": {"IN_CORE_8": {"description": "observed fixture selection"}},
              "sources_health": {"scope_total": 200, "active_liquid_after_known_risk": 200},
              "stocks": stocks, "decisions": native_decisions}
    compiled = [dict(stock, reason_ref=mother_ref["name"] + stock["reason_ref"]) for stock in stocks]
    bundle = {**regime(.19), "header": {**v5.contract.LOCKS, "bundle_id": v5.BUNDLE_ID, "D": v5.FEATURE_DATE,
                                       "target_session": v5.TARGET_SESSION, "calendar_ref": {"sha256": "6" * 64}},
              "sources": [{**origin, "role": "signed_v4_formula_source"}], "focus": [
                  {"ts_code": row["ts_code"], "mother_rank": row["mother_rank"], "source_ref": row["reason_ref"]}
                  for row in compiled[:8]], "stocks": compiled, "formal_score_delta": 0,
              "consumer_binding": {"mother_200": mother_ref, "early_rerank": None}, "selection_contract": selection,
              "shadow_probes": {"B1_V122_PROBE": {"immutable": "original"}}}
    adjustment = {**origin, "ref": "v4:fixture#/adjustment_snapshot", "sha256": origin["producer_receipt_sha256"]}
    return bundle, mother, adjustment


def test_sealing_preserves_formal_bundle_b1_and_honest_missing_cases(monkeypatch):
    bundle, mother, adjustment = frozen_inputs()
    original = deepcopy(bundle)
    signed = b"frozen fixture only"
    signed_sha = v5.contract.content_sha(signed)
    monkeypatch.setattr(v5, "MORNING_SHA256", signed_sha)
    updated, diagnostic, rules = v5.compile_signed_bundle(bundle, mother, 100, (signed, signed_sha), adjustment)
    assert bundle == original
    assert {k: val for k, val in updated.items() if k not in {"header", "shadow_probes"}} == {
        k: val for k, val in original.items() if k not in {"header", "shadow_probes"}}
    assert {key: updated["header"][key] for key in original["header"]} == original["header"]
    assert updated["shadow_probes"]["B1_V122_PROBE"] == original["shadow_probes"]["B1_V122_PROBE"]
    assert set(updated["shadow_probes"]) - set(original["shadow_probes"]) == {v5.PROBE_KEY}
    assert updated["header"]["morning_rule_ref"] == v5.MORNING_VERSION
    assert updated["header"]["rule_sha256"] == v5.contract.content_sha(rules)
    assert diagnostic["bundle_provenance"]["output_bundle_sha256"] == v5.contract.content_sha(v5.contract.json_bytes(updated))
    assert v5.contract.json_bytes(diagnostic["canonical_rule_contract"]) == rules
    assert updated["header"]["sop_version"] == "V1.3"
    assert updated["header"]["adjustment_ref"] == adjustment
    assert updated["shadow_probes"][v5.PROBE_KEY]["status"] == "PENDING_EXACT_FEATURES"
    assert diagnostic["core_utility_or_healthcare_label_count"] == 2
    assert diagnostic["reported_missed_count"] == 14 and diagnostic["source_confirmed_missed_count"] == 0
    assert diagnostic["missed_status"] == "CANNOT_CONFIRM" and diagnostic["missed_in_shadow_count"] is None
    with pytest.raises(ValueError, match="signed rules SHA-256 mismatch"):
        v5.compile_signed_bundle(bundle, mother, 100, (b"different", signed_sha), adjustment)


def test_feature_projection_pins_source_and_symbol_specific_evidence():
    bundle, mother, _ = frozen_inputs()
    stock = feature(1)
    code = stock["symbol"]
    selector = mother["sources"]["selector_sha256"]
    taxonomy = mother["sources"]["sector_taxonomy_sha256"]
    prefix = f"sha256:{selector}#/A/{v5.FEATURE_DATE}/{code}"
    stock["evidence_refs"] = {"l2": f"sha256:{taxonomy}#/rows/{code}/l2",
                              "amplitude60": f"{prefix}/mean60_range_over_previous_close",
                              "wy": f"{prefix}/causal_WY_mature_by_D", "t04": f"{prefix}/ACT082_T04_B2_CONFIRM",
                              "t09": f"{prefix}/ACT082_T09_PIT_FILL"}
    feature_doc = {"schema": v5.FEATURES_SCHEMA, "D": v5.FEATURE_DATE, "mother_sha256": v5.MOTHER_SHA256,
                   "source_bindings": {name: {"sha256": sha} for name, sha in v5.ACT_PINS.items()}, "rows": [stock]}
    feature_doc["source_bindings"].update(
        selector={"sha256": selector, "D": v5.FEATURE_DATE, "generation_id": mother["sources"]["generation_id"],
                  "role": "V4_AUTHORITY_SELECTOR", "price_basis": "QFQ_ASOF"},
        taxonomy={"sha256": taxonomy}, paired_generation={"sha256": mother["sources"]["pair_sha256"]},
        producer_receipt={"sha256": mother["sources"]["producer_receipt_sha256"]},
        calendar={"sha256": bundle["header"]["calendar_ref"]["sha256"]})
    indexed = v5.feature_index(feature_doc, mother, bundle, {code})
    assert v5.classify_feature(indexed[code])[0] == "ELIGIBLE"
    stock["evidence_refs"]["t09"] = "unbound native claim"
    assert v5.classify_feature(v5.feature_index(feature_doc, mother, bundle, {code})[code])[0] == "UNKNOWN"
    with pytest.raises(ValueError, match="outside the frozen scope"):
        v5.feature_index(feature_doc, mother, bundle, {make_symbol(2)})
    feature_doc["source_bindings"]["ACT091_COLD"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="source hashes"):
        v5.feature_index(feature_doc, mother, bundle, {code})



def test_missed_cohort_preserves_archive_observations_without_native_causes():
    cutoff = {"sha256": v5.CUTOFF_SHA256, "drive_id": v5.CUTOFF_ID}
    jys = {"sha256": v5.JYS_RAW_SHA256, "drive_id": v5.JYS_RAW_ID}
    observations = sorted(v5.ARCHIVE_OBSERVATIONS)
    rows = [{"symbol": make_symbol(i + 1), "reason_ref": f"drive:{v5.CUTOFF_ID}#/cutoff_rows/{i}",
             "native_mother_reason": v5.UNKNOWN_PRIOR_REASON, "archive_observation": observations[i % 3]}
            for i in range(14)]
    document = {"schema": "v5.85.cold.missed.v1", "D": v5.FEATURE_DATE, "scope": {"launch_count": 14},
                "source_bindings": {"cutoff": cutoff, "jys75": jys}, "rows": rows}
    misses = v5.missed_index(document)
    bundle, _, _ = frozen_inputs()
    probe = v5.build_probe(bundle, {make_symbol(1)}, {})
    diagnostic = v5.build_diagnostic(bundle, {make_symbol(1)}, {}, misses, probe)
    assert diagnostic["missed_status"] == "EXACT_14" and len(diagnostic["missed"]) == 14
    assert diagnostic["verified_native_prior_rejection_count"] == 0
    assert sum(row["in_native_active_cohort"] for row in diagnostic["missed"]) == 1
    rows[0]["native_mother_reason"] = "SPECULATIVE"
    with pytest.raises(ValueError, match="unverified native causes"):
        v5.missed_index(document)



def test_production_compile_rejects_self_pinned_and_copied_feature_provenance(monkeypatch):
    bundle, mother, adjustment = frozen_inputs()
    signed = b"frozen fixture only"
    signed_sha = v5.contract.content_sha(signed)
    monkeypatch.setattr(v5, "MORNING_SHA256", signed_sha)
    sources = {"selector": {"sha256": mother["sources"]["selector_sha256"]}}
    projection = {"schema": v5.FEATURES_SCHEMA, "D": v5.FEATURE_DATE, "mother_sha256": v5.MOTHER_SHA256,
                  "source_bindings": sources, "rows": [feature(1)]}
    raw = (json.dumps(projection, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    ref = {"sha256": v5.contract.content_sha(raw), "bytes": len(raw), "source_bindings": sources}
    with pytest.raises(ValueError, match="not the audited 12/02 pin"):
        v5.compile_signed_bundle(bundle, mother, 100, (signed, signed_sha), adjustment, projection, ref)
    with pytest.raises(ValueError, match="does not match its frozen bytes"):
        v5.compile_signed_bundle(bundle, mother, 100, (signed, signed_sha), adjustment, projection,
                                 {**ref, "sha256": v5.FEATURES_SHA256})
