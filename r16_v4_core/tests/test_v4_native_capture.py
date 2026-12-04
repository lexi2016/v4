"""Capture and exact stock evidence boundary tests. All sources here are fixtures."""
import ast
import base64
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from threading import Thread
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.native_stock_evidence import validate_asset, validate_position
from v4_core.contracts.workflows import SAFE
from v4_core.publications import NativePublications
from v4_core.read_models.workbench_native import observations_view
from v4_core.runner import native_capture
from v4_core.runner import native_source_capture
from v4_core.runner.native_market_context import _us_benchmarks
from v4_core.runner.zsxq_capture import capture_for_next_research_window
from v4_core.runner.state import json_bytes
from v4_core.runner.workflow_owner import WorkflowOwner

DAY = "2026-11-30"
OBSERVED = "2026-11-30T20:17:35.486826+08:00"
SOURCE = "2026-11-30T16:07:55+08:00"
NOW = datetime.fromisoformat("2026-11-30T21:16:00+08:00")
SYMBOL = "07688.HK"
HOME_CONFIG = {"api_port": 18874, "enable_native_workflows": True}


@pytest.fixture
def cfg(capture_home):
    return V4Config.from_env(capture_home, **HOME_CONFIG)


def quote_stock():
    return {"symbol": SYMBOL, "market": "HK", "name": "Quote fixture",
            "evidence_scope": "POST_CLOSE_QUOTE_OBSERVATION", "last_price": 12.4,
            "quote_retrieved_at": OBSERVED, "quote_update_time": "2026-11-30 16:07:55",
            "source_observed_at": SOURCE, "source": "FUTU_OPEND_GET_MARKET_SNAPSHOT"}


def member(rows=None):
    return {"trade_date": DAY, "role": "stocks/exact", "observed_at": OBSERVED, "source_timestamp": SOURCE,
            "capture_mode": "REAL_OBSERVATION", "rows": [quote_stock()] if rows is None else rows, **SAFE}


def test_source_staging_commits_index_last_and_keeps_exact_torn_preimage(cfg, monkeypatch):
    role = "research/2200"
    stamp = f"{DAY}T22:00:00+08:00"
    original = json_bytes({"role": role, "trade_date": DAY, "capture_mode": native_capture.REAL_CAPTURE,
                           "fixture": False, "observed_at": stamp, "source_timestamp": stamp, **SAFE})
    root = native_source_capture._staged_root(cfg.base_dir, DAY)
    canonical = native_source_capture._canonical_payload(original, role, DAY)
    digest = sha256(canonical).hexdigest()
    member_path = root / (digest + ".json")
    torn = canonical[:20]
    member_path.write_bytes(torn)
    publish = native_source_capture.publish_bytes

    # The archived fragment itself is a prefix and is not parseable JSON.
    def interrupt_index(path, data, **kwargs):
        if path.parent == root and path != member_path:
            raise OSError("controlled interruption before index")
        return publish(path, data, **kwargs)

    monkeypatch.setattr(native_source_capture, "publish_bytes", interrupt_index)
    with pytest.raises(OSError, match="controlled interruption"):
        native_source_capture.stage_sources(cfg.base_dir, DAY, {role: original})
    assert {path.name for path in root.glob("*.json")} == {member_path.name}
    assert member_path.read_bytes() == canonical
    assert next((root / ".torn").iterdir()).read_bytes() == torn

    monkeypatch.setattr(native_source_capture, "publish_bytes", publish)
    result = native_source_capture.stage_sources(cfg.base_dir, DAY, {role: original})
    index = root / f"{result['pin']}.json"
    inode = index.stat().st_ino
    assert json.loads(index.read_bytes())["sources"][role]["sha256"] == digest
    assert native_source_capture.stage_sources(cfg.base_dir, DAY, {role: original}) == result
    assert index.stat().st_ino == inode


@pytest.mark.parametrize("phase", ["snapshot", "close"])
def test_timed_out_stage_worker_is_killed_reaped_and_cannot_reply(tmp_path, phase):
    child = """
import os,sys,time
from pathlib import Path
assert sys.stdin.buffer.read() == b'bounded-input'
Path('started').write_text(f'{os.getpid()}:{sys.argv[1]}')
time.sleep(5)
Path('reply.json').write_text('must-never-exist')
"""
    with pytest.raises(native_capture._SnapshotBudgetExhausted) as captured:
        native_capture._wait_stage_child([sys.executable, "-IBS", "-c", child, phase], b"bounded-input",
                                         cwd=tmp_path, env={}, budget=0.5)
    failure = captured.value
    assert (failure.worker_reaped, failure.worker_still_running) == (True, False)
    assert (tmp_path / "started").read_text() == f"{failure.worker_pid}:{phase}"
    with pytest.raises(ChildProcessError):
        os.waitpid(failure.worker_pid, os.WNOHANG)
    with pytest.raises(ProcessLookupError):
        os.kill(failure.worker_pid, 0)
    assert not (tmp_path / "reply.json").exists()


@pytest.mark.parametrize(
    ("role", "clock", "reason"),
    [
        ("STAGE_0930_0935", "09:35", "FUTU_STAGE_PREEXISTING_ENTITLEMENT_UNBOUND"),
        ("STAGE_0935_0940", "09:40", "FUTU_STAGE_PREEXISTING_ENTITLEMENT_UNBOUND"),
        ("STAGE_0940_0945", "09:45", "FUTU_STAGE_PREEXISTING_ENTITLEMENT_UNBOUND"),
        ("STAGE_0945_1030", "10:30", "FUTU_STAGE_PREEXISTING_ENTITLEMENT_UNBOUND"),
        ("STAGE_1300_1315", "13:15", "FUTU_STAGE_PREEXISTING_ENTITLEMENT_UNBOUND"),
        ("STAGE_1445_1500", "15:00", "NATIVE_STAGE7_PRIMARY_PLAN_REFERENCE_UNBOUND"),
        ("STAGE_0925", "09:25", "FUTU_STAGE_WORKER_ROLE_UNBOUND"),
        ("STAGE_1545_1555", "15:55", "FUTU_STAGE_WORKER_ROLE_UNBOUND"),
    ],
)
def test_032w_dated_worker_grants_do_not_override_missing_provenance(tmp_path, monkeypatch, role, clock, reason):
    day = "2026-12-07"
    granted_roles = [f"stage/{key}" for key in (
        "STAGE_0930_0935", "STAGE_0935_0940", "STAGE_0940_0945",
        "STAGE_0945_1030", "STAGE_1300_1315", "STAGE_1445_1500",
    )]
    monkeypatch.setattr(native_capture.sys, "platform", "darwin")
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", "a" * 64)
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", "b" * 40)
    monkeypatch.setattr(native_capture, "futu_stage_worker_runtime_ready", lambda: True)
    monkeypatch.setattr(native_capture, "_read_local", lambda *_: b"{}")
    monkeypatch.setattr(native_capture, "pinned_capture_roles", lambda *_: {day: granted_roles})
    monkeypatch.setattr(native_capture, "pinned_futu_stage_policy", lambda *_: {
        "stage_roles_by_date": {day: granted_roles},
    })
    monkeypatch.setattr(native_capture, "_file_sha", lambda *_: pytest.fail("Worker boundary reached"))
    monkeypatch.setattr(native_capture.subprocess, "Popen", lambda *_a, **_k: pytest.fail("Provider worker launched"))

    request = {"day": day, "role": f"stage/{role}", "scheduled_for": f"{day}T{clock}:00+08:00"}
    with pytest.raises(ValueError, match=f"^{reason}$"):
        native_capture._sealed_stage_pull(SimpleNamespace(base_dir=tmp_path), request, budget=1)


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Seatbelt")
@pytest.mark.parametrize("request_matches", [True, False])
def test_sealed_stage_accepts_only_reaped_request_bound_reply(cfg, monkeypatch, tmp_path, request_matches):
    release, sdk = tmp_path.resolve() / "release", tmp_path.resolve() / "sdk"
    release.mkdir()
    sdk.mkdir()
    worker = release / "worker.py"
    worker.write_text("""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

_, _, _, work, request_sha, seal = sys.argv
request = sys.stdin.buffer.read()
assert sha256(request).hexdigest() == request_sha
assert Path(work) == Path.cwd()
body = json.loads(request)
reply = {
    'schema': body['schema'], 'request_sha256': request_sha if body['matches'] else '0' * 64,
    'release_manifest_sha256': seal, 'pid': os.getpid(), 'sdk_close_returned': True,
    'result': {'controlled_fixture': True}, **body['safety'],
}
Path('reply.json').write_text(json.dumps(reply))
""")
    monkeypatch.setattr(native_capture, "_stage_worker_binding", lambda _cfg, _request: (
        release, worker, Path(sys.executable).resolve(), Path("/usr/bin/sandbox-exec"),
        sdk, (tmp_path.resolve() / "protected",), (), "a" * 64, None,
    ))
    request = {"schema": native_capture._FUTU_WORKER_WIRE, "matches": request_matches, "safety": SAFE}
    if request_matches:
        result, execution = native_capture._sealed_stage_pull(cfg, request, 5)
        assert result == {"controlled_fixture": True}
        assert execution["reaped"] and execution["sdk_close_returned"]
        pid = execution["pid"]
    else:
        with pytest.raises(native_capture._SnapshotWorkerFailed, match="RESULT_UNBOUND") as captured:
            native_capture._sealed_stage_pull(cfg, request, 5)
        pid = captured.value.pid
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
    assert not list((cfg.data_dir / "futu_stage_acquisition").glob("stage-*"))


