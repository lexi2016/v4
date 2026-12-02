import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from v4_core import composite_manifest
from v4_core.api.app import create_app
from v4_core.api.routes_sse import CompositeEventFeed, EventBus
from v4_core.api.workflows import workflow_reads
from v4_core.composite_manifest import PublicationConflict, PublicationUnavailable
from v4_core.config import V4Config
from v4_core.contracts.workbench import CONTEXT_SLOT, KIND, SLOT
from v4_core.publication_index import PublicationIndex
from v4_core.publications import NativePublications
from v4_core.runner.state import publish_json


DAY = "2026-12-01"
NEXT = "2026-12-02"


def owner(store, kind, slot, label, *, day=DAY, hour=17, mode="NATURAL"):
    return store.publish(day, kind, slot, {"rows": [], "tag": label}, input_sha256="a" * 64,
                         observed_at=f"{day}T{hour:02d}:00:00+08:00", mode=mode, run_id="test-" + label)


def tags(records):
    return {record["payload"]["tag"] for record in records}


@pytest.fixture
def store(tmp_path):
    return NativePublications(tmp_path / "data", tmp_path / "logs")


def test_one_commit_publishes_both_products_and_next_day_together(store):
    with store.transaction() as before:
        owner(store, "stocks", "exact", "A0")
        owner(store, "announcements", "exact", "B0")
    reader = PublicationIndex(store.root, store.logs)
    first_committed, finish = Event(), Event()

    def write():
        with store.transaction() as after:
            staged = owner(store, "stocks", "exact", "A1", hour=18)
            assert store.read(DAY, "stocks", "exact") == staged
            first_committed.set()
            assert finish.wait(5)
            owner(store, "announcements", "exact", "B1", hour=18)
            owner(store, "stocks", "exact", "T1", day=NEXT)
        return after.publication_id

    with ThreadPoolExecutor(max_workers=1) as workers:
        future = workers.submit(write)
        try:
            assert first_committed.wait(5)
            assert store.records(DAY)[0] == before.publication_id
            assert tags(store.records(DAY)[1]) == {"A0", "B0"}
            assert reader.resolve(DAY).publication_id == before.publication_id
            assert store.records(NEXT)[1] == []
        finally:
            finish.set()
        after = future.result(timeout=5)

    assert after != before.publication_id
    assert store.records(DAY)[0] == store.records(NEXT)[0] == after
    assert tags(store.records(DAY)[1]) == {"A1", "B1"}
    assert tags(store.records(NEXT)[1]) == {"T1"}
    assert tags(store.records(DAY, publication_id=before.publication_id)[1]) == {"A0", "B0"}
    with pytest.raises(KeyError):
        reader.resolve(NEXT, publication_id=before.publication_id)


def test_read_that_straddles_pointer_replacement_uses_a_single_manifest(store, monkeypatch):
    with store.transaction() as before:
        owner(store, "stocks", "exact", "A0")
        owner(store, "announcements", "exact", "B0")
    reader = PublicationIndex(store.root, store.logs)
    read_record = reader.native._read_record
    crossed = False

    def interleaved(scope, digest):
        nonlocal crossed
        value = read_record(scope, digest)
        if not crossed:
            crossed = True
            with store.transaction():
                owner(store, "stocks", "exact", "A1", hour=18)
                owner(store, "announcements", "exact", "B1", hour=18)
        return value

    monkeypatch.setattr(reader.native, "_read_record", interleaved)
    view = reader.resolve(DAY)
    assert crossed and view.publication_id == before.publication_id
    assert {view.owned[kind]["exact"]["payload"]["tag"] for kind in ("stocks", "announcements")} == {"A0", "B0"}
    assert tags(store.records(DAY)[1]) == {"A1", "B1"}


def test_old_pin_after_process_restart_does_not_fall_back_to_current(store):
    first = owner(store, "stocks", "exact", "original", hour=10, mode="BACKFILL")
    old_pin, _ = store.records(DAY)
    owner(store, "stocks", "exact", "updated", hour=11)

    fresh = PublicationIndex(store.root, store.logs)
    view = fresh.resolve(DAY, publication_id=old_pin)
    assert view.owned["stocks"]["exact"] == first
    assert fresh.resolve(DAY).publication_id != old_pin
    assert fresh.native.read(DAY, "stocks", "exact", publication_id=first["publication_id"]) == first
    with pytest.raises(KeyError):
        fresh.resolve(DAY, publication_id="f" * 64)

    (store.manifests.directory / (old_pin + ".json")).write_text("{}")
    with pytest.raises(KeyError):
        fresh.resolve(DAY, publication_id=old_pin)
    assert fresh.resolve(DAY).owned["stocks"]["exact"]["payload"]["tag"] == "updated"


