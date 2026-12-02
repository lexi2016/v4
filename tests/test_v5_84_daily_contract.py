from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

import pytest

from ops import v5_80_daily_top200_audit_engine as engine
from ops import v5_84_daily_contract as contract


DAY = "2026-12-02"
GOOD_RULE = "NATIVE_FROZEN_RULE"
NESTED_PLACEHOLDER = {"source": "native", "details": {"status": "MISSING", "score": 0}}


def envelope(role, phase, rows, **fields):
    return {**contract.LOCKS, "schema": engine.INPUT_SCHEMA, "role": role, "phase": phase,
            "trade_date": DAY, "kind": "ACTUAL", "rows": rows,
            "source_binding": {"sha256": "a" * 64, "generation": role + "-generation"}, **fields}


def test_replay_survives_owned_cache_cleanup_and_checks_legacy_refs(tmp_path):
    codes = [{"symbol": f"{number:06d}.SZ"} for number in range(1, 1314)]
    mother = envelope("mother", "OVERNIGHT_MOTHER", codes[:200])
    documents = {
        "mother": mother,
        "final": envelope("final", "DAYTIME_FINAL", codes[:100], membership_frozen_after_premarket_rerank=True,
                          mother_source_binding=mother["source_binding"]),
        "top200": envelope("top200", "OFFICIAL_POST_CLOSE_TOP200",
                           [dict(stock, rank=rank, pct_chg=10, amount_yuan=50_000_000)
                            for rank, stock in enumerate(codes[:200], start=1)],
                           rank_basis=engine.RANK_BASIS, amount_unit="CNY_YUAN"),
        "master": {**contract.LOCKS, "schema": "v5.78.permanent.1313.master.v1", "trade_date": DAY,
                   "scope": 1313, "rows": codes},
        "taxonomy": {**contract.LOCKS, "trade_date": DAY, "rows": codes},
    }
    evidence = tmp_path / "persistent"
    cache = tmp_path / "cache"
    cache.mkdir()
    side_file = cache / "other-owner"
    side_file.write_bytes(b"preserve")
    with contract.generated_cache(cache, evidence) as directory:
        sources = {}
        for role, document in documents.items():
            path = directory / (role + ".json")
            path.write_bytes(contract.json_bytes(document))
            sources[role] = engine.read(path)
        calendar = tmp_path / "calendar.json"
        calendar.write_bytes(b"{}")
        audit_sources = {**sources, "calendar": engine.read(calendar)}
        args = Namespace(trade_date=DAY, allow_preopen_preview=False, allow_pending_close=False,
                         synthetic_replay=False, evidence_root=evidence, cache_root=cache)
        audit = engine.run(args, verified_sources=audit_sources, include_rolling=False)
        assert audit["source_files"]["calendar"] == engine.source_reference(audit_sources["calendar"])
        for role, source in sources.items():
            assert Path(audit["source_files"][role]["path"]).read_bytes() == Path(source.path).read_bytes()
        pins = {role: {"sha256": source.sha256} for role, source in sources.items()}
        for role in ("mother", "final", "top200"):
            pins[role]["generation"] = documents[role]["source_binding"]["generation"]
    assert not directory.exists()
    assert side_file.read_bytes() == b"preserve"
    assert engine.replay_verified_session(audit, pins)["quadrant_counts"] == audit["quadrant_counts"]
    legacy = {**audit, "source_files": {role: engine.source_reference(item) for role, item in sources.items()}}
    assert engine.replay_verified_session(legacy, pins, evidence)["status"] == "ACTUAL_COMPLETE"
    final_archive = Path(audit["source_files"]["final"]["path"])
    final_archive.write_bytes(final_archive.read_bytes() + b"\n")
    with pytest.raises(engine.SourceError, match="checksum mismatch"):
        engine.replay_verified_session(audit, pins)
    with pytest.raises(ValueError, match="physically disjoint"):
        contract.checked_evidence_root(cache / "durable", cache)


