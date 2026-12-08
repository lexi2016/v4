from hashlib import sha256
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from v4_core.api.routes_workbench import build_workbench_router
from v4_core.read_models import workbench_native
from v4_core.publications import _SealedRecord
from v4_core.runner.a_daily_verified_backfill import BACKFILL_ROLE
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


@pytest.mark.parametrize("tampered_input", ["staged", "authority", "backfill"])
def test_chart_authority_reuses_only_exact_unchanged_files(tmp_path, monkeypatch, tampered_input):
    day, observed = "2026-12-07", "2026-12-08"
    generation, input_digest = "a" * 64, "b" * 64

    def write(kind, body):
        raw = json_bytes(body)
        digest = sha256(raw).hexdigest()
        parent = tmp_path / "native_inputs" / day / kind
        if kind == "authority":
            parent /= generation
        parent.mkdir(parents=True, exist_ok=True)
        relative = (parent / f"{digest}.json").relative_to(tmp_path)
        (tmp_path / relative).write_bytes(raw)
        return relative, digest

    backfill_path, backfill_digest = write("authority", {"kind": "backfill", "test": "A"})
    manifest = {"kind": "manifest", "members": {"600001.SH": {"test": "A"}}}
    authority_path, authority_digest = write("authority", manifest)
    panel = {"generation": generation, "input_sha256": input_digest, "sha256": authority_digest}
    evidence = {"authority_panel": panel, "observation_date": observed,
                "source_refs": {BACKFILL_ROLE: {"sha256": backfill_digest}},
                "history_price_basis": "QFQ_ASOF_20261207", "history_volume_basis": "QFQ_EVENT_VOLUME"}
    staged_path, staged_digest = write("staged", {**evidence, "schema": workbench_native.MANAGED_SCHEMA})
    raw_record = {"trade_date": day, "publication_id": "d" * 64, "input_sha256": staged_digest, "payload": evidence}
    record = _SealedRecord(raw_record, sha256(json_bytes(raw_record)).hexdigest())
    projections = workbench_native.WorkbenchReleaseProjections(tmp_path, {})
    read = workbench_native.read_json_file
    verified_reads = []

    def tracked_read(root, path):
        verified_reads.append(path)
        return read(root, path)

    def verify_test_authority(root, source_day, observation, staged):
        assert (source_day, observation) == (day, observed)
        proof, observed_manifest = tracked_read(root, authority_path)
        _, observed_backfill = tracked_read(root, backfill_path)
        if observed_manifest != staged["authority_panel"]["sha256"] or observed_backfill != backfill_digest:
            raise ValueError("PINNED_TEST_AUTHORITY_SHA_MISMATCH")
        return proof

    monkeypatch.setattr(workbench_native, "read_json_file", tracked_read)
    monkeypatch.setattr(workbench_native, "read_authority_manifest", verify_test_authority)
    assert projections.chart_authority(tmp_path, record) == (manifest, panel)
    second_manifest, second_panel = projections.chart_authority(tmp_path, record)
    assert (second_manifest, second_panel) == (manifest, panel)
    second_panel["sha256"] = "mutating a response cannot change cached bindings"
    assert projections.chart_authority(tmp_path, record) == (manifest, panel)
    assert verified_reads == [staged_path, authority_path, backfill_path]
    target = tmp_path / {"staged": staged_path, "authority": authority_path, "backfill": backfill_path}[tampered_input]
    original, identity = target.read_bytes(), target.stat()
    changed = original[:-1] + b" "
    assert changed != original and len(changed) == len(original)
    target.write_bytes(changed)
    os.utime(target, ns=(identity.st_atime_ns, identity.st_mtime_ns))
    assert target.stat().st_mtime_ns == identity.st_mtime_ns
    with pytest.raises(ValueError, match="AUTHORITY_UNBOUND|AUTHORITY_SHA_MISMATCH"):
        projections.chart_authority(tmp_path, record)
