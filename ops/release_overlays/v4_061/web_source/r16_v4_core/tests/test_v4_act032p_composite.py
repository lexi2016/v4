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


def test_read_only_owner_cache_is_immutable_and_revalidates_changed_files(store):
    item = owner(store, "stocks", "exact", "sealed")
    reader = NativePublications(store.root, store.logs)
    reader.enable_read_only_cache()
    snapshot = reader.manifests.active()
    cached = reader.read_pinned(snapshot, DAY, "stocks", "exact")
    assert reader.manifests.active() is snapshot
    assert reader.read_pinned(snapshot, DAY, "stocks", "exact") is cached
    assert cached == item
    with pytest.raises(TypeError, match="immutable"):
        cached["payload"]["rows"].append({"symbol": "000001.SZ"})
    scope = reader.root / "publications" / DAY / "stocks" / "exact"
    (scope / f"{item['publication_id']}.json").write_text("{}")
    with pytest.raises(PublicationUnavailable, match="PRODUCT_INVALID"):
        reader.read_pinned(snapshot, DAY, "stocks", "exact")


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
            unknown = client.get(base + suffix, params={"revision": "0" * 64})
            assert unknown.status_code == 404, suffix
            assert unknown.json()["detail"]["status"] == "CANNOT_CONFIRM", suffix
            assert unknown.json()["detail"]["reason_code"] == "INPUT_PIN_UNKNOWN", suffix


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