def test_http_pin_contract_and_missing_owner_payload_fail_closed(store):
    first = owner(store, "stocks", "exact", "A0")
    pin, _ = store.records(DAY)
    index = PublicationIndex(store.root, store.logs)
    app = FastAPI()

    @app.get("/{day}")
    def route(day: str, publication_id: str):
        return workflow_reads(index, day, publication_id).metadata

    with TestClient(app) as client:
        assert client.get(f"/{DAY}", params={"publication_id": pin}).json()["publication_id"] == pin
        assert client.get(f"/{NEXT}", params={"publication_id": pin}).status_code == 404
        assert client.get(f"/{DAY}", params={"publication_id": "b" * 64}).status_code == 404
        owner(store, "stocks", "exact", "A1", hour=18)
        immutable = store.root / "publications" / DAY / "stocks" / "exact" / (first["publication_id"] + ".json")
        immutable.write_text(immutable.read_text() + "\n")
        assert client.get(f"/{DAY}", params={"publication_id": pin}).status_code == 404
        assert index.resolve(DAY).owned["stocks"]["exact"]["payload"]["tag"] == "A1"


def test_stale_parallel_writer_cannot_advance_pointer(store):
    owner(store, "stocks", "exact", "A0")
    staged, finish = Event(), Event()
    candidate = {}

    def old_writer():
        with store.transaction():
            candidate.update(owner(store, "stocks", "exact", "A1", hour=18))
            staged.set()
            assert finish.wait(5)

    with ThreadPoolExecutor(max_workers=1) as workers:
        future = workers.submit(old_writer)
        try:
            assert staged.wait(5)
            assert store.read(DAY, "stocks", "exact", publication_id=candidate["publication_id"]) is None
            owner(store, "announcements", "exact", "B1", hour=18)
        finally:
            finish.set()
        with pytest.raises(PublicationConflict, match="CONCURRENT_COMMIT"):
            future.result(timeout=5)

    assert tags(store.records(DAY)[1]) == {"A0", "B1"}
    assert store.read(DAY, "stocks", "exact", publication_id=candidate["publication_id"]) is None


def test_failure_before_pointer_swap_leaves_no_readable_manifest_or_products(store, monkeypatch):
    owner(store, "stocks", "exact", "A0")
    previous, before = store.records(DAY)
    original = composite_manifest.publish_json

    def fail_swap(path, value, **kwargs):
        if path == store.manifests.pointer:
            raise OSError("simulated crash before pointer swap")
        return original(path, value, **kwargs)

    monkeypatch.setattr(composite_manifest, "publish_json", fail_swap)
    candidate = None
    with pytest.raises(OSError, match="simulated crash"):
        with store.transaction():
            candidate = owner(store, "stocks", "exact", "A1", hour=18)
            owner(store, "announcements", "exact", "B1", hour=18)

    reopened = NativePublications(store.root, store.logs)
    assert reopened.records(DAY) == (previous, before)
    assert reopened.read(DAY, "stocks", "exact", publication_id=candidate["publication_id"]) is None
    orphan, = [p.stem for p in store.manifests.directory.glob("*.json") if p.stem not in {previous, "active"}]
    with pytest.raises(PublicationUnavailable, match="PIN_UNAVAILABLE"):
        reopened.records(DAY, publication_id=orphan)


def test_replayed_and_out_of_order_products_do_not_change_the_composite(store):
    current = owner(store, "stocks", "exact", "current", hour=18)
    pin, _ = store.records(DAY)
    assert owner(store, "stocks", "exact", "current", hour=19) == current
    assert owner(store, "stocks", "exact", "older", hour=17) == current
    assert owner(store, "stocks", "exact", "late-backfill", hour=19, mode="BACKFILL") == current
    assert store.records(DAY)[0] == pin

    with store.transaction():
        owner(store, "stocks", "exact", "one", hour=19)
        with pytest.raises(PublicationUnavailable, match="DUPLICATE_SCOPE"):
            owner(store, "stocks", "exact", "two", hour=20)
    assert tags(store.records(DAY)[1]) == {"one"}


