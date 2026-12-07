"""Bounded synthetic source/window/typed proof/tuple checks; no live writes."""
import copy
import importlib.util
from datetime import datetime
import json
from pathlib import Path
import urllib.error
from zoneinfo import ZoneInfo

import pytest

from ops import research_panel_daily_source as source
from ops import research_panel_qfq as qfq
from ops import research_panel_factor_cache as fc
from ops import research_panel_adjustment_inputs as adjustment
from test_a_share_daily_zip_source import packet, ref, TARGET
from test_factor_cache_carry_forward import case, CODES, put, detector, row


def moment(text):
    return datetime.strptime(text, "%Y%m%d%H%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))


def test_source_one_download_then_immutable_verified_reuse(tmp_path):
    calls = []
    def fetch():
        calls.append("dated URL fetch")
        return packet()
    first = source.acquire_daily_input(TARGET, tmp_path, fetch=fetch, now=moment("202610291540"))
    again = source.acquire_daily_input(TARGET, tmp_path, fetch=lambda: pytest.fail("duplicate download"), now=moment("202610291545"))
    assert first == again and len(calls) == 1
    descriptor = json.loads(Path(first["path"]).read_text())
    assert descriptor["previous_session"] == "20261028"
    Path(descriptor["package"]["path"]).write_bytes(b"drift")
    with pytest.raises(ValueError, match="SHA_MISMATCH"):
        source.acquire_daily_input(TARGET, tmp_path, fetch=lambda: pytest.fail("bad cache must stop"), now=moment("202610291615"))


@pytest.mark.parametrize("when", ["202610291539", "202610281610"])
def test_source_wait_window_does_not_fetch_or_publish(tmp_path, when):
    with pytest.raises(fc.QfqGateError, match="WAIT_WINDOW"):
        source.acquire_daily_input(TARGET, tmp_path, fetch=lambda: pytest.fail("early fetch"), now=moment(when))
    assert not list(tmp_path.iterdir())


def test_source_unready_bounded_attempts_preserve_failure(tmp_path):
    calls, sleeps = [], []
    def unready():
        calls.append(1)
        raise urllib.error.HTTPError("official", 404, "not yet published", {}, None)
    with pytest.raises(fc.QfqGateError, match="SOURCE_NOT_READY"):
        source.acquire_daily_input(TARGET, tmp_path, fetch=unready, now=moment("202610291610"), sleep=sleeps.append)
    assert len(calls) == 2 and sleeps == [2]
    assert not list(tmp_path.rglob("input.json"))
    assert json.loads(next(tmp_path.rglob("WAIT.json")).read_text())["status"] == "SOURCE_NOT_READY"


def test_bad_source_is_not_published_or_retried_as_tcp(tmp_path):
    with pytest.raises(Exception):
        source.acquire_daily_input(TARGET, tmp_path, fetch=lambda: b"bad ZIP", now=moment("202610291610"))
    assert not list(tmp_path.rglob("input.json"))


def typed_snapshot(case):
    root, cfg = case
    cfg["prequery_sync_ref"] = put(root / "sync.json", dict(target_date=TARGET, target_keys=[dict(symbol="000001", market=0)],
        symbol_reconciliation=[], RESEARCH_ONLY=True, production_allowed=False, buy_gate_updated=False, orders_sent=False))
    cfgref = put(root / "cfg.json", cfg)
    proof = fc.collect_research_metadata(CODES, cache_root=root / "cache", target=TARGET, config_ref=cfgref,
        client_factory=lambda: pytest.fail("unexpected provider"))
    symbols = {c: dict(source_method=fc.RESEARCH_CARRY_LABEL, events=[], event_coverage_complete=True,
        history_start_date=20260101, raw_files=[put(root / (c + ".raw.json"), {"original": True})], publish_roles=["selector", "backtest"]) for c in CODES}
    sources = [x["original_provider_response"] for x in proof["symbols"].values()] + [cfgref]
    value = dict(schema=source.RESEARCH_SCHEMA, label=fc.RESEARCH_CARRY_LABEL, asof_date=TARGET, coverage_end_date=TARGET,
        price_basis="QFQ_ASOF", volume_basis="QFQ_EVENT_VOLUME", amount_basis="RAW_TURNOVER", convention="original unchanged math",
        revision="bound synthetic", observed_at="2026-10-29T10:00:00+00:00", research_factor_receipts=proof,
        research_cache_configuration=cfgref, symbols=symbols, source_files=sources,
        provider_revision_coverage="CANNOT_CONFIRM", historical_PIT=False,
        RESEARCH_ONLY=True, production_allowed=False, buy_gate_updated=False, orders_sent=False)
    return root, value


def test_admitted_issuer_cash_remains_exact_in_next_day_carry(case, monkeypatch):
    root, config = case
    code = CODES[0]
    target = 20261030
    config["current_detector"] = detector(root / "d29_cash", TARGET, [row(), row(date=TARGET, value=0.5)], monkeypatch)
    prior_config = put(root / "cash_config.json", config)
    origin = json.loads(Path(config["previous_metadata"]["path"]).read_bytes())["symbols"][code]
    notice = put(root / "official_cash_notice.json", {"issuer": code, "fixture": True})
    scope = put(root / "admitted_cash_scope.json", dict(schema="a_qfq_offline_research_scope_v1",
        target_date=TARGET, prior_date=20261028, refresh_codes=[code], **qfq.FLAGS,
        cash_dividends={code: dict(cash_per_10="0.50", ex_date=TARGET, notice=notice)}))
    event = dict(ex_date=TARGET, a=1.0, b=-0.05, volume_a=1.0)
    ids = json.loads(Path(config["current_identities"]["path"]).read_bytes())
    previous = dict(schema=fc.RESEARCH_CARRY_SCHEMA, status="READY_RESEARCH_CACHE", asof_date=TARGET,
        configuration=prior_config, detector_binding=fc.canonical_sha(config["current_detector"]), offline_scope=scope,
        symbols={code: dict(schema=fc.RESEARCH_CARRY_SCHEMA, status="RESEARCH_OFFICIAL_TDX_CASH_APPEND",
            ts_code=code, target_date=TARGET, offline_scope=scope, official_cash_notice=notice, official_cash_event=event,
            configuration=prior_config, prior_valid_through=20261028, provider_queried_for_this_record=False,
            historical_PIT=False, provider_revision_coverage="CANNOT_CONFIRM", identity_binding=ids["symbols"][code],
            original_provider_receipt=origin, original_provider_response=origin["response"],
            original_capture_date=origin["capture_date"], original_asof_date=origin["asof_date"],
            original_queried_at=origin["queried_at"],
            verification=dict(current_detector_binding=fc.canonical_sha(config["current_detector"])))})
    config.update(target_date=target, previous_metadata=put(root / "admitted_cash_parent.json", previous),
                  previous_identities=config["current_identities"], prior_detector=config["current_detector"],
                  current_detector=detector(root / "d30_cash", target, [row(), row(date=TARGET, value=0.5)], monkeypatch),
                  current_identities=put(root / "ids30.json", dict(ids, asof_date=target)))
    config_ref = put(root / "d30_config.json", config)
    plan = fc.research_cache_plan([code], target=target, config_ref=config_ref)
    receipt = plan["symbols"][code]["receipt"]
    assert receipt["original_provider_response"] == origin["response"]
    assert receipt["historical_official_cash"]["event"] == event
    assert fc.research_carry_events(receipt, code, target, 20260101, plan=plan)[0] == [event]
    Path(notice["path"]).write_bytes(b"notice hash drift")
    rejected = fc.research_cache_plan([code], target=target, config_ref=config_ref)
    assert rejected["symbols"][code] == dict(route="REFRESH_REQUIRED", reasons=["PRIOR_OFFICIAL_CASH_EVIDENCE_INVALID"])


def test_typed_consumer_keeps_old_observation_and_freshness_separate(case):
    root, value = typed_snapshot(case)
    path = root / "snapshot.json"
    path.write_text(json.dumps(value))
    accepted = qfq.load_snapshot(path, TARGET)
    assert qfq.factor_cache_identity(root, TARGET, accepted) == qfq._research_cache_semantics(value, TARGET)
    for row in accepted["research_factor_receipts"]["symbols"].values():
        assert row["original_capture_date"] == 20261028 and row["target_date"] == TARGET
        assert row["provider_queried_for_this_record"] is False


def test_ordinary_qfq_owner_isolates_factor_and_no_trade_and_retries(case, monkeypatch):
    root, cfg = case
    good, gap, no_trade = CODES
    tdx, output = root / "tdx", root / "output"
    days = {code: put(tdx / (code + ".day"), {"code": code}) for code in CODES}
    census = [dict(symbol=code[:6], market={"SH": 1, "SZ": 0}[code[-2:]], path=days[code]["path"],
                   source_sha256_after=days[code]["sha256"], classification="QUARANTINED" if code == no_trade else "ACCEPTED",
                   quarantine=code == no_trade, target_date_ready=code != no_trade,
                   reason_code="TARGET_DATE_MISSING" if code == no_trade else None,
                   last_date_after=TARGET if code != no_trade else 20261028) for code in CODES]
    from ops._a_share_daily_sync_parts.official_daily_package import OfficialDailyPackage
    def exact_codes(prefix, cod, md):
        if prefix == "sh":
            cod[:6] = good[:6].encode()
        if prefix == "sz":
            cod[:6] = gap[:6].encode()
        return cod, md
    official_ref = source.acquire_daily_input(TARGET, root / "official", fetch=lambda: packet(tweak=exact_codes),
                                               now=moment("202610291545"))
    official = OfficialDailyPackage(official_ref, TARGET)
    for row in census:
        if row["classification"] == "ACCEPTED":
            row.update(source_kind="TDX_OFFICIAL_G4DAY", source_lineage=official.lineage(row["market"], row["symbol"]))
    sync = dict(target_date=str(TARGET), dry_run=False, official_daily_source=dict(
                source_kind="TDX_OFFICIAL_G4DAY", package=official.package_ref, input_ref=official.input_ref,
                previous_session=official.previous, members=official.summary["members"]),
                target_keys=[dict(symbol=row["symbol"], market=row["market"]) for row in census],
                symbol_reconciliation=census, accepted_target_date_file_count=2, **qfq.FLAGS)
    put(root / "receipts/a_sync_authority" / str(TARGET) / "summary.json", sync)
    cfg["prequery_sync_ref"] = put(root / "frozen_sync.json", sync)
    complete_config = put(root / "configuration_complete.json", cfg)
    changed = json.loads(Path(cfg["current_identities"]["path"]).read_bytes())
    changed["symbols"][gap]["lifecycle"] = "UNVERIFIED_IDENTITY"
    cfg["current_identities"] = put(root / "changed_identities.json", changed)
    incomplete_config = put(root / "configuration_incomplete.json", cfg)
    monkeypatch.setattr(fc, "_collect_metadata_owned", lambda *args, **kwargs: pytest.fail("Futu provider dispatch"))
    def raw_bindings(*args, **kwargs):
        kwargs["_observed_ends"].update({good: TARGET, gap: TARGET, no_trade: 20261028})
        return {code: dict(history_start_date=20260101, compute_start_date=20260101, raw_files=[days[code]],
                          publish_roles=["selector", "backtest"]) for code in CODES}
    monkeypatch.setattr(adjustment, "raw_bindings", raw_bindings)

    def prepare(config):
        return adjustment.prepare_snapshot(tdx_root=tdx, data_root=output, target=TARGET, driver=None,
            required_start=dict.fromkeys(CODES, 20260101), research_cache_config_ref=config, daily_symbol_isolation=True)

    with monkeypatch.context() as missing_package:
        missing_package.setattr(adjustment, "_official_admission_inputs", lambda *args: None)
        with pytest.raises(fc.QfqGateError, match="DAILY_OFFICIAL_INPUT_UNBOUND"):
            prepare(incomplete_config)
    qualified = prepare(incomplete_config)
    assert qfq.load_snapshot(qfq.input_path(output), TARGET) == qualified
    metadata = qualified["research_factor_receipts"]
    assert metadata["no_provider_refresh"] is True and metadata["provider_call_count"] == 0
    assert metadata["symbols"][gap]["status"] == fc.NO_APPROVED_FACTOR_SOURCE
    assert metadata["symbols"][gap]["refresh_reasons"] == ["IDENTITY_CHANGED_OR_MISSING"]
    assert qualified["accepted_target_date_floor"] == 1
    assert qualified["daily_symbol_coverage"]["accepted_target_codes"] == [good]
    assert set(qualified["symbols"]) == {good}
    assert qualified["quarantine_symbols"][gap]["accepted_raw"] == days[gap]
    assert qualified["quarantine_symbols"][gap]["factor_evidence"] == metadata["symbols"][gap]
    assert qualified["quarantine_symbols"][no_trade]["original_status"]["reason_code"] == "TARGET_DATE_MISSING"
    qfq.verify_daily_target_symbols(qualified, {good}, "selector")
    with pytest.raises(fc.QfqGateError, match="DAILY_SYMBOL_PUBLISHED_CENSUS_DRIFT"):
        qfq.verify_daily_target_symbols(qualified, {gap}, "backtest")
    assert qfq.refresh_due(output, TARGET) is False
    assert qfq.daily_factor_retry_due(qfq.input_path(output), TARGET) is True

    for forged in ("FUTU_GET_REHAB_RETURN_-1:permission denied", "FUTU_GET_REHAB_RETURN_-1:rate limit", "IMMUTABLE_FACTOR_RESPONSE_CONFLICT:response"):
        candidate = copy.deepcopy(qualified)
        candidate["quarantine_symbols"][gap]["factor_evidence"] = {"status": "ERROR", "error": forged}
        candidate["research_factor_receipts"]["symbols"][gap] = candidate["quarantine_symbols"][gap]["factor_evidence"]
        path = Path(put(root / "forged.json", candidate)["path"])
        with pytest.raises(fc.QfqGateError, match="DAILY_SYMBOL_FACTOR_PROOF_INVALID"):
            qfq.load_snapshot(path, TARGET)
    assert prepare(incomplete_config) == qualified

    repaired = prepare(complete_config)
    assert qfq.load_snapshot(qfq.input_path(output), TARGET) == repaired
    assert qfq.daily_factor_retry_due(qfq.input_path(output), TARGET) is False
    assert set(repaired["symbols"]) == {good, gap}
    assert set(repaired["quarantine_symbols"]) == {no_trade}
    qfq.verify_daily_target_symbols(repaired, {good, gap}, "backtest")


def test_no_provider_daily_builder_requires_bound_plan_before_collection(tmp_path, monkeypatch):
    monkeypatch.setattr(adjustment, "collect_metadata", lambda *args, **kwargs: pytest.fail("Futu provider dispatch"))
    with pytest.raises(fc.QfqGateError, match="DAILY_NO_PROVIDER_REQUIRES_BOUND_SOURCE_PLAN"):
        adjustment.prepare_snapshot(tdx_root=tmp_path, data_root=tmp_path, target=TARGET, driver=None,
                                    daily_symbol_isolation=True)


def test_release_gate_uses_reviewed_daily_successor_and_preserves_initial_oracle(tmp_path, monkeypatch):
    adapter = Path(qfq.__file__)
    inputs = adapter.with_name("research_panel_adjustment_inputs.py")
    delta = adapter.with_name("research_panel_delta.py")
    original = tmp_path / "accepted_research_panel_qfq.py"
    original.write_bytes(adapter.read_bytes() + b"\n# Older reviewed packaging.\n")
    sources = {key: dict(path=str(path), sha256=qfq.sha(path)) for key, path in
               {"adapter_sha256": adapter, "input_adapter_sha256": inputs, "delta_owner_sha256": delta,
                "factor_cache_sha256": adapter.with_name("research_panel_factor_cache.py")}.items()}
    old = {key: "a" * 64 for key in qfq._GENERATION_TUPLE_KEYS} | {"adapter_sha256": qfq.sha(original)}
    binding = old | {key: sources[key]["sha256"] for key in ("adapter_sha256", "input_adapter_sha256", "factor_cache_sha256")}
    snapshot = {"daily_symbol_coverage": {"schema": qfq.DAILY_SYMBOL_COVERAGE, "target_date": TARGET}}
    identity = binding | {"delta_owner_sha256": sources["delta_owner_sha256"]["sha256"],
                          "input_sha256": qfq.canonical_sha(snapshot)}
    contract = dict(asof_date=TARGET, input_sha256=identity["input_sha256"],
                    adjustment_snapshot=put(tmp_path / "snapshot.json", snapshot))
    monkeypatch.setattr(qfq, "panel_contract", lambda path: contract)
    oracle = put(tmp_path / "initial.json", dict(status="PASS_FUTU_DISPLAY_ORACLE", asof_date=20261028, code_binding=old))
    proof = dict(schema="qfq_daily_symbol_isolation_equivalence.v1", status="PASS_INPUT_EVENT_VOLUME_EQUIVALENCE",
                 code_binding=binding, baseline_code_binding=old, reviewer_id="independent", author_id="writer", provider_calls=0,
                 assertions=dict.fromkeys(("events_parity", "volume_math_parity", "original_provider_dates_preserved",
                     "source_and_code_pins_verified", "exact_accepted_census_and_gap_ledger_verified"), True),
                 baseline_adapter=dict(path=str(original), sha256=qfq.sha(original)), candidate_sources=sources, **qfq.FLAGS)
    accepted = dict(status="PASS", reviewer_id="historical reviewer", code_binding=old, convention="existing",
                    initial_oracle_receipt=oracle, initial_asof_date=20261028,
                    approved_daily_symbol_isolation=dict(status="PASS", reviewer_id="independent", code_binding=binding,
                        baseline_code_binding=old, equivalence_receipt=put(tmp_path / "review.json", proof)))

    def verify():
        pinned = put(tmp_path / "acceptance.json", accepted)
        monkeypatch.setenv("V4_QFQ_CONVENTION_ACCEPTANCE_PATH", pinned["path"])
        monkeypatch.setenv("V4_QFQ_CONVENTION_ACCEPTANCE_SHA256", pinned["sha256"])
        qfq.verify_release_gate(tmp_path, tmp_path / "selector", identity, TARGET, "existing")

    verify()
    proof["author_id"] = proof["reviewer_id"]
    accepted["approved_daily_symbol_isolation"]["equivalence_receipt"] = put(tmp_path / "review.json", proof)
    with pytest.raises(fc.QfqGateError, match="CONVENTION_NOT_ACCEPTED"):
        verify()
    proof["author_id"] = "writer"
    accepted["approved_daily_symbol_isolation"]["equivalence_receipt"] = put(tmp_path / "review.json", proof)
    accepted["initial_oracle_receipt"] = put(tmp_path / "bad_initial.json", dict(status="PENDING"))
    with pytest.raises(fc.QfqGateError, match="CONVENTION_NOT_ACCEPTED"):
        verify()


@pytest.mark.parametrize("corruption", ["label", "target", "detector", "provider_latest", "receipt", "mixed_schema"])
def test_typed_consumer_rejects_missing_or_mixed_proof(case, corruption):
    root, value = typed_snapshot(case)
    if corruption == "label": value["label"] = "OK"
    if corruption == "target": value["research_factor_receipts"]["asof_date"] = 20261028
    if corruption == "detector": value["research_factor_receipts"]["detector_binding"] = "0" * 64
    if corruption == "provider_latest": value["provider_revision_coverage"] = "COMPLETE"
    if corruption == "receipt": value["research_factor_receipts"]["symbols"][CODES[0]]["provider_queried_for_this_record"] = True
    if corruption == "mixed_schema": value["schema"] = "a_share_qfq_adjustment_input_v1"
    if corruption == "mixed_schema":
        # Old same-day schema cannot silently accept a typed carry snapshot.
        value.pop("research_cache_configuration")
        with pytest.raises(fc.QfqGateError):
            qfq._research_cache_semantics(value, TARGET)
    else:
        with pytest.raises((fc.QfqGateError, KeyError)):
            qfq._research_cache_semantics(value, TARGET)


def test_complete_current_tuple_and_exact_old_tuple_only(tmp_path, monkeypatch):
    old = json.loads((Path(qfq.__file__).resolve().parents[1] / "contracts/a_share_generation_compatibility.json").read_text())["accepted_old_generations"][0]
    refs = []
    for name, expected in [("driver", qfq.DRIVER_SHA), ("formula", qfq.FORMULA_SHA), ("fields", old["module_tuple"]["field_contract_sha256"])]:
        refs.append(dict(path=str(tmp_path / name), sha256=expected))
    # Test tuple matching independently from the separately tested file hash
    # and release-inventory admission; no data artifact is read here.
    monkeypatch.setattr(qfq, "_source", lambda x, **kw: Path(x["path"]))
    monkeypatch.setattr(qfq, "_release_tuple_bound", lambda: True)
    snapshot = tmp_path / "snapshot.json";snapshot.write_text("{}")
    (tmp_path / "qfq_readiness.json").write_text(json.dumps(dict(code_refs=refs)))
    current = dict(driver_sha256=qfq.DRIVER_SHA, formula_sha256=qfq.FORMULA_SHA,
        adapter_sha256=qfq.sha(Path(qfq.__file__)), input_adapter_sha256=qfq.sha(Path(qfq.__file__).with_name("research_panel_adjustment_inputs.py")),
        factor_cache_sha256=qfq.sha(Path(qfq.__file__).with_name("research_panel_factor_cache.py")),
        tdx_adapter_sha256=qfq.sha(Path(qfq.__file__).with_name("research_panel_tdx_adjustment_inputs.py")),
        user_formula_sha256=qfq.USER_FORMULA_SHA, field_contract_sha256=refs[2]["sha256"])
    assert qfq._generation_tuple_compatible(current, snapshot)
    old = json.loads((Path(qfq.__file__).resolve().parents[1] / "contracts/a_share_generation_compatibility.json").read_text())["accepted_old_generations"][0]
    old_contract = dict(old["module_tuple"], generation_id=old["generation_id"], asof_date=old["target"], input_sha256=old["input_sha256"])
    monkeypatch.setattr(qfq, "sha", lambda p: old["snapshot_sha256"] if p == snapshot else "candidate module")
    assert qfq._generation_tuple_compatible(old_contract, snapshot)
    for key in qfq._GENERATION_TUPLE_KEYS:
        mixed = dict(old_contract, **{key: "candidate module"})
        assert not qfq._generation_tuple_compatible(mixed, snapshot)
    assert not qfq._generation_tuple_compatible(dict(old_contract, generation_id="another"), snapshot)


@pytest.mark.parametrize("consumer", ["Main", "API"])
def test_convention_old_primary_and_one_independent_exact_successor(tmp_path, consumer):
    if consumer == "Main":
        module = qfq
    else:
        import os
        path = Path(os.environ["A_DAILY_API_CANDIDATE_SOURCE"])
        spec = importlib.util.spec_from_file_location("sop_api_convention_under_test", path)
        module = importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    old = {k: "old-" + k for k in qfq._GENERATION_TUPLE_KEYS}
    new = {k: "new-" + k for k in qfq._GENERATION_TUPLE_KEYS}
    accepted = dict(code_binding=old)
    assert module._convention_tuple_accepted(accepted, old)
    assert not module._convention_tuple_accepted(accepted, new)
    proof = dict(status="PASS_INPUT_EVENT_VOLUME_EQUIVALENCE", code_binding=new, baseline_code_binding=old,
        assertions={k: True for k in ("events_parity", "volume_math_parity", "original_provider_dates_preserved", "source_and_code_pins_verified")},
        RESEARCH_ONLY=True, production_allowed=False, buy_gate_updated=False, orders_sent=False)
    receipt = put(tmp_path / "proof.json", proof)
    accepted.update(tuple_compatibility_schema="qfq_exact_two_tuple_acceptance.v1", approved_tuple_entries=[
        dict(code_binding=new, status="PASS", reviewer_id="independent reviewer", equivalence_receipt=receipt)])
    assert module._convention_tuple_accepted(accepted, old)
    assert module._convention_tuple_accepted(accepted, new)
    for key in qfq._GENERATION_TUPLE_KEYS:
        assert not module._convention_tuple_accepted(accepted, dict(new, **{key: old[key]}))
    assert not module._convention_tuple_accepted(accepted, {k: v for k, v in new.items() if k != "factor_cache_sha256"})
    pending = copy.deepcopy(accepted);pending["approved_tuple_entries"][0]["status"] = "PENDING"
    assert not module._convention_tuple_accepted(pending, new)
    expanded = copy.deepcopy(accepted);expanded["approved_tuple_entries"] *= 2
    assert not module._convention_tuple_accepted(expanded, new)
    Path(receipt["path"]).write_text("{}")
    with pytest.raises(Exception):
        module._convention_tuple_accepted(accepted, new)


def test_process_task_returns_quarantine_to_parent_and_has_no_shared_state(tmp_path, monkeypatch):
    monkeypatch.setattr(qfq, "_symbol_checkpoint", lambda *a: (_ for _ in ()).throw(fc.QfqGateError("bound raw quarantine")))
    assert qfq._symbol_process_task((CODES[0], {}, TARGET, {}, str(tmp_path), {})) == (CODES[0], None, "bound raw quarantine")
    monkeypatch.setattr(qfq, "_symbol_checkpoint", lambda *a: (CODES[0], tmp_path / "single.parquet"))
    assert qfq._symbol_process_task((CODES[0], {}, TARGET, {}, str(tmp_path), {})) == (CODES[0], str(tmp_path / "single.parquet"), None)