def test_short_pools_require_explicit_source_bound_hard_veto():
    stock = [{"symbol": "000001.SZ"}]
    for role, phase, target in (("mother", "OVERNIGHT_MOTHER", 200), ("final", "DAYTIME_FINAL", 100),
                                ("rerank", "PREOPEN_FINAL100", 100)):
        short = {"missing_seats": target - 1, "reason_type": "HARD_VETO",
                 "rule_code": "HARD_RISK", "reason_ref": "#/shortfall/evidence",
                 "evidence": {"source": "native risk register", "reason": "Verified registration veto"}}
        data = envelope(role, phase, stock, status="PARTIAL", shortfall=short)
        assert list(engine.pool(data, role, DAY)) == ["000001.SZ"]
        for bad in (None, {**short, "reason_ref": " "}, {**short, "missing_seats": target},
                    {**short, "reason_type": "SOFT_WARNING"}, {**short, "rule_code": "unKnoWn"},
                    {**short, "rule_code": "Cannot_Confirm"}, {**short, "reason_ref": "MISSING"},
                    {**short, "reason_ref": "arbitrary-statement"},
                    {**short, "evidence": {"source": "native", "reason": "missing"}},
                    {**short, "evidence": NESTED_PLACEHOLDER}):
            with pytest.raises(ValueError, match="PARTIAL HARD_VETO"):
                engine.pool({**data, "shortfall": bad}, role, DAY)
        with pytest.raises(ValueError, match="PARTIAL HARD_VETO"):
            engine.pool({**data, "status": "READY"}, role, DAY)
        with pytest.raises(engine.SourceError, match="duplicate"):
            engine.pool({**data, "rows": stock * 2}, role, DAY)
        with pytest.raises(ValueError, match="above its"):
            contract.seat_status(data, target + 1, target, role)


def test_morning_provenance_unknown_is_separate_from_membership():
    kept, recorded, missing, invalid = "000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ"
    all_symbols = {kept, recorded, missing, invalid}
    stage = contract.MORNING_STAGE
    sha = "b" * 64
    gap = "sha256:" + sha
    entries = [{"symbol": recorded, "stage": stage, "outcome": "CUT", "rule_code": GOOD_RULE,
                "reason_ref": "#/exclusions/0/evidence", "evidence": {"source": "native", "score": 8.5}},
               {"symbol": invalid, "stage": stage, "outcome": "CUT", "rule_code": GOOD_RULE,
                "reason_ref": "arbitrary", "evidence": {"source": "native", "score": 8.5}}]
    audit = contract.rejection_evidence(all_symbols, {kept}, entries, stage, {"exclusions": entries}, sha)
    assert audit["status"] == "UNKNOWN"
    assert (audit["confirmed"], audit["unknown"], audit["retained_unknown"]) == (1, 2, 1)
    for unknown in audit["decisions"][1:] + audit["retained_decisions"]:
        assert unknown["status"] == unknown["rule_code"] == "UNKNOWN"
        assert unknown["reason_ref"] == gap
        assert unknown["native_reasons"] == []
    with pytest.raises(ValueError, match="rejection outside eliminated cohort"):
        contract.rejection_evidence(all_symbols, {kept}, [dict(entries[0], symbol=kept)], stage, {}, sha)
    for rule in ("MISSING", "Cannot_Confirm", "excluDe_formula_missing", "unknown"):
        marked = dict(entries[0], rule_code=rule)
        audit = contract.rejection_evidence(all_symbols, {kept}, [marked], stage, {"exclusions": [marked]}, sha)
        assert audit["confirmed"] == 0 and audit["unknown"] == 3
    no_mapping = dict(entries[0], rule_code="MISSING_US_MAPPING",
                      evidence={"source": "native_us_alignment", "mapped": False})
    audit = contract.rejection_evidence(all_symbols, {kept}, [no_mapping], stage, {"exclusions": [no_mapping]}, sha)
    assert audit["decisions"][0]["rule_code"] == "MISSING_US_MAPPING" and audit["confirmed"] == 1
    nested = dict(entries[0], evidence=NESTED_PLACEHOLDER)
    audit = contract.rejection_evidence(all_symbols, {kept}, [nested], stage, {"exclusions": [nested]}, sha)
    assert audit["confirmed"] == 0 and audit["unknown"] == 3
    assert contract.recorded_evidence({"source": "native", "detail": [{"checked": False}]})
    assert contract.recorded_evidence({"source": "native", "detail": {"score": 0}})
    assert not contract.recorded_evidence({"source": "native", "detail": [{"status": "MISSING"}]})
    moved = dict(entries[0], symbol=missing)
    audit = contract.rejection_evidence(all_symbols, {kept}, [moved], stage, {"exclusions": [entries[0]]}, sha)
    assert audit["confirmed"] == 0 and audit["unknown"] == 3
    external = dict(entries[0], reason_ref=f"drive:{contract.LEGACY_DAYTIME_DRIVE_ID}#omission_review/{recorded}")
    legacy_source = {"exclusions": [external], "source_binding": {"drive_id": contract.LEGACY_DAYTIME_DRIVE_ID}}
    assert contract.rejection_evidence(all_symbols, {kept}, [external], stage, legacy_source, sha)["confirmed"] == 0
    assert contract.rejection_evidence(all_symbols, {kept}, [external], stage, legacy_source,
                                       contract.LEGACY_MORNING_SHA256)["confirmed"] == 1