def stage(cfg, body=None, *, index_change=None, relative="capture.json", digest=None):
    staged = cfg.data_dir / "native_inputs" / DAY / "staged"
    staged.mkdir(parents=True, exist_ok=True)
    raw = json_bytes(body if body is not None else member())
    path = staged / relative
    if path.is_relative_to(staged) and ".." not in path.parts and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    index = {"schema": native_capture.STAGING_SCHEMA, "trade_date": DAY, "capture_owner": "test-source-owner",
             "capture_mode": "REAL_OBSERVATION",
             "sources": {"stocks/exact": {"path": relative, "sha256": digest or sha256(raw).hexdigest()}}, **SAFE}
    if index_change:
        index.update(index_change)
    encoded = json_bytes(index)
    pin = sha256(encoded).hexdigest()
    (staged / f"{pin}.json").write_bytes(encoded)
    return pin, raw


def capture(cfg, pin, **kwargs):
    return native_capture.collect_native_inputs(cfg, DAY, staged_pin=pin, clock=lambda: NOW, **kwargs)


def test_futunn_us_benchmarks_require_exact_provider_close_and_calendar(cfg):
    day = "2026-12-01"
    recorded = f"{day}T10:55:00+08:00"
    close = "2026-11-30T16:00:00-05:00"
    staged = cfg.data_dir / "native_inputs" / day / "staged"
    staged.mkdir(parents=True)

    def reference(name, content, url):
        (staged / name).write_bytes(content)
        return {"path": name, "sha256": sha256(content).hexdigest(), "recorded_at": recorded, "source_url": url}

    calendar = reference("calendar.json", b"hours-calendars: Core Trading Session: 9:30 a.m. to 4:00 p.m. ET",
                         "https://www.nyse.com/trade/hours-calendars")
    calendar["session_close_at"] = close
    benchmarks = {}
    for symbol, last, prior, change in ((".DJI", 50823.73, 50774.94, "+0.10%"),
                                         (".SPX", 7344.73, 7297.49, "+0.65%"),
                                         (".IXIC", 24479.21, 24129.50, "+1.45%")):
        quote = {"stockCode": symbol, "marketLabel": "US", "time": int(datetime.fromisoformat(close).timestamp() * 1000),
                 "priceNominal": str(last), "priceLastClose": str(prior), "changeRatio": change}
        state = {"stock_info": {"stockCode": symbol, "marketLabel": "US"}, "index_quote": {"indexQuotes": [quote]}}
        page = "已收盘 window.__INITIAL_STATE__=".encode() + json_bytes(state)
        benchmarks[symbol] = reference(f"{symbol.lstrip('.')}.json", page, f"https://www.futunn.com/index/{symbol}-US")
    sources = {"calendar": calendar, "benchmarks": benchmarks}
    input_ref = {"path": "/input.json", "sha256": "a" * 64}
    now = datetime.fromisoformat(recorded)
    bound = _us_benchmarks(staged, day, sources, now, input_ref)
    assert bound["session_close_at"] == close and bound["us_session_date"] == "20261130"
    assert [row["change_pct"] for row in bound["rows"]] == [0.10, 0.65, 1.45]
    benchmarks[".DJI"]["source_url"] = "https://finance.yahoo.com/quote/%5EDJI"
    with pytest.raises(ValueError, match="MARKET_CONTEXT_US_FUTU_SOURCE_INVALID"):
        _us_benchmarks(staged, day, sources, now, input_ref)


def test_workbench_observation_dto_rounds_the_frozen_quote_field():
    day = {"source_date": "2026-11-30", "observation_date": "2026-12-01", "generation": "a" * 64,
           "input_sha256": "b" * 64, "numeric_manifest": {}, "scope_count": 4}
    rows = [
        {"symbol": "688050.SH", "change_percent_source": -1.4965001206854844},
        {"symbol": "688036.SH", "change_percent_source": -1.6420094293610799},
        {"symbol": "002694.SZ", "change_percent_source": 0.0},
        {"symbol": "600001.SH", "change_percent_source": None},
    ]
    observation = {"rows": rows, "recorded_at": "2026-12-01T09:46:31+08:00", "source_ref": {}}
    record = {
        "input_sha256": "c" * 64, "publication_id": "d" * 64,
        "payload": {"schema": "v4.native_workbench_market_context.v1", "source_date": day["source_date"],
                    "observation_date": day["observation_date"], "workbench_input_sha256": day["input_sha256"],
                    "a_observation": observation},
    }
    index = SimpleNamespace(native=SimpleNamespace(read=lambda *_: record))
    result = observations_view(day, index=index)
    values = [row["change_percent_source"] for row in result["latest"]["rows"]]
    assert values == [-1.50, -1.64, 0, None]
    assert rows[0]["change_percent_source"] == -1.4965001206854844
    assert rows[1]["change_percent_source"] == -1.6420094293610799