def test_bootstrap_pin_survives_a_multidomain_commit_between_default_reads(exact_app):
    from copy import deepcopy

    from test_v4_native_workflows import seed_workflows

    cfg, store = exact_app
    seed_workflows(cfg.base_dir, DAY)
    workbench(store, name="榜单 A", hour=17)
    app = create_app(config=cfg, default_ui_compat=True)
    current = store.manifests.active()
    read_specs = {
        "day": (f"/api/v4/research/workbench/days/{DAY}/top200", {}, "revision"),
        "stage": ("/api/v4/workbench/stage", {"date": DAY, "stage": "STAGE_0935_0940"}, "publication_id"),
        "pools": ("/api/v4/preselection-pools", {"date": DAY}, "publication_id"),
        "research": ("/api/v4/research/lane", {"research_date": DAY}, "publication_id"),
        "research_archive": ("/api/v4/research/day", {"archive_date": DAY.replace("-", "")}, "publication_id"),
        "manager": (f"/api/v4/manager-workbench/days/{DAY}/recommendations/US_MAPPING", {}, "publication_id"),
        "review": ("/api/v4/review", {"date": DAY}, "publication_id"),
        "preopen": ("/api/v4/research/preopen-slot", {"date": DAY}, "publication_id"),
    }
    catalog = "/api/v1/runs/date-list"

    def capture(client, pin=None):
        bodies = {}
        for key, (url, query, selector) in read_specs.items():
            params = query if pin is None else {**query, selector: pin}
            response = client.get(url, params=params)
            assert response.status_code == 200, (key, response.text)
            bodies[key] = response.json()
        return bodies

    def change(kind, slot, transform, day=DAY):
        rec = store.read_pinned(current, day, kind, slot)
        body = deepcopy(rec["payload"])
        transform(body)
        return store.publish(day, kind, slot, body, input_sha256="b" * 64, mode="NATURAL",
                             observed_at=f"{day}T22:00:01+08:00", run_id=f"second-{kind}")

    with TestClient(app) as api:
        found = api.get(catalog).json()
        first_pin = found["publication_id"]
        assert first_pin == current.publication_id
        a = capture(api, first_pin)
        assert a["day"]["top200"][0]["name"] == "榜单 A"
        day_archive = a["research_archive"]
        assert day_archive["schema_version"] == day_archive["contract_id"] == "v3_5.research_day_product.v1"
        assert day_archive["workflow_name"] == "V4_DAILY_RESEARCH_AUTHORITY_V1"
        assert day_archive["pass_signal"] == "V4_DAILY_RESEARCH_AUTHORITY_PASS_V1"
        assert day_archive["endpoint_mode"] == day_archive["date_mode"] == "EXACT"
        assert day_archive["timezone"] == "Asia/Shanghai"
        assert day_archive["archive_date"] == day_archive["requested_date"] == DAY.replace("-", "")
        assert day_archive["status"] == "NOT_MATERIALIZED" and day_archive["authoritative"] is False
        assert day_archive["resolved_date"] is None and day_archive["evidence_rows"] == []
        assert day_archive["cannot_confirm"] == ["BOUND_RESEARCH_DAY_ARCHIVE_UNAVAILABLE"]
        assert day_archive["execution_origin"] == "CANNOT_CONFIRM"
        a_plan = a["manager"]["run_id"]
        sqlite = app.state.store
        sqlite.record_slot_execution(DAY, "slot_1_preopen_research", "未发布", "07:00", "DONE", "poison-run")
        sqlite.upsert_stage_selections([{"trade_date": DAY, "stage": "STAGE_0935_0940",
                                         "market": "A", "symbol": "600999.SH", "name": "未发布", "status": "READY"}])
        sqlite.upsert_research_materials([{"record_id": "poison-day", "trade_date": "2026-11-24",
                                          "title": "未发布", "source_type": "article"}])
        assert "20261124" not in api.get(catalog).json()["dates"]
        assert api.get(catalog, params={"publication_id": first_pin}).json() == found
        assert api.get(read_specs["preopen"][0], params={"date": DAY, "publication_id": first_pin}).json() == a["preopen"]
        assert a["preopen"]["execution_ref"] is None
        for bad in ({"backfill_run_id": "poison-run"}, {"source_date": NEXT}):
            assert api.get(read_specs["stage"][0], params={**read_specs["stage"][1], **bad}).status_code == 404

        with store.transaction() as staged:
            workbench(store, name="榜单 B", hour=22)
            change("stage", "STAGE_0935_0940", lambda data: data["markets"]["A"]["rows"][1].update(last_price=90.0))
            change("pool", "d1", lambda data: data["pools"]["a_share_main_pool"]["rows"][0].update(name="候选 B"))
            change("research", "1000", lambda data: data["articles"][0].update(source_title="研报 B"))
            change("manager", "0940", lambda data: data["lanes"]["us_mapping"]["rows"][0].update(name="映射 B"))
            change("review", "close", lambda data: data.update(evidence_label="复盘 B"))
            # Normal HTTP requests only see the pointer. The writer has
            # complete immutable files staged, but has not committed.
            assert capture(api, first_pin) == a
        second_pin = staged.publication_id
        assert second_pin and second_pin != first_pin
        assert capture(api, first_pin) == a
        b = capture(api, second_pin)
        assert b == capture(api)
        assert b["day"]["top200"][0]["name"] == "榜单 B"
        assert any(row.get("last_price") == 90.0 for row in b["stage"]["unified_rows"])
        assert any(row.get("name") == "候选 B" for row in b["pools"]["rows"])
        assert b["research"]["stock_research_timeline"][0]["source_title"] == "研报 B"
        assert b["manager"]["data"]["stocks"][0]["name"] == "映射 B"
        assert b["review"]["data"]["evidence_label"] == "复盘 B"
        assert {body.get("publication_id", body.get("composite_publication_id")) for body in b.values()} == {second_pin}
        # Old manager owner-only link chooses one ancestral composite before
        # selecting the plan or its companions. An explicit new pin refuses it.
        path, query, _ = read_specs["manager"]
        assert api.get(path, params={**query, "run_id": a_plan}).json()["publication_id"] == first_pin
        assert api.get(path, params={**query, "run_id": a_plan, "publication_id": second_pin}).json()["state"] == "CANNOT_CONFIRM"
        manager_selector = {"date": DAY.replace("-", ""), "manager_run_id": a_plan}
        assert api.get(catalog, params=manager_selector).json()["publication_id"] == first_pin
        assert api.get(catalog, params={**manager_selector, "publication_id": second_pin}).status_code == 404
        assert api.get(catalog, params={**manager_selector, "manager_run_id": "0" * 64}).status_code == 404
        assert api.get(catalog, params={"manager_run_id": a_plan}).status_code == 422
        for url, query, selector in read_specs.values():
            assert api.get(url, params={**query, selector: "0" * 64}).status_code == 404
        assert api.get(catalog, params={"publication_id": "0" * 64}).status_code == 404
        stream = f"/api/v4/research/workbench/days/{DAY}/events"
        replay = frames(api.get(stream, params={"once": True}, headers={"Last-Event-ID": f"{first_pin}:{DAY}"}))
        assert [event["composite_publication_id"] for event in replay] == [second_pin]


def test_stage_backfill_reads_only_its_manifest_bound_owner(exact_app):
    cfg, store = exact_app
    stage = "STAGE_0935_0940"
    empty = {"markets": {"A": {"rows": [], "data_completeness": "READY_EMPTY",
                                "cutoff_at": f"{DAY}T09:40:05+08:00", "gaps": []}}}
    record = store.publish(DAY, "stage", stage, empty, input_sha256="c" * 64, mode="BACKFILL",
                           observed_at=f"{DAY}T09:40:05+08:00", run_id="actual-backfill")
    prior = store.manifests.active().publication_id
    store.publish(DAY, "stage", stage, empty, input_sha256="d" * 64, mode="NATURAL",
                  observed_at=f"{DAY}T09:40:05+08:00", run_id="subsequent-natural")
    with TestClient(create_app(cfg, default_ui_compat=True)) as api:
        url = "/api/v4/workbench/stage"
        query = {"date": DAY, "stage": stage, "market": "A", "backfill_run_id": "actual-backfill"}
        assert api.get(url, params=query).status_code == 404
        pinned = api.get(url, params={**query, "publication_id": prior})
        assert pinned.status_code == 200
        body = pinned.json()
        assert body["status"] == "READY_EMPTY" and body["publication_id"] == prior
        assert body["backfill_run_id"] == "actual-backfill" and body["markets"]["A"]["execution_mode"] == "BACKFILL"
        by_owner = api.get(url, params={**query, "publication_id": prior, "backfill_run_id": record["publication_id"]})
        assert by_owner.status_code == 200 and by_owner.json()["publication_id"] == prior


