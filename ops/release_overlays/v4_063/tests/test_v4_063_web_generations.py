from datetime import datetime

from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.publication_index import PublicationIndex


def test_unfingerprinted_static_assets_revalidate(tmp_path):
    cfg = V4Config.from_env(tmp_path / "api", api_port=18874, enable_native_workflows=True)
    panel = tmp_path / "panel"
    panel.mkdir()
    assets = tmp_path / "dist" / "assets"
    assets.mkdir(parents=True)
    (panel / "workbench.js").write_text("initial")
    (assets / "theme.css").write_text("initial")
    (assets / "main-Bw1aOX3K.css").write_text("initial")
    app = create_app(config=cfg, default_ui_compat=True, web_dist=assets.parent, research_panel_root=panel)
    with TestClient(app) as client:
        for path, file in (("/research-panel/workbench.js", panel / "workbench.js"),
                           ("/assets/theme.css", assets / "theme.css")):
            original = client.get(path)
            assert original.status_code == 200
            assert original.headers["Cache-Control"] == "no-cache"
            cached = client.head(path, headers={"If-None-Match": original.headers["ETag"]})
            assert cached.status_code == 304
            assert cached.headers["Cache-Control"] == "no-cache"
            file.write_text("different generation")
            refreshed = client.get(path, headers={"If-None-Match": original.headers["ETag"]})
            assert refreshed.status_code == 200
            assert refreshed.text == "different generation"
            assert refreshed.headers["Cache-Control"] == "no-cache"
        assert "cache-control" not in client.get("/assets/main-Bw1aOX3K.css").headers


def test_bjt_midnight_and_same_day_generation_changes(tmp_path, monkeypatch):
    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    now = datetime.fromisoformat("2026-12-11T15:59:59+00:00")
    index = PublicationIndex(cfg.data_dir, cfg.logs_dir, clock=lambda: now)
    for day in ("2026-12-11", "2026-12-12"):
        index.native.publish(day, "research", "0900", {**SAFE}, input_sha256="a" * 64,
                             observed_at=f"{day}T09:00:04+08:00", mode="NATURAL", run_id=f"run-{day}")
    identity = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "release_manifest_sha256": "b" * 64}
    app = create_app(config=cfg, publication_index=index, default_ui_compat=True, runtime_identity=identity)
    path = "/api/v1/runs/date-list"
    with TestClient(app) as client:
        dec11 = client.get(path)
        assert dec11.headers["Cache-Control"] == "no-store"
        assert dec11.json()["navigation_date"] == dec11.json()["selected_date"] == "20261211"
        now = datetime.fromisoformat("2026-12-11T16:00:00+00:00")
        dec12 = client.get(path).json()
        assert dec12["navigation_date"] == dec12["selected_date"] == "20261212"
        assert dec12["calendar_generation"] != dec11.json()["calendar_generation"]
        assert dec12["publication_id"] == dec11.json()["publication_id"]
        assert dec12["stage_dates"] == []
        routes = "v4_core.api.routes_review"
        monkeypatch.setattr(f"{routes}.read_intraday_quote_fallback_receipt",
                            lambda *_: {"status": "READY"})
        monkeypatch.setattr(f"{routes}.read_a_stage_fallback_selection", lambda *_: True)
        fallback = client.get(path).json()
        assert fallback["stage_dates"] == ["20261212"]
        assert fallback["publication_id"] == dec12["publication_id"]
        assert fallback["calendar_generation"] != dec12["calendar_generation"]
        assert dec12["display_generation"] == "b" * 64
        identity["release_manifest_sha256"] = "c" * 64
        changed = client.get(path).json()
        assert changed["selected_date"] == "20261212"
        assert changed["display_generation"] == "c" * 64
        assert client.get(path, params={"date": "20261211"}).json()["selected_date"] == "20261211"


def test_sealed_navigation_changes_only_owner_entry(tmp_path):
    import hashlib
    import json
    import os
    from pathlib import Path
    from types import SimpleNamespace

    import pytest

    from v4_core.api.navigation_bundle import build_navigation_bundle

    static_env = os.environ.get("V4_063_FRONTEND_ROOT")
    if not static_env:
        pytest.skip("requires the sealed 9A frontend base")
    root = Path(static_env)
    dist = root / "dist"
    facts = json.loads((root / "identity.json").read_bytes())
    base_path = facts["frontend_script"]
    base = (dist / base_path.lstrip("/")).read_bytes()
    index = (dist / "index.html").read_bytes()
    index_sha = facts["files"]["dist/index.html"]["sha256"]
    bundle = build_navigation_bundle(base, index, base_path, index_sha)
    with pytest.raises(ValueError, match="ACT032_NAVIGATION_BASE_SHA_MISMATCH"):
        build_navigation_bundle(base + b"\n", index, base_path, index_sha)
    with pytest.raises(ValueError, match="ACT032_NAVIGATION_INDEX_SHA_MISMATCH"):
        build_navigation_bundle(base, index + b"\n", base_path, index_sha)
    assert bundle.index.replace(bundle.path, base_path).encode() == index

    cfg = V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)
    identity = {"status": "MANIFEST_EXECUTION_FILES_VERIFIED", "pid": os.getpid(),
                "script_path": base_path, "bundle_sha256": facts["frontend_sha256"],
                "candidate_commit_sha": "a" * 40, "release_manifest_sha256": "b" * 64}
    app = create_app(config=cfg, web_dist=dist, runtime_identity=identity, default_ui_compat=True,
                     same_source_replay=SimpleNamespace(root=tmp_path), read_only_replay=True,
                     navigation_bundle=bundle)
    with TestClient(app) as client:
        index_response = client.get("/")
        assert index_response.status_code == 200
        assert bundle.path in index_response.text
        assert base_path not in index_response.text
        overlay = client.get(bundle.path)
        assert overlay.status_code == 200
        assert hashlib.sha256(overlay.content).hexdigest() == bundle.sha256
        head = client.head(bundle.path, headers={"Accept-Encoding": "identity"})
        assert head.status_code == 200
        assert int(head.headers["Content-Length"]) == len(bundle.body)
        assert client.get(base_path).content == base
        served_identity = client.get("/api/v4/runtime-graph/frontend-build").json()
        assert served_identity["script_path"] == bundle.path
        assert served_identity["bundle_sha256"] == bundle.sha256
    assert (dist / "index.html").read_bytes() == index