def test_scheduled_provider_prepares_next_window_without_rewriting_first_observation(cfg):
    prior = "2026-11-27"
    root = cfg.data_dir / "native_inputs"
    (root / prior).mkdir(parents=True)
    role = "research/0900"
    securities = {"688036.SH": "传音控股", "688050.SH": {"stock_name": "爱博医疗", "aliases": ["爱博诊疗"]},
                  "600173.SH": "卧龙新能"}
    master = json_bytes({"trade_date": prior, "role": role, "observed_at": f"{prior}T09:00:00+08:00",
                         "stock_master": securities, **SAFE})
    digest = sha256(master).hexdigest()
    (root / prior / "master.json").write_bytes(master)
    (root / prior / "manifest.json").write_bytes(json_bytes({"schema": "v4.native_workflow_inputs.v1",
        "trade_date": prior, "sources": {role: {"path": "master.json", "sha256": digest}}, **SAFE}))
    exe = Path(sys.executable).resolve()
    executable_digest = sha256(exe.read_bytes()).hexdigest()
    config = json_bytes({"schema": "v4.native_zsxq_capture_config.v1", "executable": str(exe),
        "executable_sha256": executable_digest, "groups": [{"group_id": "12345", "source_name": "fixture-source"}],
        "stock_master": {"source_date": prior, "role": role, "sha256": digest}})
    (root / "zsxq-collector.json").write_bytes(config)
    first_seen = datetime.fromisoformat(f"{DAY}T10:00:10+08:00")
    published = f"{DAY}T09:59:00+08:00"

    def fake_fetch(executable, group_id):
        assert executable == str(exe) and group_id == "12345"
        return ([{"create_time": published, "topic_id": 12345, "content": "传音控股和爱博诊疗当日资料"}], first_seen, "a" * 64)

    start = datetime.fromisoformat(f"{DAY}T10:00:00+08:00")
    next_start = datetime.fromisoformat(f"{DAY}T11:00:00+08:00")
    staged = capture_for_next_research_window(cfg, start, config_sha=sha256(config).hexdigest(), fetch_topics=fake_fetch)
    assert staged["status"] == "STAGED" and staged["role"] == "research/1100"
    assert native_capture.collect_window_inputs(cfg, start, first_seen)["reason"] == "CAPTURE_WINDOW_OWNER_DROP_UNAVAILABLE"
    admitted = native_capture.collect_window_inputs(cfg, next_start, next_start)
    assert admitted["status"] == "READY" and admitted["sources"]["research/1100"]["observed_at"] == first_seen.isoformat()
    owner = WorkflowOwner(cfg)
    scope = owner._manifest(DAY)["research/1100"]
    source, _ = owner._source(DAY, "research/1100", scope, next_start)
    assert source["stock_master"] == {code: securities[code] for code in ("688036.SH", "688050.SH")}
    result = owner.run_date(DAY, asof=next_start, mode="BACKFILL", roles=frozenset({"research/1100"}))
    assert [row["slot"] for row in result["publications"]] == ["1100"], result["cannot_confirm"]


def test_real_capture_shape_retains_member_bytes_and_admission_replays(cfg):
    pin, raw = stage(cfg)
    result = capture(cfg, pin, admit=True, materialize=True)
    assert result["capture_mode"] == "REAL_OBSERVATION" and result["status"] == "PARTIAL"
    assert result["exported_at"] == NOW.isoformat()
    assert result["sources"]["stocks/exact"]["observed_at"] == OBSERVED
    assert result["sources"]["stocks/exact"]["source_timestamp"] == SOURCE
    inbox = cfg.data_dir / "native_inputs" / DAY / "inbox"
    assert (inbox / "payloads" / f"{sha256(raw).hexdigest()}.json").read_bytes() == raw
    owner = WorkflowOwner(cfg)
    manifest = inbox.parent / "manifest.json"
    installed = manifest.read_bytes(), manifest.stat().st_mtime_ns
    assert owner.admit_input_drop(DAY, result["drop_sha256"], asof=NOW)["status"] == "ADMITTED"
    first = result["materialization"]["publications"]
    replay = native_capture.collect_native_inputs(cfg, DAY, materialize=True, clock=lambda: NOW)
    assert replay["admission"] == "EXISTING_VERIFIED" and "drop_sha256" not in replay
    assert replay["materialization"]["publications"] == first
    assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == installed
    assert "pool/d1" in result["missing_roles"]
    client = TestClient(create_app(config=cfg))
    result = client.get(f"/api/v4/workflows/stock/{SYMBOL}", params={"date": DAY}).json()
    assert result["status"] == "PARTIAL" and result["quote_evidence"]["source_observed_at"] == SOURCE
    assert result["quote_evidence"]["quote_retrieved_at"] == OBSERVED and result["f10"] is None
    assert result["stage_selection"] is None and result["bars"] is None


@pytest.mark.parametrize(("change", "error"), [
    ({"role": "stage/STAGE_0925"}, "CAPTURE_MEMBER_BINDING_INVALID"),
    ({"trade_date": "2026-12-01"}, "CAPTURE_MEMBER_BINDING_INVALID"),
    ({"capture_mode": "FIXTURE"}, "CAPTURE_MEMBER_BINDING_INVALID"),
    ({"fixture": True}, "CAPTURE_MEMBER_BINDING_INVALID"),
    ({"production_allowed": True}, "CAPTURE_MEMBER_BINDING_INVALID"),
    ({"orders_sent": True}, "CAPTURE_MEMBER_BINDING_INVALID"),
    ({"recommendation_status": "BUY"}, "CAPTURE_MEMBER_BINDING_INVALID"),
    ({"source_timestamp": "2026-11-30T20:00:00"}, "CAPTURE_SOURCE_TIME_INVALID"),
    ({"source_timestamp": "2026-11-30T20:18:00+08:00"}, "CAPTURE_SOURCE_TIME_INVALID"),
    ({"observed_at": "2026-11-30T21:17:00+08:00"}, "CAPTURE_SOURCE_TIME_INVALID"),
    ({"observed_at": "2026-11-30T20:18:00"}, "WORKFLOW_TIMESTAMP_DATE_OR_ZONE_MISMATCH"),
    ({"source_timestamp": None}, "CAPTURE_SOURCE_TIME_INVALID"),
])
def test_capture_member_rejects_bad_attribution(cfg, change, error):
    body = {**member(), **change}
    pin, _ = stage(cfg, body)
    with pytest.raises(ValueError, match=error):
        capture(cfg, pin, admit=True)
    assert not (cfg.data_dir / "native_inputs" / DAY / "manifest.json").exists()


@pytest.mark.parametrize("index_update", [
    {"schema": "untrusted"},
    {"capture_mode": "FIXTURE"},
    {"capture_owner": None},
    {"sources": {"external/arbitrary": {"path": "payload.json", "sha256": "f" * 64}}},
])
def test_capture_index_rejects_wrong_controls(cfg, index_update):
    pin, _ = stage(cfg, index_change=index_update)
    with pytest.raises(ValueError, match="CAPTURE_STAGING_CONTRACT_INVALID"):
        capture(cfg, pin)


@pytest.mark.parametrize("location", ["../escape.json", "/tmp/escape.json", "x/../../escape.json"])
def test_capture_rejects_ancestor_paths(cfg, location):
    pin, _ = stage(cfg, relative=location)
    with pytest.raises(ValueError, match="CAPTURE_REFERENCE_INVALID"):
        capture(cfg, pin)


