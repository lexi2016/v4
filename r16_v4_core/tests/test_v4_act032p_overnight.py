from datetime import timedelta
from hashlib import sha256
import json

import pytest

from test_v4_act032f_default_and_d1 import DAY as TARGET, PRIOR, binding
from test_v4_act032p_d1_chain import RELEASE, admit_d1, at, config, stage_d1, stage_drop
from test_v4_act032p_final_api_compat import _daily_archive
from test_v4_act032p_session_calendar import pinned_calendar

from v4_core.contracts.research_day import (
    HOURLY_REF_FIELDS, PASS_SIGNAL, TRANSFER_PASS_SIGNAL, TRANSFER_WORKFLOW, WORKFLOW, bound_daily_archive,
)
from v4_core.contracts.workflows import SAFE
from v4_core.contracts.workbench import CONTEXT_ROLE, CONTEXT_SLOT, KIND
from v4_core.publication_index import _native_research
from v4_core.runner.live_research_owner import canonical
from v4_core.runner.native_capture import REAL_CAPTURE
from v4_core.runner.native_market_context import _asia_quote
from v4_core.runner.native_d1 import next_market_session_binding
from v4_core.runner.native_source_capture import ASIA_OPEN_ROLE, capture_timed_context
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner


def start(capture_home, calendar, now):
    cfg = config(capture_home)
    ledger = PlanLedger(cfg.logs_dir / "overnight", origin="CONTROLLED_NATIVE_OWNER_FIXTURE")
    adapters = NativePlanOwners(cfg, calendar=calendar, clock=lambda: now[0], ledger=ledger)
    worker = PlanDispatcher(ledger, clock=lambda: now[0], release_sha256=RELEASE,
                            resolve_source=adapters.resolve_source, owners=adapters.tasks)
    return WorkflowOwner(cfg), worker


def test_timed_jp_kr_owner_rejects_stale_quote_and_0810_uses_exact_original(capture_home, pinned_calendar):
    now = [at(PRIOR, "19:00")]
    owner, worker = start(capture_home, pinned_calendar, now)
    official = binding()
    official["calendars"] = {market: {**next_market_session_binding(PRIOR, exchange, pinned_calendar),
                                       "source_sha256": token * 64}
                              for market, exchange, token in (("A", "A", "8"), ("HK", "HK_CONNECT", "9"))}
    stage_d1(owner, TARGET, now[0], official)
    worker.tick()
    scheduled = at(TARGET, "08:00")
    now[0] = scheduled + timedelta(seconds=25)
    quote_time = [scheduled - timedelta(days=1)]
    zones = {"^N225": "Asia/Tokyo", "^KS11": "Asia/Seoul"}

    def fetch(url, cap, *, allowed):
        symbol = url.split("/")[-1].split("?")[0]
        assert (cap, allowed) == (80_000, {"query1.finance.yahoo.com"})
        return json_bytes({"chart": {"result": [{"meta": {"symbol": symbol, "exchangeTimezoneName": zones[symbol],
            "regularMarketTime": int(quote_time[0].timestamp()), "regularMarketPrice": 102, "chartPreviousClose": 100}}]}})

    with pytest.raises(ValueError, match="ASIA_DATE_MISMATCH"):
        capture_timed_context(capture_home, ASIA_OPEN_ROLE, scheduled, calendar=pinned_calendar,
                              clock=lambda: now[0], fetch=fetch)
    key = f"{TARGET}/fixed:0800:preopen_asia_context"
    assert worker.tick()["events"][key]["status"] == "WAITING_INPUT"
    quote_time[0] = scheduled + timedelta(seconds=5)
    staged = capture_timed_context(capture_home, ASIA_OPEN_ROLE, scheduled, calendar=pinned_calendar,
                                   clock=lambda: now[0], fetch=fetch)
    ref = f"staged:{ASIA_OPEN_ROLE}:{TARGET}:{staged['pin']}:{staged['sources'][ASIA_OPEN_ROLE]}"
    done = worker.tick()["events"][key]
    assert (done["status"], done["refs"]) == ("DONE", [ref])
    assert owner.publications.read(TARGET, KIND, CONTEXT_SLOT) is None
    now[0] = at(TARGET, "08:10")
    worker.tick()
    assert owner.publications.read(TARGET, "preopen", "0810")["payload"]["refs"]["jp_kr_context"] == ref