def test_trusted_record_decode_is_sealed_without_record_retention(store):
    from hashlib import sha256

    from v4_core.publications import verified_record_file_sha256

    record = store.publish(DAY, "stocks", "exact", {"rows": [{"tags": ["same"]}]},
                           input_sha256="a" * 64, observed_at=f"{DAY}T17:00:00+08:00",
                           mode="NATURAL", run_id="test-uncached-seal")
    scope = store.root / "publications" / DAY / "stocks" / "exact"
    expected_sha = sha256((scope / f"{record['publication_id']}.json").read_bytes()).hexdigest()
    reader = NativePublications(store.root, store.logs)
    reader.enable_read_only_cache(record_budget_bytes=0)
    snapshot = reader.manifests.active()
    first = reader.read_pinned(snapshot, DAY, "stocks", "exact")
    second = reader.read_pinned(snapshot, DAY, "stocks", "exact")
    assert first == second == record
    assert first is not second and reader.read_cache_stats()["record"]["entries"] == 0
    assert verified_record_file_sha256(first) == verified_record_file_sha256(second) == expected_sha
    with pytest.raises(TypeError, match="immutable"):
        first["payload"]["rows"][0]["tags"].append("changed")
    unsealed = store.read_pinned(snapshot, DAY, "stocks", "exact")
    unsealed["payload"]["rows"][0]["tags"].append("mutable")


@pytest.mark.parametrize("corruption", ["removed", "changed"])
def test_stage_news_projection_preserves_evidence_and_rejects_invalid_owner(tmp_path, corruption):
    from test_v4_native_workflows import seed_workflows
    from v4_core.api.routes_stage import _STAGE_BINDINGS_ONLY, _STAGE_READ_KINDS

    seed_workflows(tmp_path, DAY)
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    writer = NativePublications(cfg.data_dir, cfg.logs_dir)
    article = {"title": "盘前研报", "url": "https://example.test/research", "body_text": "卡莱特发布行业调研信息。",
               "published_at": f"{DAY}T07:16:38+08:00", "body_status": "ARTICLE_BODY_READ"}
    writer.publish(DAY, "research", "0900", {"market_articles": [article], "articles": [{"article_id": "full"}]},
                   input_sha256="a" * 64, observed_at=f"{DAY}T09:00:00+08:00", mode="NATURAL", run_id="fixture-news")
    writer.publish(DAY, "research", "1000", {"articles": [{"article_id": "older-schema"}]},
                   input_sha256="b" * 64, observed_at=f"{DAY}T10:00:00+08:00", mode="NATURAL", run_id="fixture-older")
    index = PublicationIndex(cfg.data_dir, cfg.logs_dir)
    index.native.enable_read_only_cache(record_budget_bytes=0)
    scope = {"kinds": _STAGE_READ_KINDS, "binding_slots": _STAGE_BINDINGS_ONLY}

    projected = workflow_reads(index, DAY, **scope, project_research_news=True)
    assert index._research_seen == {}
    full = workflow_reads(index, DAY, **scope)
    hourly = full.publication.owned["research"]["0900"]
    assert hourly["payload"]["articles"]
    assert projected.publication.owned["research"]["0900"]["payload"] == {
        "market_articles": hourly["payload"]["market_articles"],
    }
    assert projected.publication.owned["research"]["1000"]["payload"] == {}
    assert projected.publication.morning_news == full.publication.morning_news
    assert projected.publication.provenance() == full.publication.provenance()
    result = projected.stage("STAGE_0925")
    assert result == full.stage("STAGE_0925")
    assert any(row.get("news_evidence_status") == "VERIFIED_READ_ONLY_SUPPLEMENT" for row in result["rows"])
    assert projected.stage("STAGE_1545_1555") == full.stage("STAGE_1545_1555")

    record_path = (cfg.data_dir / "publications" / DAY / "research" / "0900" /
                   f"{hourly['publication_id']}.json")
    if corruption == "removed":
        record_path.unlink()
    else:
        changed = json.loads(record_path.read_bytes())
        changed["payload"]["articles"] = []
        record_path.write_text(json.dumps(changed), encoding="utf-8")
    for project in (False, True):
        with pytest.raises(PublicationUnavailable, match="NATIVE_COMPOSITE_PRODUCT_INVALID"):
            index.native.snapshot_records(DAY, **scope, project_research_news=project)