@pytest.mark.parametrize("nested", [True, False])
def test_capture_rejects_member_and_ancestor_symlinks(cfg, nested):
    outside = cfg.base_dir / "outside"
    outside.mkdir()
    raw = json_bytes(member())
    (outside / "capture.json").write_bytes(raw)
    folder = cfg.data_dir / "native_inputs" / DAY / "staged"
    folder.mkdir(parents=True)
    if nested:
        (folder / "link").symlink_to(outside, target_is_directory=True)
        relative = "link/capture.json"
    else:
        (folder / "link.json").symlink_to(outside / "capture.json")
        relative = "link.json"
    pin, _ = stage(cfg, relative=relative)
    with pytest.raises(OSError):
        capture(cfg, pin)


def test_capture_rejects_digest_substitution(cfg):
    pin, _ = stage(cfg, digest="0" * 64)
    with pytest.raises(ValueError, match="CAPTURE_MEMBER_DIGEST_MISMATCH"):
        capture(cfg, pin)


def test_capture_rejects_materialization_without_admission(cfg):
    pin, _ = stage(cfg)
    with pytest.raises(ValueError, match="CAPTURE_MATERIALIZE_REQUIRES_ADMISSION"):
        capture(cfg, pin, materialize=True)


def test_capture_rejects_production_config_before_collector(cfg):
    other = V4Config.from_env(cfg.base_dir, api_port=8873, enable_native_workflows=True)
    with pytest.raises(ValueError, match="CAPTURE_REQUIRES_ISOLATED_18874"):
        native_capture.collect_native_inputs(other, DAY, futu=True, open_quote=lambda: pytest.fail("network"))


class Frame:
    def __init__(self, rows):
        self.rows = rows

    def to_dict(self, *, orient):
        assert orient == "records"
        return self.rows


def futu_close_member(mode="complete", *, attested=False):
    """An upstream close evidence fixture; the collector never calls OpenD."""
    codes = [f"HK.{code:05d}" for code in range(1, 601)]
    rows = []
    for index, code in enumerate(codes):
        stamp = "11:01:00" if mode == "morning" else "16:01:00"
        if mode == "single_close_update":
            stamp = "16:07:00" if index == 0 else "09:31:00"
        if mode == "stale" and index == 0 and not attested:
            continue
        row = {"code": code, "name": code, "trade_date": DAY, "close": (index % 200) + 19.0,
               "pre_close": 20.0, "amount": 25.0, "update_time": f"{DAY} {stamp}"}
        if mode == "stale" and index == 0:
            row.update(close=500.0, amount=700.0, update_time=None)
            values = {"code": code, "time_key": f"{DAY} 00:00:00", "close": row["close"],
                      "pre_close": row["pre_close"], "amount": row["amount"]}
            row["daily_close_attestation"] = {
                **values, "provider": "FUTU_REQUEST_HISTORY_KLINE", "ktype": "K_DAY", "autype": "NONE",
                "row_sha256": sha256(json_bytes(values)).hexdigest(), "retrieved_at": NOW.isoformat(),
            }
        rows.append(row)
    most_recent = max(row["update_time"].split(" ")[1] for row in rows if row["update_time"])
    return {"trade_date": DAY, "role": "review/close", "capture_mode": native_capture.REAL_CAPTURE,
            "observed_at": NOW.isoformat(), "source_timestamp": f"{DAY}T{most_recent}+08:00",
            "hk_close_observation": {"provider": "FUTU_OPENAPI", "market": "HK", "plates": list(native_capture.PLATES),
                                     "query_started_at": f"{DAY}T16:10:00+08:00", "universe_codes": codes,
                                     "universe_count": len(codes), "same_date_row_count": len(rows),
                                     "rows": rows}, **SAFE}


def test_futu_stage_prepares_snapshot_without_history_and_preserves_partial_scope(cfg):
    a_rows = [{"symbol": code, "name": name} for code, name in
              [("688036.SH", "传音控股"), ("688050.SH", "爱博医疗"), ("430001.BJ", "北交所样本")]]
    hk_rows = [{"symbol": f"{i:05d}.HK", "name": f"港股{i}", "target_date": DAY} for i in range(1, 101)]
    pool = {"pools": {
        "a_share_main_pool": {"market": "A", "rows": a_rows},
        "stage7": {"market": "A", "rows": [{"symbol": code, "stage_selection_eligible": False}
                                           for code in ("688036.SH", "600001.SH")]},
        "hk_connect_pool": {"market": "HK", "rows": hk_rows, "status": "READY", "cannot_confirm": [],
                            "source_binding": {"role": "HK_CONNECT_D1_TOP100_0_2"}},
    }}
    NativePublications(cfg.data_dir, cfg.logs_dir).publish(
        DAY, "pool", "d1", pool, input_sha256="d" * 64, observed_at=f"{DAY}T09:25:01+08:00",
        mode="NATURAL", run_id="pool-fixture",
    )
    batches = []

    class StageProvider:
        def get_market_snapshot(self, codes):
            batches.append(codes)
            return 0, Frame([
                {"code": code, "name": "Fixture Company", "last_price": 11.0, "prev_close_price": 10.0,
                 "open_price": 10.5, "high_price": 11.5, "low_price": 10.0, "turnover": 20000000.0,
                 "update_time": f"{DAY} {'12:59:59' if code == 'SH.688050' else '13:00:02'}"}
                for code in codes
            ])

        def close(self):
            assert batches

    scheduled = datetime.fromisoformat(f"{DAY}T13:00:00+08:00")
    moment = datetime.fromisoformat(f"{DAY}T13:00:10+08:00")
    cutoff = datetime.fromisoformat(f"{DAY}T13:15:00+08:00")
    role = native_capture.futu_stage_role(scheduled)
    assert role == "stage/STAGE_1300_1315"
    captured = native_capture.prepare_futu_stage_snapshot(
        cfg, scheduled, role, clock=lambda: moment, open_quote=StageProvider,
    )
    assert captured["status"] == "STAGED", captured
    assert captured["history_requests"] == 0 and captured["snapshot_requests"] == 2
    assert captured["a_source_only_excluded_count"] == 1
    assert captured["market_counts"]["A"] == {
        "eligible_d1_rows": 3, "requested": 2, "same_window_verified": 1, "out_of_window_or_invalid": 1,
    }
    assert "SH.688036" in batches[0] and "SH.600001" not in batches[0]
    admitted = native_capture.collect_window_inputs(cfg, cutoff, cutoff)
    assert admitted["status"] == "READY" and admitted["sources"][role]["capture_owner"] == native_capture.FUTU_STAGE_CAPTURE_OWNER
    owner = WorkflowOwner(cfg)
    result = owner.run_date(DAY, asof=cutoff, mode="NATURAL", run_id="stage-fixture", scheduled_for=cutoff)
    assert [row["slot"] for row in result["publications"]] == ["STAGE_1300_1315"], result
    record = owner.publications.read(DAY, "stage", "STAGE_1300_1315")
    markets = record["payload"]["markets"]
    assert markets["A"]["data_completeness"] == markets["HK"]["data_completeness"] == "PARTIAL"
    assert markets["A"]["rows"][0]["symbol"] == "688036.SH"
    assert markets["A"]["rows"][0]["stage_window_complete"] is False
    assert markets["HK"]["source_rows"] == 100
    assert markets["HK"]["rows"][0]["current_change_pct"] == pytest.approx(10)