def test_independent_0700_and_0800_events_require_exact_originals(capture_home, pinned_calendar):
    now = [at(TARGET, "07:00")]
    owner, worker = start(capture_home, pinned_calendar, now)
    morning_key = f"{TARGET}/fixed:0700:preopen_materials"
    assert worker.tick()["events"][morning_key]["status"] == "WAITING_INPUT"
    instant = now[0].isoformat()
    stage_drop(owner, TARGET, "preopen/0700", {
        "observed_at": instant, "source_timestamp": instant, "announcements": [],
        "morning_news": [{"title": f"Article {i}"} for i in range(3)],
    })
    assert worker.tick()["events"][morning_key]["status"] == "DONE"
    assert owner.publications.read(TARGET, "preopen", "0700")["execution_mode"] == "NATURAL"

    now[0] = at(TARGET, "08:00")
    asia_key = f"{TARGET}/fixed:0800:preopen_asia_context"
    assert worker.tick()["events"][asia_key]["status"] == "WAITING_INPUT"
    stamp = now[0].isoformat()
    folder = owner.inputs / TARGET
    staged = folder / "staged"
    references = {}
    for code, zone in (("^N225", "Asia/Tokyo"), ("^KS11", "Asia/Seoul")):
        chart = json_bytes({"chart": {"result": [{"meta": {"symbol": code, "exchangeTimezoneName": zone,
             "regularMarketTime": int(now[0].timestamp()), "regularMarketPrice": 102, "chartPreviousClose": 100}}]}})
        digest = sha256(chart).hexdigest()
        (staged / f"{digest}.json").write_bytes(chart)
        references[code] = {"path": f"{digest}.json", "sha256": digest, "recorded_at": stamp,
                            "source_url": f"https://query1.finance.yahoo.com/v8/finance/chart/{code}"}
    raw = json_bytes({"role": CONTEXT_ROLE, "trade_date": TARGET, "capture_mode": REAL_CAPTURE,
                      "observed_at": stamp, "source_timestamp": stamp, "asia": references, **SAFE})
    digest = sha256(raw).hexdigest()
    relative = f"inbox/payloads/{digest}.json"
    (folder / relative).write_bytes(raw)
    source = owner._manifest_data(TARGET)
    source["sources"][CONTEXT_ROLE] = {"path": relative, "sha256": digest}
    (folder / "manifest.json").write_bytes(json_bytes(source))
    published = owner.publications.publish(TARGET, KIND, CONTEXT_SLOT,
        {"observation_date": TARGET, "asia": {code: _asia_quote(staged, TARGET, code, ref, now[0])
                                            for code, ref in references.items()}, **SAFE},
        input_sha256=digest, observed_at=stamp, mode="NATURAL", run_id="controlled-0800-owner")
    finished = worker.tick()["events"][asia_key]
    assert finished["status"] == "DONE"
    assert finished["refs"][0] == f"native:workbench/{CONTEXT_SLOT}:{TARGET}:{published['publication_id']}"


def stage_research(owner, day, clock):
    instant = at(day, clock).isoformat()
    slot = clock.replace(":", "")
    stage_drop(owner, day, f"research/{slot}", {
        "slot": slot, "status": "PARTIAL_WITH_ROWS", "observed_at": instant, "source_timestamp": instant,
        "source_rows": [{"source_type": "zsxq", "source_name": "知识星球", "title": "卡莱特行业调研",
                         "raw_text": "卡莱特发布行业调研信息。", "url": "https://example.test/articles/1",
                         "published_at": instant, "crawl_time": instant}],
        "stock_master": {"301391.SZ": {"name": "卡莱特"}},
    })


