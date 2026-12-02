from hashlib import sha256
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from v4_core.api.routes_workbench import build_workbench_router
from v4_core.read_models import perfect_pattern, workbench_native
from v4_core.runner.state import json_bytes

CLOSE = "2026-12-01"
DAY = "20261201"
OBSERVATION = "2026-12-02"
ROUTE = f"/api/v4/research/workbench/days/{CLOSE}"


@pytest.fixture
def shared(tmp_path, monkeypatch):
    root = tmp_path / "daily_products/a_share/perfect_pattern"
    script = b"# unchanged fixture\n"
    script_hash = sha256(script).hexdigest()
    monkeypatch.setattr(perfect_pattern, "SCRIPT_SHA", script_hash)
    monkeypatch.setenv(perfect_pattern.ROOT_ENV, str(root))

    def publish(report=b"# day\n", *, date_fallback=False):
        row = {"code": "600173.SH", "name": "待核 <script>", "risk_status": "UNKNOWN", "tier": "CORE_LE35",
               "white_vs_yellow": "W<Y", **dict.fromkeys(perfect_pattern.NUMBERS, 0.1)}
        result = {**perfect_pattern.SAFETY, "task": "ACT084-05", "requested_date": DAY, "used_date": DAY,
                  "date_fallback": date_fallback, "script_sha256": script_hash, "status": "PARTIAL",
                  "source": {"date": DAY, "generation_id": "a" * 64, "input_sha256": "b" * 64,
                             "next_trading_session": OBSERVATION.replace("-", "")},
                  "groups": {"matches": [], "unknown": [row], "excluded": []},
                  "coverage": {"exact_date_sh_sz_stocks": 50, "risk_cleared": 0, "matches_core": 0,
                               "matches_reserve": 0, "risk_unknown": 1, "risk_excluded": 0},
                  "risk_evidence": {"close_date": DAY, "status": "NOT_AVAILABLE"}}
        originals = {"report": report, "result": json_bytes(result), "script": script}
        names = {"report": f"DAILY_RADAR_{DAY}.md", "result": f"DAILY_RADAR_{DAY}.json", "script": "daily_perfect_radar.py"}
        refs = {k: {"name": names[k], "bytes": len(raw), "sha256": sha256(raw).hexdigest()} for k, raw in originals.items()}
        version = sha256(json_bytes(refs)).hexdigest()
        directory = root / DAY / version
        directory.mkdir(parents=True)
        for kind, raw in originals.items():
            (directory / names[kind]).write_bytes(raw)
        view = {**perfect_pattern.SAFETY, "schema": perfect_pattern.SCHEMA, "close_date": CLOSE,
                "observation_date": OBSERVATION, "status": "PARTIAL", "source_generation": "a" * 64,
                "input_sha256": "b" * 64, "risk_status": "NOT_AVAILABLE",
                "counts": {"core": 0, "reserve": 0, "risk_unknown": 1, "risk_excluded": 0, "trend_up": 0, "scanned": 50}}
        manifest = {"files": refs, "version": version, "view": view, "input_key": "c" * 64, "origin": "A_DAILY_POST_CLOSE"}
        (root / DAY / "latest.json").write_bytes(json_bytes(manifest))
        return directory, refs, originals

    return root, publish


@pytest.fixture
def client(tmp_path, monkeypatch):
    day = {"source_date": CLOSE, "observation_date": OBSERVATION, "rows": [], "materials": [],
           "formula_groups": {"group_counts": {"b23_entry": 0, "pb2_confirm": 0}}}
    monkeypatch.setattr(workbench_native, "read_workbench", lambda *args: {"fixture": True})
    monkeypatch.setattr(workbench_native, "day_view", lambda record: day)

    def connect():
        app = FastAPI()
        fake_store = SimpleNamespace(db_path=tmp_path / "db.sqlite3", get_slot_executions=lambda day: [])
        app.include_router(build_workbench_router(fake_store, default_ui_compat=True))
        return TestClient(app)

    return connect


def test_shared_group_enriches_frozen_ui_and_exports_exact_originals(shared, client):
    _, publish = shared
    _, refs, originals = publish()
    with client() as api:
        day = api.get(ROUTE).json()
        assert day["formula_groups"]["group_counts"] == {"b23_entry": 0, "pb2_confirm": 0}
        material, = day["materials"]
        assert material["label"] == "完美图形选股 · 0核心 / 0备选 / 1待核"
        assert material["url"] == f"{ROUTE}/perfect-pattern?observation_date={OBSERVATION}"
        nodes = api.get("/api/v4/research/workbench/workflow-contract", params={"source_date": CLOSE})
        node, = nodes.json()["time_contract"]["nodes"]
        assert day["rows"] == [] and node["label_zh"] == material["label"] and node["materials"] == [material]
        assert node["execution_status"] == "共享研究资料（不作调度回执）"
        page = api.get(material["url"])
        assert page.status_code == 200
        assert "风险待核 · 1" in page.text and "600173.SH" in page.text
        assert "<script>" not in page.text and "&lt;script&gt;" in page.text
        for kind, raw in originals.items():
            ref = refs[kind]
            url = f"{ROUTE}/perfect-pattern/original/{kind}?sha256={ref['sha256']}"
            assert url in page.text
            original = api.get(url)
            assert original.content == raw
            assert original.headers["content-disposition"] == f'attachment; filename="{ref["name"]}"'
        assert api.get(f"{ROUTE}/perfect-pattern?observation_date=2026-12-03").status_code == 404