def test_close_stage_batching_fits_budget_without_crossing_markets(monkeypatch):
    start = datetime.fromisoformat(f"{DAY}T15:00:00+08:00")
    candidates = {
        "A": {f"SH.{code:06d}": {"symbol": f"{code:06d}.SH"} for code in range(600000, 600240)},
        "HK": {f"HK.{code:05d}": {"symbol": f"{code:05d}.HK"} for code in range(1, 101)},
    }
    total = {market: len(rows) for market, rows in candidates.items()}
    elapsed, calls = [0.0], []

    class Provider:
        def __init__(self):
            elapsed[0] += 2.5

        def get_market_snapshot(self, codes):
            elapsed[0] += 3.5
            calls.append(codes)
            return 0, Frame([
                {"code": code, "last_price": 11.0, "prev_close_price": 10.0, "open_price": 10.5,
                 "high_price": 11.5, "low_price": 10.0, "turnover": 2e7, "update_time": f"{DAY} 14:59:30"}
                for code in codes
            ])

        def close(self):
            elapsed[0] += 0.4

    def pull(ensure_budget):
        return native_capture._pull_futu_stage_rows(
            candidates, total, DAY, start, start.replace(minute=0, hour=14),
            clock=lambda: start, open_quote=Provider, ensure_budget=ensure_budget,
        )

    monkeypatch.setattr(native_capture, "monotonic", lambda: elapsed[0])
    with monkeypatch.context() as legacy:
        legacy.setattr(native_capture, "STAGE7_A_SNAPSHOT_BATCH_SIZE", 200)
        with pytest.raises(TimeoutError, match="FUTU_STAGE_TOTAL_BUDGET_EXHAUSTED"):
            native_capture._bounded_snapshot_pull(12.0, pull)
    assert [len(batch) for batch in calls] == [200, 40, 100]
    assert elapsed[0] == pytest.approx(13.4)
    elapsed[0] = 0.0
    calls.clear()
    markets, counts, batches = native_capture._bounded_snapshot_pull(12.0, pull)
    assert calls == [list(candidates["A"]), list(candidates["HK"])]
    assert elapsed[0] == pytest.approx(9.9)
    assert [entry["market"] for entry in batches] == ["A", "HK"]
    assert {m: len(g["candidate_rows"]) for m, g in markets.items()} == total
    assert {m: g["same_window_verified"] for m, g in counts.items()} == total


@pytest.mark.parametrize("connect_timeout", [None, 3.0])
def test_close_stage_bounds_connect_wait_and_distinguishes_provider_failure(cfg, monkeypatch, connect_timeout):
    start = datetime.fromisoformat(f"{DAY}T15:00:00+08:00")
    symbols = [f"{code:06d}.SH" for code in range(600000, 600187)]
    NativePublications(cfg.data_dir, cfg.logs_dir).publish(
        DAY, "pool", "d1", {"pools": {"a_share_main_pool": {
            "market": "A", "rows": [{"symbol": symbol} for symbol in symbols],
        }}}, input_sha256="d" * 64, observed_at=f"{DAY}T09:20:00+08:00", mode="NATURAL", run_id="pool-fixture",
    )
    activity, elapsed = [], [0.0]

    class SocketFreeSdk:
        def __init__(self, *, host, port, is_async_connect=False):
            assert (host, port) == ("127.0.0.1", 11111)
            activity.append("async_open" if is_async_connect else "sync_open")
            elapsed[0] += 0.2 if is_async_connect else 12.15

        def set_sync_query_connect_timeout(self, timeout):
            assert timeout == 3.0
            activity.append("bound_connect")

        def get_market_snapshot(self, codes):
            assert codes == [f"SH.{symbol.split('.')[0]}" for symbol in symbols]
            activity.append("snapshot")
            elapsed[0] += 3.0
            return -1, "unreachable"

        def close(self):
            activity.append("close")

    monkeypatch.setitem(sys.modules, "futu", SimpleNamespace(
        OpenQuoteContext=SocketFreeSdk,
        ft_logger=SimpleNamespace(logger=SimpleNamespace(consoleHandler=SimpleNamespace(setLevel=lambda _: None))),
    ))
    monkeypatch.setattr(native_capture, "monotonic", lambda: elapsed[0])
    result = native_capture.prepare_futu_stage_snapshot(
        cfg, start, "stage/STAGE_1445_1500", clock=lambda: start,
        open_quote=lambda: native_capture._open_futu_stage_snapshot(connect_timeout=connect_timeout),
    )
    assert result["status"] == "CANNOT_CONFIRM" and result["history_requests"] == 0
    if connect_timeout is None:
        assert activity == ["sync_open", "close"]
        assert result["reason"] == "FUTU_STAGE_TOTAL_BUDGET_EXHAUSTED"
    else:
        assert activity == ["async_open", "bound_connect", "snapshot", "close"]
        assert elapsed[0] == pytest.approx(3.2)
        assert result["reason"] == "FUTU_STAGE_PROVIDER_SNAPSHOT_FAILED"
        assert result["snapshot_requests"] == 1
    assert not (cfg.data_dir / "native_inputs" / DAY / "staged").exists()
    assert not native_capture.futu_stage_socket_allowed()


def test_futu_stage_snapshot_is_limited_to_continuous_trading(cfg):
    def point(clock):
        return datetime.fromisoformat(f"{DAY}T{clock}:00+08:00")

    expected = {
        "09:15": None, "09:25": None, "09:29": None,
        "09:30": "stage/STAGE_0930_0935", "13:00": "stage/STAGE_1300_1315",
        "15:55": "stage/STAGE_1545_1555", "15:56": None, "16:00": None, "21:15": None,
    }
    assert {clock: native_capture.futu_stage_role(point(clock)) for clock in expected} == expected
    fake_open = lambda: pytest.fail("Outside the intraday stage, OpenD must not be opened")
    auction = native_capture.prepare_futu_stage_snapshot(
        cfg, point("09:25"), "stage/STAGE_0925", clock=lambda: point("09:25"), open_quote=fake_open,
    )
    assert auction["reason"] == "FUTU_STAGE_UNSCHEDULED_SCOPE" and not auction["collector_invoked"]
    late = native_capture.prepare_futu_stage_snapshot(
        cfg, point("15:55"), "stage/STAGE_1545_1555", clock=lambda: point("16:00"), open_quote=fake_open,
    )
    assert late["reason"] == "FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW" and not late["collector_invoked"]


@pytest.mark.parametrize(("mode", "older_count"), [
    ("complete", 0), ("stale", 0), ("morning", 600), ("single_close_update", 599),
])
def test_futu_quote_universe_coverage_without_model_claim(cfg, mode, older_count):
    body = futu_close_member(mode)
    source_ref = {"path": "capture.json", "sha256": sha256(json_bytes(body)).hexdigest()}
    pin, _ = stage(cfg, body, index_change={"sources": {"review/close": source_ref}})
    result = capture(cfg, pin, admit=True, materialize=True)
    assert result["sources"]["review/close"]["source_timestamp"] == body["source_timestamp"]
    record = WorkflowOwner(cfg).publications.read(DAY, "review", "close")
    hk = record["payload"]["market_reviews"]["HK"]["model_selection_review"]
    assert hk["status"] == "CANNOT_CONFIRM"
    assert "HK_CLOSE_MODEL_POOL_UNAVAILABLE" in hk["cannot_confirm"]
    close = hk["close_quote_evidence"]
    assert close["universe_count"] == 600
    assert close["same_date_row_count"] == (599 if mode == "stale" else 600)
    assert close["same_date_coverage_status"] == ("CANNOT_CONFIRM" if mode == "stale" else "READY")
    assert close["pre_closing_session_row_count"] == older_count
    if mode == "complete":
        assert len(hk["close_top20"]) == 20
    else:
        assert hk["close_top20"] is None and close["status"] == "CANNOT_CONFIRM"
    if older_count:
        assert "FUTU_HK_CLOSE_MEMBER_ATTESTATION_INCOMPLETE" in hk["cannot_confirm"]