def test_scheduler_autorecovers_hourly_partial_from_new_owner_input(capture_home, pinned_calendar):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    started = at(PRIOR, "22:00")
    now = [started]
    ledger = PlanLedger(cfg.logs_dir / "hourly-autorecovery")
    adapter = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: now[0], ledger=ledger)
    worker = PlanDispatcher(ledger, clock=lambda: now[0], release_sha256=RELEASE, owners=adapter.tasks,
        resolve_source=adapter.resolve_source, recovery_resolver=adapter.resolve_recovery)
    event = "fixed:2200:hourly_research"
    stamp = started.isoformat()
    first = {"source_type": "zsxq", "source_name": "知识星球", "title": "卡莱特行业调研",
             "raw_text": "卡莱特发布行业调研信息。", "url": "https://example.test/articles/1",
             "published_at": stamp, "crawl_time": stamp}
    second = {**first, "title": "卡莱特产品调研", "raw_text": "卡莱特发布产品调研信息。",
              "url": "https://example.test/articles/2"}

    def stage(rows):
        return stage_drop(owner, PRIOR, "research/2200", {"slot": "2200", "status": "PARTIAL_WITH_ROWS",
            "observed_at": now[0].isoformat(), "source_timestamp": stamp, "source_rows": rows,
            "stock_master": {"301391.SZ": {"name": "卡莱特"}}})

    stage([first])
    natural = worker.tick()["events"][f"{PRIOR}/{event}"]
    published = owner.publications.read(PRIOR, "research", "2200")
    assert (natural["status"], natural["execution_mode"]) == ("PARTIAL", "NATURAL")
    assert published["payload"]["article_count"] == 1
    initial_attempt = ledger.read(PRIOR)["events"][event]["attempts"][0]
    now[0] = started + timedelta(minutes=3)
    assert f"{PRIOR}/{event}" not in worker.tick()["events"]
    pin = stage([first, second])
    recovered = worker.tick()["events"][f"{PRIOR}/{event}"]
    improved = owner.publications.read(PRIOR, "research", "2200-recovery")
    assert (recovered["status"], recovered["execution_mode"]) == ("PARTIAL", "RECOVERY")
    assert improved["payload"]["article_count"] == 2
    assert improved["payload"]["natural_publication_id"] == published["publication_id"]
    assert improved["payload"]["recovery_stage_manifest_sha256"] == pin
    assert owner.publications.read(PRIOR, "research", "2200") == published
    attempts = ledger.read(PRIOR)["events"][event]["attempts"]
    assert len(attempts) == 2 and attempts[0] == initial_attempt
    assert attempts[1]["recovery_input"]["source_sha256"] == improved["input_sha256"]
    assert f"{PRIOR}/{event}" not in worker.tick()["events"]


def test_scheduler_restores_committed_primary_without_second_natural_attempt(capture_home, pinned_calendar, monkeypatch):
    cfg = config(capture_home)
    owner = WorkflowOwner(cfg)
    now = [at(PRIOR, "22:00")]
    ledger = PlanLedger(cfg.logs_dir / "reconcile-commit")
    adapter = NativePlanOwners(cfg, calendar=pinned_calendar, clock=lambda: now[0], ledger=ledger)
    worker = PlanDispatcher(ledger, clock=lambda: now[0], release_sha256=RELEASE, owners=adapter.tasks,
        resolve_source=adapter.resolve_source, recovery_resolver=adapter.resolve_recovery,
        committed_resolver=adapter.resolve_committed)
    key = "fixed:2200:hourly_research"
    stage_research(owner, PRIOR, "22:00")
    worker.due()
    with monkeypatch.context() as patch:
        def lost_response(*args, **kwargs):
            raise RuntimeError("controlled crash between immutable commit and ledger completion")

        patch.setattr(ledger, "complete", lost_response)
        with pytest.raises(RuntimeError, match="immutable commit"):
            worker.run_due(PRIOR, key)
    committed = owner.publications.read(PRIOR, "research", "2200")
    attempt = ledger.read(PRIOR)["events"][key]["attempts"][0]
    assert committed["run_id"] == attempt["attempt_id"]
    assert attempt["status"] == "RUNNING"

    now[0] += timedelta(minutes=11)
    result = worker.tick()
    assert result["reconciled"][f"{PRIOR}/{key}"] == "PARTIAL"
    repaired, = ledger.read(PRIOR)["events"][key]["attempts"]
    assert (repaired["attempt_id"], repaired["execution_mode"], repaired["status"]) == (
        attempt["attempt_id"], "NATURAL", "PARTIAL")
    assert repaired["reconciliation"]["prior_reason"] == "ATTEMPT_LEASE_EXPIRED"
    assert repaired["refs"][0] == f"native:research/2200:{committed['publication_id']}"
    assert owner.publications.read(PRIOR, "research", "2200") == committed
    assert f"{PRIOR}/{key}" not in result["events"]


