from hashlib import sha256

import pytest

from test_v4_act032f_default_and_d1 import DAY as TARGET, PRIOR, binding
from test_v4_act032p_d1_chain import RELEASE, admit_d1, at, config, stage_drop
from test_v4_act032p_session_calendar import pinned_calendar

from v4_core.contracts.workflows import SAFE
from v4_core.runner.plan_dispatch import PlanDispatcher
from v4_core.runner.plan_ledger import PlanLedger
from v4_core.runner.plan_native_owner import NativePlanOwners
from v4_core.runner.workflow_owner import WorkflowOwner


def start(capture_home, calendar, now):
    cfg = config(capture_home)
    ledger = PlanLedger(cfg.logs_dir / "overnight", origin="CONTROLLED_NATIVE_OWNER_FIXTURE")
    adapters = NativePlanOwners(cfg, calendar=calendar, clock=lambda: now[0], ledger=ledger)
    worker = PlanDispatcher(ledger, clock=lambda: now[0], release_sha256=RELEASE,
                            resolve_source=adapters.resolve_source, owners=adapters.tasks)
    return WorkflowOwner(cfg), worker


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
        assert result["status"] == "DONE"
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
