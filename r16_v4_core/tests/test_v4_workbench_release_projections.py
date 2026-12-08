from hashlib import sha256
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from v4_core.api.routes_workbench import build_workbench_router
from v4_core.read_models import workbench_native
from v4_core.runner.state import json_bytes


def test_manifest_release_projection_is_relative_sealed_and_not_date_hardcoded(tmp_path):
    root = tmp_path / "relocated-release"
    (root / "assets").mkdir(parents=True)
    roles = {"original_display": "original-display-any-date.json", "original_scores": "scores-any-date.json"}
    headers, registrations = {}, {}
    for role, name in roles.items():
        header = {"schema": f"v4.workbench_bound_{'original_display' if role == 'original_display' else 'original_score_projection'}.v1",
                  "source_date": "2026-12-15"}
        headers[role] = header
        relative = f"assets/{name}"
        raw = json_bytes({**header, "members": {"600001.SH": {"value": 0}}})
        (root / relative).write_bytes(raw)
        registrations[role] = {"path": relative, "sha256": sha256(raw).hexdigest()}

    loaded = workbench_native.WorkbenchReleaseProjections(root, registrations)
    for role, header in headers.items():
        assert loaded.read_member(role, header, "600001.SH") == (header, {"value": 0})
        assert loaded.reference(role, header)["sha256"] == registrations[role]["sha256"]
        assert loaded.reference(role, {**header, "source_date": "2026-12-16"}) is None
        (root / registrations[role]["path"]).write_bytes(b"{}")
        with pytest.raises(ValueError):
            loaded.read_member(role, header, "600001.SH")

    with pytest.raises(ValueError):
        workbench_native.WorkbenchReleaseProjections(root, {"original_display": {"path": "../other.json", "sha256": "a" * 64}})
    with pytest.raises(ValueError):
        workbench_native.WorkbenchReleaseProjections(root, {"original_display": {"path": str(root / "assets/x"), "sha256": "a" * 64}})


def test_release_projections_are_excluded_from_owner_only_workbench_urls(tmp_path, monkeypatch):
    owner_id = "a" * 64
    release = object()
    record = {"kind": workbench_native.KIND}

    def bind_workbench(native, day, revision):
        return SimpleNamespace(record=record, requested_owner_id=owner_id if revision == owner_id else None)

    def observed(release_projections):
        return {"release_bound": release_projections is release}

    monkeypatch.setattr(workbench_native, "bind_workbench", bind_workbench)
    monkeypatch.setattr(workbench_native, "day_view", lambda record, binding, projections: observed(projections))
    monkeypatch.setattr(workbench_native, "native_daily_chart",
                        lambda root, record, symbol, limit, binding, projections: observed(projections))
    monkeypatch.setattr(workbench_native, "single_research_view",
                        lambda record, symbol, binding, projections: observed(projections))
    app = FastAPI()
    index = SimpleNamespace(native=SimpleNamespace(root=tmp_path, manifests=SimpleNamespace(claimed=lambda: True)))
    app.include_router(build_workbench_router(SimpleNamespace(db_path=tmp_path / "test.sqlite"), index,
                                            default_ui_compat=True, workbench_release_projections=release))
    base = "/api/v4/research/workbench/days/2026-12-15"
    with TestClient(app) as client:
        for suffix in ("", "/formula-daily-k/600001.SH", "/single-research/600001.SH"):
            assert client.get(base + suffix).json() == {"release_bound": True}
            assert client.get(base + suffix, params={"revision": owner_id}).json() == {"release_bound": False}


def test_projected_member_reads_do_not_reload_the_signed_bundle(tmp_path, monkeypatch):
    path = tmp_path / "assets" / "display.json"
    path.parent.mkdir()
    header = {"schema": "v4.workbench_bound_original_display.v1", "source_date": "2026-12-15"}
    members = {"600001.SH": {"text": "甲", "implied": [1]}, "600002.SH": {"text": "乙", "implied": [2]}}
    raw = json_bytes({**header, "members": members})
    path.write_bytes(raw)
    calls = []
    read = workbench_native.read_json_file

    def observed(root, relative):
        calls.append((root, relative))
        return read(root, relative)

    monkeypatch.setattr(workbench_native, "read_json_file", observed)
    projections = workbench_native.WorkbenchReleaseProjections(tmp_path, {
        "original_display": {"path": "assets/display.json", "sha256": sha256(raw).hexdigest()},
    })
    for symbol, expected in members.items():
        role_header, value = projections.read_member("original_display", header, symbol)
        assert role_header == header
        assert value == expected
        value["implied"].append(-1)
        assert projections.read_member("original_display", header, symbol)[1] == expected
    assert len(calls) == 1
    assert projections.read_member("original_display", header, "600003.SH") is None
    assert projections.read_member("original_display", {**header, "source_date": "2026-12-16"}, "600001.SH") is None

    path.write_bytes(raw.replace(b"[1]", b"[2]"))
    assert projections.reference("original_display", header) is None
    with pytest.raises(ValueError, match="SHA_MISMATCH"):
        projections.read_member("original_display", header, "600001.SH")