def test_legacy_pin_is_verified_at_migration_and_ignored_after_commit(store, tmp_path):
    old = owner(store, "stocks", "exact", "legacy")
    root = tmp_path / "pre-migration"
    path = Path("publications") / DAY / "stocks" / "exact"
    publish_json(root / path / f"{old['publication_id']}.json", old)
    publish_json(root / path / "active.json", {"publication_id": old["publication_id"]})
    legacy = NativePublications(root, store.logs)
    assert legacy.records(DAY) == (None, [old])
    with legacy.transaction(migrate_legacy=True) as baseline:
        pass
    assert baseline.publication_id
    assert legacy.records(DAY, publication_id=baseline.publication_id)[1] == [old]
    owner(legacy, "stocks", "exact", "new", hour=18)
    assert tags(legacy.records(DAY)[1]) == {"new"}

    legacy.manifests.pointer.write_text("{}")
    assert legacy.read(DAY, "stocks", "exact") is None
    reader = PublicationIndex(root, store.logs)
    assert reader.owns(DAY)
    with pytest.raises(KeyError):
        reader.resolve(DAY, publication_id=baseline.publication_id)


def test_corrupt_legacy_reference_blocks_migration(store, tmp_path):
    root = tmp_path / "pre-migration"
    path = root / "publications" / DAY / "stocks" / "exact" / "active.json"
    publish_json(path, {"publication_id": "a" * 64})
    legacy = NativePublications(root, store.logs)
    with pytest.raises(PublicationUnavailable, match="ACTIVE_NATIVE_PUBLICATION_BINDING_INVALID"):
        owner(legacy, "stocks", "exact", "new")
    assert not legacy.manifests.claimed()


def workbench(store, *, day=DAY, observation=NEXT, name="原件", hour=17, top_count=1):
    symbol = "600001.SH"
    top = [{"symbol": f"{600001 + i}.SH", "rank": i + 1, "name": name, "change_pct": 2.0} for i in range(top_count)]
    payload = {"schema": "v4.native_workbench_day.v1", "observation_date": observation,
               "source_refs": {"selector_close": {"sha256": "c" * 64}, "formula_evaluation": {"sha256": "d" * 64},
                               "security_master": {"sha256": "e" * 64}},
               "group_counts": {"b23_entry": 1, "pb2_confirm": 1}, "rows": [{"symbol": symbol}],
               "formula_sha256": "e" * 64, "security_names": {symbol: name}, "daily_scores": {},
               "top200": top, "directory_count": len(top), "eligible_count": len(top)}
    return store.publish(day, KIND, SLOT, payload, input_sha256="a" * 64,
                         observed_at=f"{day}T{hour:02d}:00:00+08:00", mode="NATURAL", run_id="workbench")


def market_context(store, change):
    body = {"schema": "v4.native_workbench_market_context.v1", "source_date": DAY, "observation_date": NEXT,
            "workbench_input_sha256": "a" * 64, "a_observation": None,
            "asia": {"^N225": {"change_pct": change, "source_asof": f"{NEXT}T08:30:00+08:00"}}}
    store.publish(NEXT, KIND, CONTEXT_SLOT, body, input_sha256="b" * 64,
                  observed_at=f"{NEXT}T0{change + 6}:30:00+08:00", mode="NATURAL", run_id=f"context-{change}")
    return store.manifests.active().publication_id


@pytest.fixture
def exact_app(tmp_path):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    return cfg, NativePublications(cfg.data_dir, cfg.logs_dir)


def test_composite_review_and_missing_pool_do_not_change_after_sqlite_writes(exact_app):
    cfg, store = exact_app
    workbench(store)
    pin = store.manifests.active().publication_id
    app = create_app(config=cfg, default_ui_compat=True)
    params = {"date": DAY, "publication_id": pin}
    with TestClient(app) as client:
        review_url, pool_url = "/api/v4/review", "/api/v4/preselection-pools"
        before = client.get(review_url, params=params)
        missing = client.get(pool_url, params=params)
        assert before.status_code == missing.status_code == 200
        assert before.json()["publication_id"] == pin and before.json()["data"] == {}
        assert missing.json()["publication_id"] == pin and missing.json()["status"] == "CANNOT_CONFIRM"
        assert missing.json()["schema_version"] == "v3_preselection_pools.v1" and missing.json()["rows"] == []
        sqlite = app.state.store
        sqlite.save_review_record(DAY, "GENERATED", {"owner": "UNCOMMITTED"}, plan_run_id="sqlite-only")
        sqlite.upsert_preselection_pools([{"trade_date": DAY, "pool_name": "a_share_main_pool", "symbol": "600001.SH"}])
        assert client.get(review_url, params=params).json() == before.json()
        assert client.get(pool_url, params=params).json() == missing.json()
        assert client.get(pool_url, params={"date": DAY}).json() == missing.json()
        for path in (review_url, pool_url):
            assert client.get(path, params={**params, "publication_id": "0" * 64}).status_code == 404
            assert client.get(path, params={**params, "date": NEXT}).status_code == 404