@pytest.mark.parametrize("clock", ["22:00", "23:00"])
@pytest.mark.parametrize("has_original", [True, False])
def test_actual_late_hour_native_owner_admits_only_its_exact_fixture(capture_home, pinned_calendar, clock, has_original):
    now = [at(PRIOR, clock)]
    owner, worker = start(capture_home, pinned_calendar, now)
    slot = clock.replace(":", "")
    if has_original:
        stage_research(owner, PRIOR, clock)
    result = worker.tick()["events"][f"{PRIOR}/fixed:{slot}:hourly_research"]
    stored = owner.publications.read(PRIOR, "research", slot)
    if has_original:
        assert result["status"] == "PARTIAL"
        assert stored["payload"]["articles"][0]["stock_code"] == "301391.SZ"
        assert stored["payload"]["source_cutoff_at"] == now[0].isoformat()
    else:
        assert (result["status"], result["reason"]) == ("FAILED", "CAPTURE_WINDOW_OWNER_DROP_UNAVAILABLE")
        assert stored is None


def test_overnight_owner_keeps_exact_predecessors_and_has_no_future_quote(capture_home, pinned_calendar):
    now = [at(PRIOR, "19:00")]
    owner, worker = start(capture_home, pinned_calendar, now)
    assert admit_d1(owner, TARGET, now[0], binding())["status"] == "ADMITTED"
    session = pinned_calendar.latest_completed("US", at(TARGET, "02:00"))
    recorded = at(PRIOR, "15:44")
    digest = sha256(b"fixture original issuer evidence").hexdigest()
    context = owner.publications.publish(PRIOR, "workbench", "market-context", {
        "observation_date": PRIOR, "us_issuer_observations": {
            "schema": "v4.native_workbench_us_issuer_observations.v1", "captured_at": recorded.isoformat(),
            "session_date": session.date, "rows": [{
                "us_symbol": "BABA", "hk_symbol": "09988.HK", "name": "阿里巴巴", "relation_type": "SAME_ISSUER_CROSS_LISTING",
                "relation_source": {"sha256": digest, "published_date": "2026-11-01"}, "quote_source": {"sha256": digest},
            }],
        }, **SAFE,
    }, input_sha256=digest, observed_at=recorded.isoformat(), mode="BACKFILL", run_id="issuer-fixture")
    worker.tick()
    now[0] = at(PRIOR, "23:00")
    stage_research(owner, PRIOR, "23:00")
    worker.tick()

    checkpoints = {}
    for slot, clock, task in (("0100", "01:00", "overnight_materials"),
                               ("0200", "02:00", "overnight_industry_mapping"),
                               ("0630", "06:30", "preopen_cross_check"),
                               ("0810", "08:10", "formal_preopen_publish")):
        now[0] = at(TARGET, clock)
        result = worker.tick()["events"][f"{TARGET}/fixed:{slot}:{task}"]
        assert result["status"] == "PARTIAL"
        checkpoints[slot] = owner.publications.read(TARGET, "preopen", slot)
    assert checkpoints["0100"]["payload"]["materials"][0]["symbol"] == "301391.SZ"
    assert checkpoints["0200"]["payload"]["refs"]["issuer_relationships"] == context["publication_id"]
    assert checkpoints["0630"]["payload"]["refs"]["0200"] == checkpoints["0200"]["publication_id"]
    assert "verified_us" not in checkpoints["0630"]["payload"]["refs"]
    assert "OVERNIGHT_COMPLETED_US_SESSION_CONTEXT_UNBOUND" in checkpoints["0630"]["payload"]["cannot_confirm"]
    assert checkpoints["0810"]["payload"]["refs"]["overnight_0630"] == checkpoints["0630"]["publication_id"]