def test_native_full_a_audit_validates_refs_and_isolates_missing():
    selected = [f"{number:06d}.SZ" for number in range(1, 201)]
    rejected, missing, no_formula = "000201.SZ", "000202.SZ", "000203.SZ"
    decisions = {}
    stocks = []
    for code in selected + [rejected, missing, no_formula]:
        rule, status = {
            rejected: ("EXCLUDE_CAPACITY", "EXCLUDED"), missing: ("MISSING", "MISSING"),
            no_formula: ("EXCLUDE_FORMULA_MISSING", "EXCLUDED"),
        }.get(code, ("IN_CORE_8", "SELECTED"))
        ref = f"#/decisions/{code}/evidence"
        decisions[code] = {"status": status, "rule_code": rule, "reason_ref": ref,
                           "evidence": {"source": "frozen-native", "score": 10}}
        if status == "SELECTED":
            stocks.append({"ts_code": code, "rule_code": rule, "reason_ref": ref})
    mother = {**contract.LOCKS, "stocks": stocks, "decisions": decisions, "total_count": 200,
              "rules": {item["rule_code"]: {} for item in decisions.values()},
              "sources_health": {"scope_total": 203, "active_liquid_after_known_risk": 201}}
    audit = contract.full_a_decision_audit(mother)
    assert audit["active_status"] == "COMPLETE"
    assert audit["counts"] == {"SELECTED": 200, "ACTIVE_CAPACITY_REJECTION": 1, "UNKNOWN": 2}
    legitimate = decisions[rejected]["evidence"]
    decisions[rejected]["evidence"] = NESTED_PLACEHOLDER
    assert contract.full_a_decision_audit(mother)["active_status"] == "UNKNOWN"
    decisions[rejected]["evidence"] = legitimate
    decisions[rejected]["reason_ref"] = "#/wrong"
    audit = contract.full_a_decision_audit(mother)
    assert audit["active_status"] == "UNKNOWN"
    assert audit["active_unknown"] == 1
    assert audit["counts"] == {"SELECTED": 200, "UNKNOWN": 3}
    bad_selected = selected[0]
    decisions[bad_selected].update(rule_code="MISSING", evidence={"source": "native", "status": "MISSING"})
    stocks[0]["rule_code"] = "MISSING"
    with pytest.raises(ValueError, match="Selected native reason cannot be resolved"):
        contract.full_a_decision_audit(mother)


