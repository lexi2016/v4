"""Exercise r9 native stage DTOs against the actual frozen TypeScript consumer."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from v4_core.api.routes_stage import build_stage_router
from v4_core.publication_index import PublicationIndex
from v4_core.storage.db import V4Store


DAY = "2026-12-01"
COMPACT = DAY.replace("-", "")
EMPTY = "STAGE_0925"
FULL = "STAGE_1300_1315"
HK_ONLY = "STAGE_1545_1555"
BAD = "STAGE_0935_0940"
ZERO = "STAGE_0930_0935"


def _group(market, count, state):
    prefix, suffix = (600000, "SH") if market == "A" else (1000, "HK")
    length = 6 if market == "A" else 5
    return {
        "data_completeness": state,
        "cutoff_at": f"{DAY}T13:15:00+08:00",
        "gaps": [],
        "rows": [
            {"symbol": f"{prefix + i:0{length}d}.{suffix}", "name": "测试股票",
             "owner_selection_status": "WATCH_ONLY"}
            for i in range(count)
        ],
    }


@pytest.fixture
def read_client(tmp_path, monkeypatch):
    groups = {
        FULL: {"A": _group("A", 10, "PARTIAL"), "HK": _group("HK", 10, "PARTIAL")},
        HK_ONLY: {"HK": _group("HK", 10, "PARTIAL")},
        ZERO: {"A": _group("A", 0, "READY_EMPTY"), "HK": _group("HK", 0, "READY_EMPTY")},
        BAD: {"A": _group("A", 1, "PARTIAL")},
    }
    index = PublicationIndex(tmp_path / "data", tmp_path / "logs")
    with index.native.transaction():
        for stage, lanes in groups.items():
            index.native.publish(DAY, "stage", stage, {"markets": lanes}, input_sha256="a" * 64,
                                 observed_at=f"{DAY}T13:15:00+08:00", mode="NATURAL", run_id="stage-contract")
    resolve = index.resolve

    def resolve_with_corrupt_slot(day, *, publication_id=None):
        publication = resolve(day, publication_id=publication_id)
        # Exercise corruption after shared manifest resolution, within one slot's projection.
        return replace(publication, source_index={
            key: value for key, value in publication.source_index.items() if key != f"A/{BAD}"
        })

    monkeypatch.setattr(index, "resolve", resolve_with_corrupt_slot)
    app = FastAPI()
    app.include_router(build_stage_router(V4Store(tmp_path / "v4.db"), index, native=True))
    with TestClient(app) as client:
        yield client


def _read(client, endpoint, **params):
    response = client.get(f"/api/v4/workbench/{endpoint}", params={"date": COMPACT, **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_empty_and_hk_only_keep_unknown_market_count(read_client):
    for stage, state, expected_hk in ((EMPTY, "CANNOT_CONFIRM", None), (HK_ONLY, "PARTIAL_WITH_ROWS", 10)):
        result = _read(read_client, "stage", stage=stage)
        assert result["status"] == state
        assert result["selected_a_rows"] == 0
        assert result["markets"]["A"]["selected_rows"] is None
        assert result["markets"]["A"]["source_verified"] is False
        assert result["selected_hk_rows"] == expected_hk
    zero = _read(read_client, "stage", stage=ZERO)
    assert zero["markets"]["A"]["selected_rows"] == 0
    assert zero["markets"]["A"]["source_verified"] is True
    assert zero["status"] == "READY_EMPTY"


def test_bad_stage_does_not_drop_other_batch_slots(read_client):
    result = _read(read_client, "stage-batch", stages=",".join([BAD, FULL, EMPTY, HK_ONLY, ZERO]))
    assert result["status"] == "PARTIAL"
    stages = result["stages"]
    assert stages[BAD]["execution_evidence"]["cannot_confirm"] == ["STAGE_EVIDENCE_UNAVAILABLE"]
    assert stages[BAD]["selected_a_rows"] == 0
    assert stages[FULL]["selected_a_rows"] == stages[FULL]["selected_hk_rows"] == 10
    assert stages[EMPTY]["markets"]["A"]["selected_rows"] is None
    assert len(next(x["payload"]["unified_rows"] for x in result["items"] if x["stage"] == FULL)) == 20
    assert stages[HK_ONLY]["selected_hk_rows"] == 10
    ready_empty = _read(read_client, "stage-batch", stages=ZERO)
    assert ready_empty["status"] == "READY_EMPTY"


def test_frozen_consumer_accepts_candidate_and_rejects_regression(read_client):
    web = Path(__file__).resolve().parents[2] / "apps/web"
    node = shutil.which("node")
    if node is None or not (web / "node_modules/typescript").exists():
        pytest.skip("Frozen TypeScript consumer requires Node and existing web dependencies")
    stages = [EMPTY, FULL, HK_ONLY, BAD, ZERO]
    batch = _read(read_client, "stage-batch", stages=",".join(stages))
    details = {stage: _read(read_client, "stage", stage=stage) for stage in stages if stage != BAD}
    oracle = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const ts = require("typescript");
const {date, stages, batch, details} = JSON.parse(fs.readFileSync(0, "utf8"));
function load(path, resolve) {
  const mod = {exports: {}};
  const js = ts.transpileModule(fs.readFileSync(path, "utf8"),
                {compilerOptions: {module: ts.ModuleKind.CommonJS}}).outputText;
  new Function("require", "module", "exports", js)(resolve, mod, mod.exports);
  return mod.exports;
}
const noDependency = (name) => { throw Error("Unexpected dependency: " + name); };
const dependencies = new Map([
  ["../app_shell/formatters", load("src/app_shell/formatters.ts", noDependency)],
  ["./publicationPin", load("src/api/publicationPin.ts", noDependency)],
]);
const api = load("src/api/pool_stage.ts", (name) => {
  assert.ok(dependencies.has(name), "Unexpected dependency: " + name);
  return dependencies.get(name);
});
function response(body) {
  return Promise.resolve({ok: true, json: async () => body});
}
(async () => {
  global.fetch = async (route) => {
    const url = new URL(route, "http://localhost");
    return response(url.pathname.endsWith("/stage-batch") ? batch : details[url.searchParams.get("stage")]);
  };
  const timeline = await api.loadStageTimelineBatch(date, stages);
  assert.equal(timeline[stages[1]].selected_a_rows, 10);
  assert.equal(timeline[stages[2]].selected_hk_rows, 10);
  for (const stage of Object.keys(details)) await api.loadStageSnapshot(date, stage);
  batch.stages[stages[0]].selected_a_rows = null;
  details[stages[0]].selected_a_rows = null;
  await assert.rejects(api.loadStageTimelineBatch(date, stages), /响应校验失败/);
  await assert.rejects(api.loadStageSnapshot(date, stages[0]), /响应校验失败/);
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(
        [node, "-e", oracle], cwd=web, capture_output=True, text=True, timeout=15,
        input=json.dumps({"date": COMPACT, "stages": stages, "batch": batch, "details": details}),
    )
    assert result.returncode == 0, result.stderr