@pytest.mark.parametrize(("futu", "history", "denial"), [
    (True, False, "FUTU_OPEND_STAGE_SNAPSHOT_ONLY"),
    (False, True, "FUTU_HISTORY_KLINE_DISABLED"),
    (True, True, "FUTU_HISTORY_KLINE_DISABLED"),
])
def test_native_intake_fails_closed_without_opening_opend(cfg, futu, history, denial):
    from v4_core.runner.cli import main

    with pytest.raises(ValueError, match=denial):
        native_capture.collect_native_inputs(cfg, DAY, futu=futu, futu_history=history, clock=lambda: NOW,
                                              open_quote=lambda: pytest.fail("Must not open OpenD"))
    args = ["collect-native-inputs", "--home", str(cfg.base_dir), "--date", DAY]
    if futu:
        args.append("--futu-close")
    if history:
        args.append("--futu-close-history")
    assert main(args) == 2


def test_opend_stage_scope_is_thread_visible_and_cleared_on_failure(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "patches/r21_act032j/entry_032j.py"
    entry = runpy.run_path(str(path))
    hooks = []
    monkeypatch.setattr(sys, "addaudithook", hooks.append)
    release = {"legacy_paths": [], "protected_roots": [], "futu_stage_snapshot": True}
    entry["fence"]("dispatch", release)
    dispatch_audit = hooks[-1]
    entry["fence"]("web", release)
    web_audit = hooks[-1]

    def connect(audit=dispatch_audit):
        audit("socket.connect", (None, ("127.0.0.1", 11111)))

    class Provider:
        def get_market_snapshot(self, codes):
            passed = []
            worker = Thread(target=lambda: (connect(), passed.append(True)))
            worker.start()
            worker.join()
            assert passed == [True]
            with pytest.raises(PermissionError, match="OUTBOUND_SOCKET_DENIED"):
                connect(web_audit)
            raise RuntimeError("test failure")

        def close(self):
            connect()

    with pytest.raises(PermissionError, match="OUTBOUND_SOCKET_DENIED"):
        connect()
    with pytest.raises(ValueError, match="FUTU_OPEND_STAGE_SNAPSHOT_ONLY"):
        native_capture._open_futu_stage_snapshot()
    with pytest.raises(RuntimeError, match="test failure"):
        with native_capture._stage_snapshot_access(Provider) as snapshot:
            with pytest.raises(ValueError, match="FUTU_STAGE_SNAPSHOT_ALREADY_ACTIVE"):
                with native_capture._stage_snapshot_access(Provider):
                    pytest.fail("OpenD scope reentered")
            snapshot(["HK.00700"])
    with pytest.raises(PermissionError, match="OUTBOUND_SOCKET_DENIED"):
        connect()


def test_core_sources_only_import_futu_sdk_at_the_stage_snapshot_entry():
    source = Path(native_capture.__file__).resolve().parents[1]
    banned = {"request_history_kline", "get_history_kline", "get_cur_kline", "get_history_kl_quota"}
    imports = []
    for path in source.rglob("*.py"):
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                assert getattr(node.func, "attr", None) not in banned
                assert getattr(node.func, "id", None) not in banned
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in banned
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "futu":
                imports.append((path, {name.name for name in node.names}))
            if isinstance(node, ast.Import):
                assert all(name.name.split(".")[0] != "futu" for name in node.names)
    assert imports == [(Path(native_capture.__file__).resolve(), {"OpenQuoteContext", "ft_logger"})]


def _artifact(scope, kind="memo"):
    raw = "bound research".encode()
    return {"schema": "v4.native_stock_asset.v1", "scope": scope, "kind": kind, "revision": "rev-1",
            "trade_date": DAY, "symbol": SYMBOL, "observed_at": OBSERVED, "sha256": sha256(raw).hexdigest(),
            "source_sha256": "8" * 64, "bytes": len(raw), "media_type": "text/plain",
            "content_base64": base64.b64encode(raw).decode(),
            **({"panel_revision": "panel-1"} if scope == "single-research" else {}),
            **({"model_sha256": "a" * 64} if scope == "v192" else {}), **SAFE}


def _position():
    return {"schema": "v4.zero_to_history_high.v1", "trade_date": DAY, "asof": DAY, "symbol": SYMBOL,
            "observed_at": OBSERVED, "source_history_sha256": "b" * 64, "coverage": "THROUGH_ASOF_ALL_AVAILABLE",
            "history_start": "2020-01-01", "close": 10, "historical_high": 20, "position_pct": 50.0, **SAFE}


@pytest.fixture
def workbench(cfg):
    source = member([{**quote_stock(), "assets": [_artifact(scope) for scope in
                                                  ("single-research", "skill-r2", "v192")],
                      "zero_to_history_high": _position()}])
    pin, _ = stage(cfg, source)
    capture(cfg, pin, admit=True, materialize=True)
    return TestClient(create_app(config=cfg))


@pytest.mark.parametrize(("scope", "path", "query"), [
    ("single-research", f"single-research/{SYMBOL}/assets/memo", {"panel_revision": "panel-1"}),
    ("skill-r2", f"skill-r2/assets/{SYMBOL}/memo", {}),
    ("v192", f"v192-assets/{SYMBOL}/memo", {"model_sha256": "a" * 64}),
])
def test_asset_bytes_require_exact_route_selectors(workbench, scope, path, query):
    url = f"/api/v4/research/workbench/days/{DAY}/{path}"
    binding = {"revision": "rev-1", "sha256": _artifact(scope)["sha256"], **query}
    response = workbench.get(url, params=binding).json()
    assert response["status"] == "READY" and response["symbol"] == SYMBOL
    assert base64.b64decode(response["content_base64"]) == b"bound research"
    assert response["owner_publication_id"] and response["artifact_source_sha256"] == "8" * 64
    for key in binding:
        bad = workbench.get(url, params={**binding, key: "b" * 64}).json()
        assert bad["status"] == "CANNOT_CONFIRM" and "content_base64" not in bad
    unbound_date = workbench.get(url.replace(DAY, "2026-12-01"), params=binding).json()
    assert unbound_date["status"] == "CANNOT_CONFIRM"


def test_v192_catalog_requires_model_revision_and_shows_metadata_only(workbench):
    url = f"/api/v4/research/workbench/days/{DAY}/v192-assets/{SYMBOL}"
    ready = workbench.get(url, params={"revision": "rev-1", "model_sha256": "a" * 64}).json()
    assert ready["status"] == "READY" and "content_base64" not in ready["assets"][0]
    assert workbench.get(url, params={"revision": "rev-1"}).json()["status"] == "CANNOT_CONFIRM"


def test_position_requires_same_asof_and_symbol(workbench):
    url = "/api/v4/research/zero-to-history-high-position"
    result = workbench.get(url, params={"asof": "20261130", "ts_code": "HK.07688"}).json()
    assert result["status"] == "READY" and result["position_pct"] == 50
    assert result["symbol"] == SYMBOL and result["date"] == DAY
    assert workbench.get(url, params={"asof": "2026-12-01", "ts_code": SYMBOL}).json()["status"] == "CANNOT_CONFIRM"
    assert workbench.get(url, params={"asof": DAY, "ts_code": "HK.00700"}).json()["status"] == "CANNOT_CONFIRM"
    assert workbench.get(url, params={"asof": DAY, "date": "2026-11-29", "ts_code": SYMBOL}).status_code == 422


def test_position_retains_exact_pin_and_frozen_card_contract(workbench, tmp_path):
    url = "/api/v4/research/zero-to-history-high-position"
    native = workbench.app.state.publication_index.native
    first = native.manifests.active()
    assert first is not None
    generic_query = {"asof": "20261130", "ts_code": "HK.07688"}
    old = workbench.get(url, params={**generic_query, "publication_id": first.publication_id}).json()
    assert old["publication_id"] == first.publication_id and old["position_pct"] == 50
    unknown = workbench.get(url, params={**generic_query, "publication_id": "0" * 64})
    assert unknown.status_code == 404
    assert workbench.get(url, params={"publication_id": first.publication_id}).status_code == 422

    key = next(key for key in first.references if key.startswith(f"{DAY}/stocks/"))
    day, kind, slot = key.split("/")
    record = native.read_pinned(first, day, kind, slot)
    payload = record["payload"]
    position = next(row["zero_to_history_high"] for row in payload["rows"] if row["symbol"] == SYMBOL)
    position.update(close=12, position_pct=60)
    native.publish(day, kind, slot, payload, input_sha256="5" * 64, mode="BACKFILL",
                   observed_at="2026-11-30T22:05:00+08:00", run_id="position-update")
    latest = workbench.get(url, params=generic_query).json()
    assert latest["position_pct"] == 60 and latest["publication_id"] != first.publication_id
    assert workbench.get(url, params={**generic_query, "publication_id": first.publication_id}).json() == old

    frozen_day, frozen_symbol = "2026-10-23", "000156.SZ"
    frozen_query = {"asof": "20261023", "ts_code": frozen_symbol}
    absent = workbench.get(url, params={**frozen_query, "publication_id": first.publication_id})
    assert absent.status_code == 200
    assert absent.json()["publication_id"] == first.publication_id
    assert absent.json()["status"] == "CANNOT_CONFIRM" and absent.json()["source_attested"] is False
    observed = f"{frozen_day}T20:00:00+08:00"
    generic_position = {**_position(), "trade_date": frozen_day, "asof": frozen_day,
                        "symbol": frozen_symbol, "observed_at": observed}
    native.publish(frozen_day, "stocks", slot, {"rows": [{"symbol": frozen_symbol, "market": "A",
                   "zero_to_history_high": generic_position}]}, input_sha256="6" * 64,
                   mode="BACKFILL", observed_at=observed, run_id="frozen-date-generic-stock")
    frozen_pin = native.manifests.active().publication_id
    response = workbench.get(url, params={**frozen_query, "publication_id": frozen_pin})
    assert response.status_code == 200
    body = response.json()
    assert body["publication_id"] == frozen_pin
    assert workbench.get(url, params=frozen_query).json() == body
    assert body["schema_version"] == "v4.research.zero_to_history_high_position.v1"
    assert body["ts_code"] == "000156.SZ" and body["asof"] == "20261023"
    assert body["status"] == "CANNOT_CONFIRM" and body["source_attested"] is False
    assert body["zero_to_history_high_position_pct"] is None and body["cannot_confirm"]
    assert workbench.get(url, params={**frozen_query, "publication_id": "0" * 64}).status_code == 404

    if os.environ.get("V4_R9_VALIDATE_BROWSER_DTOS"):
        web = Path(__file__).resolve().parents[2] / "apps/web"
        module = tmp_path / "position25.mjs"
        subprocess.run([str(web / "node_modules/.bin/esbuild"), str(web / "src/api/position25.ts"),
                        "--bundle", "--format=esm", f"--outfile={module}"],
                       capture_output=True, text=True, check=True, timeout=10)
        script = """
            import assert from 'node:assert/strict';
            import fs from 'node:fs';
            const {loadPosition25Exact} = await import(process.argv[1]);
            for (const body of JSON.parse(fs.readFileSync(0, 'utf8'))) {
                globalThis.fetch = async (route) => {
                    const url = new URL(route, "http://localhost");
                    assert.equal(url.searchParams.get("publication_id"), body.publication_id);
                    assert.equal(url.searchParams.get("ts_code"), "000156.SZ");
                    assert.equal(url.searchParams.get("asof"), "20261023");
                    return {ok: true, json: async () => body};
                };
                const result = await loadPosition25Exact('000156.SZ', '20261023', body.publication_id);
                assert.equal(result.status, 'CANNOT_CONFIRM');
                assert.equal(result.zero_to_history_high_position_pct, null);
            }
        """
        subprocess.run(["node", "--input-type=module", "-e", script, module.as_uri()],
                       input=json.dumps([absent.json(), body]), text=True, check=True, timeout=10)


@pytest.mark.parametrize(("update", "error"), [
    ({"symbol": "00700.HK"}, "STOCK_EVIDENCE_IDENTITY_INVALID"),
    ({"sha256": "0" * 64}, "STOCK_ASSET_DIGEST_INVALID"),
    ({"bytes": 1}, "STOCK_ASSET_DIGEST_INVALID"),
    ({"scope": "unknown"}, "STOCK_ASSET_SELECTOR_INVALID"),
    ({"media_type": "text/html"}, "STOCK_ASSET_CONTENT_INVALID"),
    ({"media_type": "application/pdf"}, "STOCK_ASSET_MEDIA_INVALID"),
    ({"content_base64": "%%%%"}, "STOCK_ASSET_CONTENT_INVALID"),
    ({"observed_at": "2026-11-30T22:00:00+08:00"}, "STOCK_EVIDENCE_IDENTITY_INVALID"),
])
def test_assets_reject_wrong_identity_media_and_payload(update, error):
    with pytest.raises(ValueError, match=error):
        validate_asset({**_artifact("single-research"), **update}, DAY, SYMBOL, NOW)


@pytest.mark.parametrize(("update", "error"), [
    ({"close": 25}, "STOCK_POSITION_ARITHMETIC_INVALID"),
    ({"coverage": "SAMPLE"}, "STOCK_POSITION_HISTORY_BINDING_INVALID"),
    ({"history_start": "2026-12-01"}, "STOCK_POSITION_HISTORY_BINDING_INVALID"),
    ({"asof": "2026-11-29"}, "STOCK_POSITION_HISTORY_BINDING_INVALID"),
    ({"position_pct": 40}, "STOCK_POSITION_ARITHMETIC_INVALID"),
])
def test_position_rejects_wrong_period_or_arithmetic(update, error):
    with pytest.raises(ValueError, match=error):
        validate_position({**_position(), **update}, DAY, SYMBOL, NOW)


@pytest.mark.parametrize("relative", [
    "data", "logs", "data/native_inputs", f"data/native_inputs/{DAY}",
    f"data/native_inputs/{DAY}/inbox", f"data/native_inputs/{DAY}/inbox/payloads",
    f"data/native_inputs/{DAY}/staged", f"data/publications/{DAY}/stocks/exact",
])
def test_capture_fence_rejects_symlink_subdirectories_before_quote(cfg, relative):
    target = cfg.base_dir.parent / "adjacent-root"
    target.mkdir()
    link = cfg.base_dir / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="CAPTURE_SCOPE_PATH_ESCAPES"):
        native_capture.collect_native_inputs(cfg, DAY, futu=True, clock=lambda: NOW,
                                              open_quote=lambda: pytest.fail("escaped scope opened a network context"))
    assert not list(target.iterdir())