def test_rule_fingerprint_ignores_daily_fields_and_binds_signed_header(tmp_path):
    mother = {**contract.LOCKS,
              "rules": {"MISSING": {"description": "目标缺 12/02 接受报价，禁止用旧日补位"}},
              "selection_contract": {key: ["a"] for key in contract.OVERNIGHT_RULE_FIELDS}}
    raw = contract.json_bytes(contract.canonical_rule_contract(mother))
    rule_sha = contract.content_sha(raw)
    tomorrow = deepcopy(mother)
    tomorrow["selection_contract"]["reflow_seats"] = 24
    tomorrow["rules"]["MISSING"]["description"] = "目标缺 12/03 接受报价，禁止用旧日补位"
    assert contract.json_bytes(contract.canonical_rule_contract(tomorrow)) == raw
    tomorrow["selection_contract"]["technical_thresholds"] = ["changed"]
    assert contract.json_bytes(contract.canonical_rule_contract(tomorrow)) != raw
    bundle = {"header": {**contract.LOCKS, "bundle_id": "artifact-01"}, "stocks": []}
    adjustment = {"ref": "v4:producer#/adjustment_snapshot", "sha256": "c" * 64}
    bound = contract.bind_daily_header(bundle, raw, rule_sha, adjustment)
    assert bound["header"]["rule_sha256"] == rule_sha
    assert bound["header"]["adjustment_ref"] == adjustment
    assert bound["header"]["sop_version"] == "V1.3"
    assert bundle["header"].get("rule_sha256") is None
    with pytest.raises(ValueError, match="rule contract SHA-256 mismatch"):
        contract.bind_daily_header(bundle, raw, "d" * 64, adjustment)
    native = tmp_path / "morning_native_rules.json"
    with pytest.raises(FileNotFoundError):
        contract.read_native_morning_rule(native, "e" * 64)
    native.write_bytes(b"frozen native morning rules")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        contract.canonical_rule_contract(mother, contract.read_native_morning_rule(native, "e" * 64))
    with pytest.raises(ValueError, match="requires exact bytes and a pin"):
        contract.canonical_rule_contract(mother, {"ref": "fake", "sha256": "e" * 64})
    native_sha = contract.content_sha(native.read_bytes())
    rules = contract.canonical_rule_contract(mother, contract.read_native_morning_rule(native, native_sha))
    assert rules["morning"]["source_binding"]["sha256"] == native_sha


def test_ledger_is_idempotent_and_does_not_rewrite_frozen_candidate(tmp_path):
    initial = contract.upsert_ledger(tmp_path)
    assert initial["candidates"] == 0
    assert initial == contract.upsert_ledger(tmp_path)
    candidate = {"candidate_version": "v-next", "baseline_version": "v-before",
                 "frozen_at": "2026-12-02T22:35:00+08:00", "first_valid_observation_date": "2026-12-03",
                 "replaces": "existing-rule", "rollback_version": "v-before"}
    pair = {"trade_date": "2026-12-03", "added_symbol": "000001.SZ", "displaced_symbol": "600002.SH",
            "rule_code": GOOD_RULE, "reason_ref": "source#/rules/1"}
    receipt = contract.upsert_ledger(tmp_path, candidate, [pair])
    assert receipt == contract.upsert_ledger(tmp_path, candidate, [pair])
    assert receipt["candidates"] == 1
    with pytest.raises(ValueError, match="cannot be rewritten"):
        contract.upsert_ledger(tmp_path, {**candidate, "replaces": "different"})
    with pytest.raises(ValueError, match="counted more than once"):
        contract.upsert_ledger(tmp_path, candidate, [{**pair, "added_symbol": "000003.SZ"}])
    assert contract.upsert_ledger(tmp_path) == receipt
    new_candidates = [{**candidate, "candidate_version": f"next-{index}"} for index in range(8)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda item: contract.upsert_ledger(tmp_path, item), new_candidates))
    assert contract.upsert_ledger(tmp_path)["candidates"] == 9