def test_overnight_materials_require_security_evidence_and_preserve_upstream_gaps(capture_home, pinned_calendar):
    now = [at(PRIOR, "19:00")]
    owner, worker = start(capture_home, pinned_calendar, now)
    assert admit_d1(owner, TARGET, now[0], binding())["status"] == "ADMITTED"
    worker.tick()
    source_at = at(PRIOR, "23:00").isoformat()
    input_sha = sha256(b"fixture archived hourly input").hexdigest()
    empty_path = sha256(b"").hexdigest()

    def article(code, sentence):
        return {"article_id": sha256(f"{code}:{sentence}".encode()).hexdigest(), "stock_code": code,
                "evidence_sentence": sentence, "source_path_sha256": empty_path,
                "published_at": source_at, "first_seen_at": source_at}

    source = owner.publications.publish(PRIOR, "research", "2300", {
        "status": "PARTIAL", "source_status": "PARTIAL_WITH_ROWS", "raw_collector_sha256": input_sha,
        "articles": [article("not-a-security", "有材料"), article("300024.SZ", "  \t"),
                     article("301391.sz", "提供真实依据")],
        "cannot_confirm": [{"reason": "FIXTURE_MISSING"}, {"reason": "RESEARCH_ONLY_NO_BUY_GATE"}], **SAFE,
    }, input_sha256=input_sha, observed_at=source_at, mode="NATURAL", run_id="hourly-fixture")

    now[0] = at(TARGET, "01:00")
    result = worker.tick()["events"][f"{TARGET}/fixed:0100:overnight_materials"]
    body = owner.publications.read(TARGET, "preopen", "0100")["payload"]
    assert result["status"] == body["status"] == "PARTIAL"
    material, = body["materials"]
    assert material["symbol"] == "301391.SZ" and material["publication_id"] == source["publication_id"]
    assert material["source_input_sha256"] == input_sha and material["source_path_sha256"] is None
    assert "source_sha256" not in material
    assert any("FIXTURE_MISSING" in gap for gap in body["cannot_confirm"])
    assert any("PARTIAL_WITH_ROWS" in gap for gap in body["cannot_confirm"])
    assert any("REJECTED_ROWS" in gap for gap in body["cannot_confirm"])
    assert all("RESEARCH_ONLY_NO_BUY_GATE" not in gap for gap in body["cannot_confirm"])