def test_capture_fence_rejects_valid_config_for_canonical_outside_home(cfg):
    outside = V4Config.from_env(cfg.base_dir.parent, **HOME_CONFIG)
    with pytest.raises(ValueError, match="CAPTURE_HOME_OUTSIDE_TRUSTED_WORKSPACE"):
        native_capture.collect_native_inputs(outside, DAY, futu=True, clock=lambda: NOW,
                                              open_quote=lambda: pytest.fail("wrong home opened a network context"))
    with pytest.raises(ValueError, match="CAPTURE_HOME_OUTSIDE_TRUSTED_WORKSPACE"):
        WorkflowOwner(outside).admit_input_drop(DAY, "0" * 64, asof=NOW)


def test_capture_fence_rejects_missing_or_permissive_marker(cfg):
    marker = cfg.base_dir / ".v4-native-capture-scope.json"
    marker.chmod(0o644)
    with pytest.raises(ValueError, match="CAPTURE_SCOPE_MARKER_UNTRUSTED"):
        native_capture.collect_native_inputs(cfg, DAY, materialize=True, clock=lambda: NOW)
    marker.rename(cfg.base_dir / "disabled-scope.json")
    with pytest.raises(ValueError, match="CAPTURE_SCOPE_PATH_UNAVAILABLE"):
        native_capture.collect_native_inputs(cfg, DAY, materialize=True, clock=lambda: NOW)