def test_legacy_unpinned_review_and_pool_read_sqlite_without_composite(exact_app):
    cfg, store = exact_app
    app = create_app(config=cfg, default_ui_compat=True)
    assert not store.manifests.claimed()
    app.state.store.save_review_record(DAY, "GENERATED", {"owner": "LEGACY"}, plan_run_id="sqlite-only")
    app.state.store.upsert_preselection_pools([{"trade_date": DAY, "pool_name": "a_share_main_pool", "symbol": "600001.SH"}])
    with TestClient(app) as client:
        review = client.get("/api/v4/review", params={"date": DAY}).json()
        pool = client.get("/api/v4/preselection-pools", params={"date": DAY}).json()
        assert review["data"] == {"owner": "LEGACY"} and review["plan_run_id"] == "sqlite-only"
        assert pool["rows"][0]["symbol"] == "600001.SH"


def test_composite_pool_name_and_review_top200_use_requested_manifest(exact_app):
    cfg, store = exact_app
    first = workbench(store, name="当时名称", top_count=200)
    pools = {"a_share_main_pool": {"market": "A", "rows": [{"symbol": "600001.SH", "name": "600001.SH", "signal_date": DAY}]}}
    store.publish(NEXT, "pool", "d1", {"pools": pools, "cannot_confirm": []}, input_sha256="b" * 64,
                  observed_at=f"{NEXT}T09:25:00+08:00", mode="NATURAL", run_id="pool")
    pin = store.manifests.active().publication_id
    other = workbench(store, name="后到名称", hour=18, top_count=200)
    app = create_app(config=cfg, default_ui_compat=True)
    with TestClient(app) as client:
        def load_pool(version=None):
            params = {"date": NEXT, **({"publication_id": version} if version else {})}
            return client.get("/api/v4/preselection-pools", params=params).json()["rows"][0]

        def load_review(version=None):
            params = {"date": DAY, **({"publication_id": version} if version else {})}
            response = client.get("/api/v4/review", params=params).json()
            return response["market_reviews"]["A"]["top200_intersections"]["top200"]["publication_id"]

        archived, now = load_pool(pin), load_pool()
        assert archived["name"] == "当时名称" and archived["name_evidence"]["publication_id"] == first["publication_id"]
        assert now["name"] == "后到名称" and now["name_evidence"]["publication_id"] == other["publication_id"]
        assert load_review(pin) == first["publication_id"] and load_review() == other["publication_id"]


def test_workbench_routes_use_one_pin_and_do_not_fall_back_to_sqlite(exact_app):
    cfg, store = exact_app
    owner_record = workbench(store)
    original = market_context(store, 1)
    app = create_app(config=cfg, default_ui_compat=True)
    app.state.store.save_top200(DAY, [{"trade_date": DAY, "rank": 1, "symbol": "600999.SH", "name": "旧读端",
        "close": 1, "pct_chg": 1, "amount": 1, "daily_gain_rank_eligibility": 1, "historical_pit": 0}])
    base = f"/api/v4/research/workbench/days/{DAY}"
    with TestClient(app) as client:
        day = client.get(base).json()
        assert day["revision"] == day["composite_publication_id"] == original
        assert day["generation"] == owner_record["publication_id"]
        newer = market_context(store, 2)
        assert client.get(base).json()["revision"] == newer
        assert client.get(base + "/context").json()["markets"]["JP"]["change_pct"] == 2
        old = client.get(base + "/context", params={"revision": day["revision"]}).json()
        assert old["markets"]["JP"]["change_pct"] == 1 and old["composite_publication_id"] == original
        alias = client.get(base + "/context", params={"revision": owner_record["publication_id"]}).json()
        assert alias["markets"]["JP"]["status"] == "UNKNOWN"
        assert alias["revision_scope"] == "OWNER_ONLY" and alias["cannot_confirm"] == ["WORKBENCH_COMPOSITE_PIN_REQUIRED"]
        rank = client.get(base + "/top200", params={"revision": original}).json()
        assert rank["top200"][0]["symbol"] == "600001.SH" and rank["composite_publication_id"] == original
        projection = client.get(base + "/projections", params={"revision": original}).json()
        assert projection["status"] == "CANNOT_CONFIRM" and projection["composite_publication_id"] == original
        for suffix in ("", "/context", "/top200", "/projections", "/charts", "/v192", "/versions",
                       "/observations", "/formula-daily-k/600001.SH", "/f10/600001.SH", "/company/600001.SH",
                       "/single-research/600001.SH"):
            assert client.get(base + suffix, params={"revision": "0" * 64}).status_code == 404, suffix