def test_overnight_sealed_day_uses_pair_winners_and_executed_cutoff(capture_home, monkeypatch):
    owner = WorkflowOwner(config(capture_home))
    native = owner.publications
    observed = at(PRIOR, "17:00")
    executed = at(PRIOR, "21:49")
    cutoff = at(TARGET, "01:00")
    active = {"A_SHARE": PRIOR}
    hour = "1700"
    archive_date = PRIOR.replace("-", "")
    original = _daily_archive(ready=True)
    original.pop("execution_origin")
    refs = {slot["slot"]: {key: slot[key] for key in ("slot", *HOURLY_REF_FIELDS)}
            for slot in original["slot_matrix"]}

    def source_row(code, index, *, seen=observed, source_input_sha256=refs[hour]["source_input_sha256"]):
        return {
            **{f"source_{key}": refs[hour][key] for key in HOURLY_REF_FIELDS if key != "source_input_sha256"},
            "source_input_sha256": source_input_sha256, "archive_date": archive_date, "slot": hour,
            "source_row_ref": f"{hour}:{index}", "article_id": sha256(code.encode()).hexdigest(),
            "stock_code": code, "identity_status": "READY", "evidence_sentence": "可核对的来源材料",
            "url": f"https://example.invalid/{code}",
            "published_at": (observed - timedelta(minutes=1)).isoformat(),
            "first_seen_at": seen.isoformat(), "collected_at": seen.isoformat(),
        }

    eligible = source_row("301391", 0)
    late = source_row("300024", 1, seen=observed + timedelta(minutes=1))
    unbound = source_row("600519", 2, source_input_sha256="d" * 64)
    hk = source_row("HK.00700", 3)
    covered_by_hourly = {**source_row("000001", 4), "url": "https://example.invalid/000001.SZ"}
    duplicate = {**eligible, "source_row_ref": f"{hour}:5"}
    evidence = [eligible, late, unbound, hk, covered_by_hourly, duplicate]
    pairs = [
        {"pair_key": row["stock_code"], "normalized_url": row["url"],
         "stock_code": row["stock_code"], "stock_name": "", "duplicate_reason": "UNIQUE", "winner": row,
         "source_refs": [], "tiebreaker": {}, "occurrence_count": 1, "variant_count": 1,
         "source_slots": [hour], "article_ids": [row["article_id"]], "dedupe_keys": [],
         "recommendation_status": "RESEARCH_ONLY"}
        for row in evidence[:-1]
    ]
    original.update(workflow_name=TRANSFER_WORKFLOW, pass_signal=TRANSFER_PASS_SIGNAL, archive_date=archive_date,
                    status="READY_WITH_DECLARED_GAPS", authoritative=False, cannot_confirm=["DAY_SOURCE_GAP"],
                    evidence_rows=evidence, mention_pairs=pairs, lineage={
                        **dict.fromkeys(("artifact_sha256", "manifest_sha256", "receipt_sha256",
                                        "transformer_identity_sha256"), "e" * 64),
                        "current_sha256": None, "source_refs": refs,
                    })
    original["counts"].update(raw_rows=len(evidence), evidence_rows=len(evidence), mention_pairs=len(pairs))
    pin = canonical(original)
    day_archive = {**original, "workflow_name": WORKFLOW,
                   "pass_signal": PASS_SIGNAL, "execution_origin": "MANUAL_RECOVERY",
                   "source_transfer": {"workflow_name": TRANSFER_WORKFLOW, "pass_signal": TRANSFER_PASS_SIGNAL,
                                       "archive_sha256": pin}}
    hourly = source_row("000001.SZ", 6)
    raw_hash = "9" * 64
    hourly_record = native.publish(PRIOR, "research", hour, {
        "status": "PARTIAL", "source_status": "PARTIAL_WITH_ROWS", "raw_collector_sha256": raw_hash,
        "articles": [hourly], "cannot_confirm": ["HOURLY_SOURCE_GAP"], **SAFE,
    }, input_sha256=raw_hash, observed_at=observed.isoformat(), mode="NATURAL", run_id="hourly-fixture")
    old_head = native.manifests.active()
    day_record = native.publish(PRIOR, "research", "day", day_archive, input_sha256=pin,
                                observed_at=observed.isoformat(), executed_at=executed.isoformat(),
                                mode="BACKFILL", run_id="sealed-day-fixture")

    def forbid_full_encode(*args, **kwargs):
        raise AssertionError("transfer verification must not serialize the whole archive")

    with monkeypatch.context() as patch:
        patch.setattr(json, "dumps", forbid_full_encode)
        assert bound_daily_archive(day_record, PRIOR) == day_archive
        assert bound_daily_archive(day_record, TARGET) is None
        assert bound_daily_archive({**day_record, "payload": {**day_archive, "cannot_confirm": ["修改过"]}}, PRIOR) is None

    for material, gaps in (owner._overnight_materials(active, TARGET, executed - timedelta(seconds=1)),
                           owner._overnight_materials(active, TARGET, cutoff, snapshot=old_head)):
        assert [row["publication_id"] for row in material] == [hourly_record["publication_id"]]
        assert any("HOURLY_SOURCE_GAP" in gap for gap in gaps)
    material, gaps = owner._overnight_materials(active, TARGET, cutoff)
    assert [row["symbol"] for row in material] == ["000001.SZ", "301391.SZ"]
    day_material = material[1]
    assert day_material["publication_id"] == day_record["publication_id"]
    assert day_material["source_input_sha256"] == pin
    assert day_material["source_hourly_input_sha256"] == refs[hour]["source_input_sha256"]
    assert day_material["source_row_ref"] == eligible["source_row_ref"]
    assert f"OVERNIGHT_RESEARCH_REJECTED_ROWS:{PRIOR}/day:3" in gaps
    assert any("HOURLY_SOURCE_GAP" in gap for gap in gaps)
    assert any("DAY_SOURCE_GAP" in gap for gap in gaps)

    research, _ = _native_research({"day": day_record, hour: hourly_record}, PRIOR)
    assert research[0]["daily_archive_binding"]["payload_sha256"] == day_record["publication_id"]
    assert research[0]["daily_archive_binding"]["authoritative"] is False
    d1 = {"market": "A", "prior_session": PRIOR, "target_date": TARGET,
          "sessions": [{"trade_date": day, "is_session": True} for day in (PRIOR, TARGET)]}
    picks, inputs = owner._research_pool(TARGET, d1, at(TARGET, "08:30"))
    assert [row["symbol"] for row in picks] == ["000001.SZ"]
    assert inputs == [hourly_record["publication_id"]]

    tampered = {**day_archive, "cannot_confirm": ["OTHER_UNSEALED_GAP"]}
    invalid = native.publish(PRIOR, "research", "day", tampered, input_sha256=pin,
                             observed_at=observed.isoformat(), executed_at=executed.isoformat(),
                             mode="BACKFILL", run_id="invalid-day-fixture")
    material, gaps = owner._overnight_materials(active, TARGET, cutoff)
    assert [row["publication_id"] for row in material] == [hourly_record["publication_id"]]
    assert f"OVERNIGHT_RESEARCH_INPUT_UNBOUND:{PRIOR}/day" in gaps
    research, _ = _native_research({"day": invalid, hour: hourly_record}, PRIOR)
    assert "daily_archive_binding" not in research[0]