@pytest.mark.parametrize("market,symbol,clock", [
    ("HK", SYMBOL, "16:09:59"),
    ("A", "301391.SZ", "14:59:59"),
])
def test_post_close_stock_rejects_retrieval_before_its_market_cutoff(cfg, market, symbol, clock):
    row = {**quote_stock(), "market": market, "symbol": symbol,
           "quote_retrieved_at": f"{DAY}T{clock}+08:00",
           "source_observed_at": f"{DAY}T11:10:00+08:00", "quote_update_time": f"{DAY} 11:10:00"}
    pin, _ = stage(cfg, member([row]))
    result = capture(cfg, pin, admit=True, materialize=True)
    assert result["materialization"]["cannot_confirm"]["stocks/exact"] == "STOCK_POST_CLOSE_QUOTE_BINDING_INVALID"
    assert WorkflowOwner(cfg).publications.read(DAY, "stocks", "exact") is None


def _timed_stage(role="stage/STAGE_0935_0940", source="16:10:00", cutoff="09:40:00"):
    return {**member(), "role": role, "source_timestamp": f"{DAY}T{source}+08:00",
            "markets": {"A": {"cutoff_at": f"{DAY}T{cutoff}+08:00", "rows": [
                {"symbol": "301391.SZ", "name": "Stock evidence fixture", "market": "A",
                 "recommendation_status": "WATCH_ONLY"},
            ], "status": "READY"}}}


@pytest.mark.parametrize("role, source_time, cutoff, error", [
    ("stage/STAGE_0935_0940", "16:10:00", "09:40:00", "CAPTURE_SOURCE_AFTER_ROLE_CUTOFF"),
    ("stage/STAGE_0935_0940", "09:39:55", "09:39:50", "CAPTURE_SOURCE_AFTER_MARKET_CUTOFF"),
    ("pool/d1", "09:25:01", "09:40:00", "CAPTURE_SOURCE_AFTER_ROLE_CUTOFF"),
    ("preopen/0700", "07:20:00", "09:40:00", "CAPTURE_SOURCE_AFTER_ROLE_CUTOFF"),
    ("research/0900", "10:00:00", "09:40:00", "CAPTURE_SOURCE_AFTER_ROLE_CUTOFF"),
    ("review/0925", "16:10:00", "09:40:00", "CAPTURE_SOURCE_AFTER_ROLE_CUTOFF"),
])
def test_timed_capture_rejects_sources_later_than_bound_cutoff(cfg, role, source_time, cutoff, error):
    body = _timed_stage(role, source_time, cutoff)
    ref = {"path": "capture.json", "sha256": sha256(json_bytes(body)).hexdigest()}
    pin, raw = stage(cfg, body, index_change={"sources": {role: ref}})
    with pytest.raises(ValueError, match=error):
        capture(cfg, pin)
    folder = cfg.data_dir / "native_inputs" / DAY
    digest = sha256(raw).hexdigest()
    path = f"inbox/payloads/{digest}.json"
    (folder / path).parent.mkdir(parents=True)
    (folder / path).write_bytes(raw)
    direct = json_bytes({"schema": "v4.native_workflow_input_drop.v1", "trade_date": DAY,
                         "capture_owner": "test-owner", "exported_at": NOW.isoformat(),
                         "sources": {role: {"path": path, "sha256": digest}}, **SAFE})
    direct_sha = sha256(direct).hexdigest()
    (folder / "inbox" / f"{direct_sha}.json").write_bytes(direct)
    with pytest.raises(ValueError, match=error):
        WorkflowOwner(cfg).admit_input_drop(DAY, direct_sha, asof=NOW)
    assert not (folder / "manifest.json").exists()


def test_review_close_rejects_source_after_2115():
    body = _timed_stage("review/close", "21:15:01", "21:15:00")
    asof = datetime.fromisoformat(f"{DAY}T21:20:00+08:00")
    body["observed_at"] = asof.isoformat()
    with pytest.raises(ValueError, match="CAPTURE_SOURCE_AFTER_ROLE_CUTOFF"):
        native_capture.validate_capture_member(body, DAY, "review/close", asof)


@pytest.mark.parametrize("mode", [None, "UNTYPED"])
def test_owner_rejects_timestamp_outside_explicit_real_contract(cfg, mode):
    role = "stage/STAGE_0935_0940"
    body = _timed_stage(role, "16:10:00", "09:40:00")
    if mode is None:
        body.pop("capture_mode")
    else:
        body["capture_mode"] = mode
    raw = json_bytes(body)
    path = cfg.data_dir / "native_inputs" / DAY / "untyped.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    binding = {"path": path.name, "sha256": sha256(raw).hexdigest()}
    with pytest.raises(ValueError, match="CAPTURE_MEMBER_BINDING_INVALID"):
        WorkflowOwner(cfg)._source(DAY, role, binding, NOW)


def test_late_retrieval_of_early_stage_source_stays_backfill(cfg):
    role = "stage/STAGE_0935_0940"
    body = _timed_stage(role, "09:39:50", "09:40:00")
    ref = {"path": "capture.json", "sha256": sha256(json_bytes(body)).hexdigest()}
    pin, _ = stage(cfg, body, index_change={"sources": {role: ref}})
    reply = capture(cfg, pin, admit=True, materialize=True)
    owner = WorkflowOwner(cfg)
    record = owner.publications.read(DAY, "stage", "STAGE_0935_0940")
    assert record["execution_mode"] == "BACKFILL"
    assert reply["sources"][role]["observed_at"] == OBSERVED
    assert reply["sources"][role]["source_timestamp"] == f"{DAY}T09:39:50+08:00"