def frames(response):
    return [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]


def test_native_sse_restart_replay_and_exact_last_event_id(exact_app):
    cfg, store = exact_app
    owner_record = workbench(store)
    route = f"/api/v4/research/workbench/days/{DAY}/events"
    with TestClient(create_app(config=cfg, default_ui_compat=True)) as client:
        first, = frames(client.get(route, params={"once": True}))
        assert first["generation"] == owner_record["publication_id"]
    one, two = market_context(store, 1), market_context(store, 2)
    # Separate clients build independent app/bus instances, sharing only disk.
    with TestClient(create_app(config=cfg, default_ui_compat=True)) as client:
        one_event, = frames(client.get(route, params={"once": True}, headers={"Last-Event-ID": first["event_id"]}))
        two_event, = frames(client.get(route, params={"once": True}, headers={"Last-Event-ID": one_event["event_id"]}))
        assert [one_event["revision"], two_event["revision"]] == [one, two]
        assert one_event["generation"] == two_event["generation"] == first["generation"]
        assert one_event["modules"]["context"] != two_event["modules"]["context"]
        assert frames(client.get(route, params={"once": True}, headers={"Last-Event-ID": two_event["event_id"]})) == []
        invalid = client.get(route, params={"once": True}, headers={"Last-Event-ID": f"{'0' * 64}:{DAY}"})
        assert invalid.status_code == 404
        invalid_notification = client.post("/api/v4/research/events/publish", json={"event": "workbench_completed", "data": {"source_date": DAY}})
        assert invalid_notification.status_code == 412
        recent = client.get("/api/v4/research/events/recent", params={"source_date": DAY}).json()["events"]
        assert [event["data"]["revision"] for event in recent] == [first["revision"], one, two]


def test_global_sse_replays_remaining_dates_from_one_commit(store):
    with store.transaction() as commit:
        workbench(store)
        workbench(store, day=NEXT, observation="2026-12-03")
    feed = CompositeEventFeed(store)
    cursor = f"{commit.publication_id}:{DAY}"
    _, pending = feed.replay(None, cursor)
    assert [event["id"] for event in pending] == [f"{commit.publication_id}:{NEXT}"]


def test_native_sse_no_commit_lost_between_replay_and_follow(store):
    workbench(store)
    feed = CompositeEventFeed(store, poll_seconds=0.001)

    async def exercise():
        head, pending = feed.replay(DAY, None)
        stream = feed.stream(head, pending, source_date=DAY, once=False)
        try:
            assert (await anext(stream)).startswith(f"id: {head.publication_id}")
            crossed = market_context(store, 1)
            assert (await anext(stream)).startswith(": connected")
            assert (await asyncio.wait_for(anext(stream), 3)).startswith(f"id: {crossed}")
        finally:
            await stream.aclose()

    asyncio.run(exercise())


def test_legacy_sse_async_handoff_enqueues_while_replay_is_suspended():
    bus = EventBus()

    async def exercise():
        first = bus.publish("workbench_completed", {"source_date": DAY})
        stream = bus.stream(source_date=DAY)
        try:
            assert (await anext(stream)).startswith(f"id: {first['id']}")
            two = await asyncio.to_thread(bus.publish, "workbench_completed", {"source_date": DAY})
            assert (await anext(stream)).startswith(": connected")
            assert (await asyncio.wait_for(anext(stream), 3)).startswith(f"id: {two['id']}")
        finally:
            await stream.aclose()

    asyncio.run(exercise())