def test_old_sha_does_not_follow_late_risk_republication(shared, client):
    _, publish = shared
    _, old, _ = publish()
    _, new, originals = publish(b"# republished\n")
    url = f"{ROUTE}/perfect-pattern/original/report"
    with client() as api:
        assert api.get(url).status_code == 422
        assert api.get(url, params={"sha256": old["report"]["sha256"]}).status_code == 412
        assert api.get(url, params={"sha256": new["report"]["sha256"]}).content == originals["report"]


def test_tamper_symlink_and_fallback_keep_existing_day(shared, client):
    root, publish = shared
    directory, refs, _ = publish()
    report = directory / refs["report"]["name"]
    detached = root / "detached.md"
    report.rename(detached)
    report.symlink_to(detached)
    with client() as api:
        day = api.get(ROUTE).json()
        assert day["materials"][0]["label"].endswith("CANNOT_CONFIRM")
        assert day["formula_groups"]["group_counts"] == {"b23_entry": 0, "pb2_confirm": 0}
        assert api.get(day["materials"][0]["url"]).status_code == 404
        report.unlink()
        report.write_bytes(b"# bad\n")
        assert api.get(day["materials"][0]["url"]).status_code == 404
        publish(date_fallback=True)
        assert api.get(day["materials"][0]["url"]).status_code == 404


def test_missing_or_outdated_configuration_is_fail_closed(client, monkeypatch):
    monkeypatch.delenv(perfect_pattern.ROOT_ENV, raising=False)
    assert perfect_pattern.root_path("relative/daily_products/a_share/perfect_pattern") is None
    assert perfect_pattern.root_path("//owner/daily_products/a_share/perfect_pattern") is None
    assert perfect_pattern.root_path("/owner/../daily_products/a_share/perfect_pattern") is None
    assert perfect_pattern.root_path("/owner/daily_products/a_share/perfect_pattern/other") is None
    with client() as api:
        assert api.get(ROUTE).json()["materials"] == []
        assert "CANNOT_CONFIRM" in api.get(f"{ROUTE}/perfect-pattern").text


def test_adjacent_pattern_attestation_is_bound_to_exact_composite_and_daily_owner(shared, tmp_path):
    from test_v4_act032p_composite import workbench
    from v4_core.api.app import create_app
    from v4_core.config import V4Config
    from v4_core.publications import NativePublications

    root, publish = shared
    _, refs, original = publish()
    proof = perfect_pattern.read(root, CLOSE, OBSERVATION)
    ref = {"publication_version": proof["manifest"]["version"], "sha256": refs["result"]["sha256"]}
    attestation = perfect_pattern.attest(proof, ref)
    cfg = V4Config.from_env(tmp_path / "isolated", api_port=18874, enable_native_workflows=True)
    native = NativePublications(cfg.data_dir, cfg.logs_dir)
    daily = workbench(native)
    old = native.manifests.active().publication_id
    immutable = native.root / "publications" / CLOSE / "workbench/daily" / f"{daily['publication_id']}.json"
    original_daily_bytes = immutable.read_bytes()
    adjoin = {"schema": perfect_pattern.ATTESTATION_SCHEMA, "source_date": CLOSE, "observation_date": OBSERVATION,
              "workbench_publication_id": daily["publication_id"], "workbench_input_sha256": daily["input_sha256"],
              "source_ref": ref, "perfect_pattern_binding": attestation}
    app = create_app(cfg, default_ui_compat=True)
    meta_url = "/api/v4/research/workbench/perfect-pattern"
    query = {"close_date": CLOSE, "observation_date": OBSERVATION}
    with TestClient(app) as api:
        assert api.get(meta_url, params={**query, "revision": old}).json()["status"] == "CANNOT_CONFIRM"
        for invalid, hour in (({**adjoin, "workbench_input_sha256": "0" * 64}, 18), (adjoin, 19)):
            native.publish(CLOSE, "workbench", perfect_pattern.ATTESTATION_SLOT, invalid,
                           input_sha256=ref["sha256"], observed_at=f"{CLOSE}T{hour}:00:00+08:00",
                           mode="BACKFILL", run_id=f"proof-{hour}")
            if hour == 18:
                assert api.get(meta_url, params=query).json()["status"] == "CANNOT_CONFIRM"
        healthy = native.manifests.active().publication_id
        assert api.get(meta_url, params=query).json()["revision"] == healthy
        assert api.get(meta_url, params={**query, "revision": old}).json()["status"] == "CANNOT_CONFIRM"
        assert api.get(meta_url, params={**query, "revision": daily["publication_id"]}).json()["status"] == "CANNOT_CONFIRM"
        assert api.get(meta_url, params={**query, "revision": "0" * 64}).status_code == 404
        (root / DAY / "latest.json").write_text("{}", encoding="utf-8")
        for kind, raw in original.items():
            path = ROUTE + f"/perfect-pattern/original/{kind}"
            assert api.get(path, params={"sha256": refs[kind]["sha256"], "revision": healthy}).content == raw
            assert api.get(path, params={"sha256": "0" * 64, "revision": healthy}).status_code == 412
        workbench(native, name="replacement day", hour=20)
        assert api.get(meta_url, params=query).json()["status"] == "CANNOT_CONFIRM"
        assert api.get(meta_url, params={**query, "revision": healthy}).json()["revision"] == healthy
        assert immutable.read_bytes() == original_daily_bytes
        snapshot = native.manifests.resolve(healthy)
        key = f"{CLOSE}/workbench/{perfect_pattern.ATTESTATION_SLOT}"
        attachment_path = native.root / "publications" / key / f"{snapshot.references[key]}.json"
        attachment_path.write_bytes(attachment_path.read_bytes() + b"\n")
        assert api.get(meta_url, params={**query, "revision": healthy}).json()["status"] == "CANNOT_CONFIRM"
