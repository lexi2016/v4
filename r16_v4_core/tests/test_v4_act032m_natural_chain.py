"""ACT-032M: natural scheduling chain, writer-lock sequencing and error identity."""
import fcntl
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import runpy
import socket
import subprocess
import sys
from threading import Event, Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from v4_core.config import V4Config
from v4_core.contracts.workbench import CONTEXT_ROLE, HK_DAILY_SLOT, HK_HISTORY_BASIS, SAFETY_FLAGS
from v4_core.publications import NativePublications
from v4_core.runner import dispatch, native_capture, native_source_capture, native_workbench, schedule
from v4_core.runner import cli as runner_cli
from v4_core.runner.workflow_owner import WorkflowOwner, role_window
from v4_core.runner.state import json_bytes

from test_v4_act032p_session_calendar import native_calendar, pinned_calendar

DAY = "2026-12-02"
PREVIOUS = "2026-12-01"
NGROUPS = 100


def cfg_for(capture_home):
    return V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)


def pool_publication(home: Path, *, entry_sha="a" * 64, day=DAY, signal_date=PREVIOUS):
    native = NativePublications(home / "data", home / "logs")
    rows = [{"symbol": f"{i:05d}.HK", "name": f"TEST{i:05d}"} for i in range(1, 101)]
    group = {"status": "READY", "source_binding": {"role": "HK_CONNECT_D1_TOP100_0_2", "signal_date": signal_date},
             "rows": rows}
    return native.publish(day, "pool", "d1", {"pools": {"hk_connect_pool": group}},
                          input_sha256=entry_sha, observed_at=f"{day}T08:00:00+08:00",
                          mode="NATURAL", run_id="pool")


def membership_payload(members=("00001.HK", "00002.HK"), day=DAY):
    members = tuple(members)
    return {"schema": "v4.hk_connect_membership_snapshot.v1", "status": "READY", "trade_date": day,
            "membership_effective_date": day, "observed_at": f"{day}T08:00:05+08:00",
            "source_timestamp": f"{day}T08:00:05+08:00",
            "providers": {provider: {"effective_date": day, "members": sorted(members),
                                     "record_count": len(members), "source_pages": []}
                          for provider in ("SSE", "SZSE")}, **SAFETY_FLAGS}


def test_role_windows_and_daily_deadline():
    assert role_window("workbench/hk-daily") == "0800"
    assert role_window(CONTEXT_ROLE) == "0830"
    assert role_window("announcements/connect-membership") == "0800"
    assert role_window("announcements/connect-membership-late") == "1540"
    assert role_window("manager/workbench-research") == "1610"
    assert role_window("announcements/exact") == "1540"
    assert schedule._SOURCE_WAIT_DEADLINES["a_daily"] == "16:20"
    start = datetime.fromisoformat(f"{DAY}T16:10:05+08:00")
    assert schedule.dispatch_evidence_deadline(start, "a_daily", native_live=True) == \
        datetime.fromisoformat(f"{DAY}T16:20:00+08:00")
    assert schedule.dispatch_evidence_deadline(start, "a_daily") == datetime.fromisoformat(f"{DAY}T16:55:00+08:00")


def test_a_daily_wait_returns_before_1620_without_inputs(tmp_path):
    root = tmp_path / "dated_inputs"
    root.mkdir()
    clock = {"now": datetime.fromisoformat(f"{DAY}T16:10:05+08:00")}

    def current():
        return clock["now"]

    def sleep(seconds):
        clock["now"] += timedelta(seconds=max(1, seconds))

    inputs, gap, finished = schedule.wait_for_dispatch_evidence(
        root, datetime.fromisoformat(f"{DAY}T16:10:00+08:00"), "a_daily", current, sleep,
        native_live=True,
    )
    assert inputs is None and gap == "DATED_INPUTS_UNAVAILABLE"
    assert finished == datetime.fromisoformat(f"{DAY}T16:20:00+08:00")


def test_a_daily_wait_does_not_hold_the_global_writer_lock(capture_home, monkeypatch, tmp_path):
    cfg = cfg_for(capture_home)
    start = datetime.fromisoformat(f"{DAY}T16:10:05+08:00")
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", "a" * 40)
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", "b" * 64)
    monkeypatch.setenv("V4_NATURAL_SCHEDULER_LABEL", runner_cli.NATURAL_SCHEDULER_LABEL)
    monkeypatch.setenv("XPC_SERVICE_NAME", runner_cli.NATURAL_SCHEDULER_LABEL)
    monkeypatch.setattr(runner_cli.os, "getppid", lambda: 1)
    waiting, release = Event(), Event()
    result = {}

    def blocking_wait(root, start_at, phase, current, sleep, *, loader=None, native_live=False):
        assert native_live
        waiting.set()
        assert release.wait(5)
        return None, "DATED_INPUTS_UNAVAILABLE", current()

    monkeypatch.setattr(runner_cli, "wait_for_dispatch_evidence", blocking_wait)
    monkeypatch.setattr(native_source_capture, "capture_due_sources", lambda *a, **k: None)

    def run():
        try:
            result.update(runner_cli.run_scheduled_window(
                cfg, start, wait_for_deadlines=True, completion_clock=lambda: start,
                _scheduled_cli=True,
            ))
        except Exception as exc:  # the test asserts on the lock, not on downstream slot content
            result["error"] = type(exc).__name__

    thread = Thread(target=run, daemon=True)
    thread.start()
    assert waiting.wait(3)
    lock = cfg.data_dir / ".r16-writer.lock"
    probe = subprocess.run([
        sys.executable, "-c",
        "import fcntl,sys;f=open(sys.argv[1],'a+b');"
        "fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);"
        "fcntl.flock(f,fcntl.LOCK_UN)",
        str(lock),
    ], capture_output=True, text=True, timeout=5)
    release.set()
    thread.join(10)
    assert not thread.is_alive()
    assert probe.returncode == 0, probe.stderr
    assert "error" not in result and result["execution_mode"] == "NATURAL"


def test_a_daily_rejects_late_evidence_after_manager_capture(capture_home, monkeypatch):
    cfg = cfg_for(capture_home)
    start = datetime.fromisoformat(f"{DAY}T16:10:00+08:00")
    cutoff = start + timedelta(minutes=10)
    late = cutoff + timedelta(seconds=1)
    clock = start
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", "a" * 40)
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", "b" * 64)
    monkeypatch.setenv("V4_NATURAL_SCHEDULER_LABEL", runner_cli.NATURAL_SCHEDULER_LABEL)
    monkeypatch.setenv("XPC_SERVICE_NAME", runner_cli.NATURAL_SCHEDULER_LABEL)
    monkeypatch.setattr(runner_cli.os, "getppid", lambda: 1)

    def advance(seconds):
        nonlocal clock
        clock += timedelta(seconds=seconds)
        if clock == cutoff:
            clock = late  # The last sleep woke after the cutoff and the input had arrived.
            path = cfg.data_dir / "dated_inputs" / DAY / "inputs.json"
            path.parent.mkdir(parents=True)
            path.write_bytes(json_bytes({"schema": "v4_core.r16_inputs.v1", "trade_date": DAY,
                                         "a_daily": {"observed_at": late.isoformat()}}))

    def manager_capture(_cfg, scheduled):
        nonlocal clock
        assert scheduled == start and clock == late
        clock += timedelta(seconds=1)
        return {"status": "CANNOT_CONFIRM", "roles": ["manager/workbench-research"]}

    native_observations = []
    run_date = WorkflowOwner.run_date

    def observe_native(owner, day, *, asof, **kwargs):
        native_observations.append(asof)
        return run_date(owner, day, asof=asof, **kwargs)

    monkeypatch.setattr(native_source_capture, "capture_due_sources", manager_capture)
    monkeypatch.setattr(WorkflowOwner, "run_date", observe_native)
    monkeypatch.setattr(dispatch, "publish_a_daily",
                        lambda *_args: pytest.fail("A daily accepted post-cutoff evidence"))
    result = runner_cli.run_scheduled_window(
        cfg, start, completion_clock=lambda: clock, poll_sleep=advance, wait_for_deadlines=True, _scheduled_cli=True,
    )
    assert result["execution_mode"] == "NATURAL"
    assert result["workload"]["reason"] == f"A_DAILY_EVIDENCE_AFTER_READBACK:{late.isoformat()}"
    assert result["evidence_observed_through"] == cutoff.isoformat()
    assert result["completed_at"] == clock.isoformat()
    assert native_observations == [clock]


def test_bounded_error_reason_preserves_attribution():
    assert native_capture.bounded_error_reason(ValueError("CAPTURE_WINDOW_OWNER_DROP_UNAVAILABLE")) == \
        "CAPTURE_WINDOW_OWNER_DROP_UNAVAILABLE"
    assert native_capture.bounded_error_reason(ValueError("some detail here")).startswith("VALUE_ERROR:some detail")
    assert native_capture.bounded_error_reason(OSError("disk full")).startswith("OSERROR:disk full")
    assert native_capture.bounded_error_reason(ValueError("")) == "VALUE_ERROR"


def _fake_membership_fetch(url, cap, *, allowed, headers=None):
    query = parse_qs(urlparse(url).query, keep_blank_values=True)
    if "query.sse.com.cn" in url:
        page = int(query["pageHelp.beginPage"][0])
        assert query["pageHelp.pageNo"] == query["pageHelp.beginPage"] == query["pageHelp.endPage"]
        rows = [{"SECURITY_CODE": "00001", "UPDATE_DATE": DAY}, {"SECURITY_CODE": "00002", "UPDATE_DATE": DAY}]
        return json.dumps({"pageHelp": {"pageNo": page, "pageCount": 1, "pageSize": 100, "total": 2},
                           "result": rows}).encode()
    page = int(query["PAGENO"][0])
    return json.dumps([{"metadata": {"pageno": page, "pagecount": 1, "recordcount": 2,
                                     "catalogid": "SGT_GGTBDQD", "subname": DAY},
                        "data": [{"zqdm": "00001"}, {"zqdm": "00002"}], "error": None}]).encode()


def test_membership_capture_and_staging_roundtrip(capture_home):
    cfg = cfg_for(capture_home)
    now = datetime.fromisoformat(f"{DAY}T08:00:05+08:00")
    captured = native_source_capture.capture_membership(
        DAY, clock=lambda: now, fetch=_fake_membership_fetch,
    )
    assert captured["status"] == "READY" and captured["members"] == 2
    staged = native_source_capture.stage_sources(capture_home, DAY, captured["payloads"])
    assert staged["roles"] == ["announcements/connect-membership"]
    start = datetime.fromisoformat(f"{DAY}T08:00:00+08:00")
    collected = native_capture.collect_window_inputs(cfg, start, now)
    assert collected["status"] == "PARTIAL"
    assert collected["new_capture_verified"] is True
    assert "announcements/connect-membership" in collected["sources"]
    assert "workbench/hk-daily" in collected["missing_roles"]


def test_membership_late_role_records_completed_at_and_rejects_unknown_szse_date(capture_home):
    start = datetime.fromisoformat(f"{DAY}T15:40:00+08:00")
    end = start + timedelta(seconds=14)
    role = native_source_capture.MEMBERSHIP_LATE_ROLE
    times = iter((start, end))
    captured = native_source_capture.capture_membership(
        DAY, role=role, clock=lambda: next(times), fetch=_fake_membership_fetch,
    )
    payload = json.loads(captured["payloads"][role])
    assert captured["roles"] == [role] and payload["role"] == role
    assert payload["observed_at"] == end.isoformat()
    assert payload["source_timestamp"] == f"{DAY}T00:00:00+08:00"
    assert payload["source_timestamp_precision"] == "DATE_ONLY"
    native_source_capture.stage_sources(capture_home, DAY, captured["payloads"])
    collected = native_capture.collect_window_inputs(cfg_for(capture_home), start, end)
    assert role in collected["sources"]

    def undated(url, cap, **kwargs):
        raw = _fake_membership_fetch(url, cap, **kwargs)
        if "szse.cn" not in url:
            return raw
        result = json.loads(raw)
        del result[0]["metadata"]["subname"]
        return json_bytes(result)

    with pytest.raises(ValueError, match="HK_CONNECT_MEMBERSHIP_EFFECTIVE_DATE_UNAVAILABLE"):
        native_source_capture.capture_membership(DAY, role=role, clock=lambda: start, fetch=undated)


@pytest.mark.parametrize("url", [
    "http://query.sse.com.cn/source", "https://127.0.0.1/source",
    "https://query.sse.com.cn:8873/source", "https://user@query.sse.com.cn/source",
    "https://query.sse.com.cn/source#invalid", "https://untrusted.example/source",
])
def test_public_source_denies_unapproved_target_before_connection(monkeypatch, url):
    monkeypatch.setattr(native_source_capture, "HTTPSConnection", lambda *_a, **_k: pytest.fail("HTTP was started"))
    with pytest.raises(ValueError, match="SOURCE_CAPTURE_HTTP_SCOPE_DENIED"):
        native_source_capture._fetch_bytes(url, 100, allowed={urlparse(url).hostname})


def test_public_source_never_follows_redirect(monkeypatch):
    started = []

    class Redirect:
        status = 302
        headers = {"Location": "https://127.0.0.1:8873/"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class Connection:
        def __init__(self, host, *, timeout):
            started.append(host)

        def request(self, method, target, **kwargs):
            assert (method, target) == ("GET", "/source")

        def getresponse(self):
            return Redirect()

        def close(self):
            pass

    monkeypatch.setattr(native_source_capture, "HTTPSConnection", Connection)
    with pytest.raises(ValueError, match="SOURCE_CAPTURE_HTTP_STATUS_302"):
        native_source_capture._fetch_bytes("https://query.sse.com.cn/source", 100, allowed={"query.sse.com.cn"})
    assert started == ["query.sse.com.cn"]


def test_public_source_uses_release_fence_and_pins_only_public_numeric_socket(monkeypatch, tmp_path):
    launcher = Path(__file__).resolve().parents[1] / "patches/r21_act032j/entry_032j.py"
    hooks = []
    monkeypatch.setattr(sys, "addaudithook", hooks.append)
    scope = runpy.run_path(str(launcher))
    protected = tmp_path / "protected"
    scope["fence"]("public-source", {"protected_roots": [str(protected)], "legacy_paths": []})
    hook, = hooks
    for address in [("127.0.0.1", 8873), ("127.0.0.1", 11111), ("8.8.8.8", 443)]:
        with pytest.raises(PermissionError, match="OUTBOUND_SOCKET_DENIED"):
            hook("socket.connect", (None, address))
    with pytest.raises(PermissionError, match="PROTECTED_ROOT_DENIED"):
        hook("open", (str(protected / "secret"), "r", 0))
    with pytest.raises(PermissionError, match="PUBLIC_SOURCE_DNS_DENIED"):
        hook("socket.getaddrinfo", ("localhost", 443))

    addresses = [("10.0.0.3", 443)]
    connected = []

    def resolve(host, port, **kwargs):
        hook("socket.getaddrinfo", (host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address) for address in addresses]

    class FakeSocket:
        def settimeout(self, timeout):
            assert timeout == 12

        def connect(self, address):
            hook("socket.connect", (self, address))
            connected.append(address)

        def close(self):
            pass

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "socket", lambda *_args: FakeSocket())
    endpoint = ("query.sse.com.cn", 443)
    with pytest.raises(ValueError, match="NONPUBLIC_ADDRESS_DENIED"):
        native_source_capture._connect_public(endpoint, 12)
    assert not connected
    addresses[:] = [("8.8.8.8", 443)]
    native_source_capture._connect_public(endpoint, 12)
    assert connected == addresses
    with pytest.raises(PermissionError, match="OUTBOUND_SOCKET_DENIED"):
        hook("socket.connect", (None, addresses[0]))


def test_source_worker_executes_pinned_release_launcher(monkeypatch, tmp_path):
    rollout = tmp_path / "rollout"
    rollout.mkdir()
    entry = rollout / "entry_032j.py"
    entry.touch()
    home = tmp_path / "release_home"
    monkeypatch.setattr(native_source_capture, "__file__",
                        str(rollout / "runtime_source/v4_core/runner/native_source_capture.py"))
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", "a" * 64)
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", "b" * 40)
    monkeypatch.setenv("HTTPS_PROXY", "https://untrusted.example")

    def run(argv, **kwargs):
        assert argv == [sys.executable, "-IB", str(entry), "public-source", DAY, "0800", str(home)]
        assert kwargs["env"] == {"V4_RELEASE_MANIFEST_SHA256": "a" * 64, "V4_CANDIDATE_COMMIT_SHA": "b" * 40}
        return subprocess.CompletedProcess(argv, 0, stdout='{"status":"STAGED"}', stderr="")

    assert native_source_capture._child(home, DAY, "0800", runner=run) == {"status": "STAGED"}


def _tencent_fetch_factory(sessions):
    def fetch(url, cap, *, allowed, headers=None):
        query = parse_qs(urlparse(url).query)
        fields = query["param"][0].split(",")
        code = fields[0][2:]
        bars = []
        for session in sessions:
            bars.append([session, "1.0", "1.0", "1.0", "1.0", "100"])
        return json.dumps({"code": 0, "data": {"hk" + code: {"qfqday": bars}}}).encode()
    return fetch


@pytest.mark.parametrize(("day", "source_date", "signal_date"), [
    (DAY, PREVIOUS, PREVIOUS),
    ("2026-10-08", "2026-10-07", "2026-09-30"),
])
def test_hk_daily_capture_builds_tencent_qfq_payload(capture_home, monkeypatch, day, source_date, signal_date,
                                                    native_calendar, pinned_calendar):
    now = datetime.fromisoformat(f"{day}T08:00:05+08:00")
    pool_publication(capture_home, day=day, signal_date=signal_date)
    calendar = native_calendar
    start = (date.fromisoformat(source_date) - timedelta(days=120)).isoformat()
    sessions = calendar.session_window("HK", start, source_date)
    fake = _tencent_fetch_factory(sessions[-61:])
    captured = native_source_capture.capture_hk_daily(day, home=capture_home, clock=lambda: now,
                                                     fetch=fake, calendar=calendar)
    assert captured["status"] == "READY"
    payload = json.loads(captured["payloads"]["workbench/hk-daily"])
    assert payload["source_date"] == source_date and payload["observation_date"] == day
    assert payload["calendar"]["sessions"][-1] == source_date
    assert payload["date_context"]["HK"]["source_session"] == source_date
    assert payload["date_context"]["HK_CONNECT"]["source_session"] == signal_date
    assert len(payload["securities"]) == 105
    assert all(item["adjustment"] == "TENCENT_QFQ_ASOF"
               and item["provider_series_key"] == "qfqday" and "reference_adjustment_invariant" not in item
               and item["volume_unit"] == "TENCENT_REPORTED_VOLUME" for item in payload["securities"])
    cfg = SimpleNamespace(base_dir=capture_home, data_dir=capture_home / "data", logs_dir=capture_home / "logs",
                          min_free_gib=0)
    monkeypatch.setattr(native_workbench, "require_capture_config", lambda *_a, **_k: None)
    publish_at = datetime.fromisoformat(f"{day}T08:00:10+08:00")
    with pytest.raises(ValueError, match="NATIVE_V2_REQUIRED"):
        native_workbench.build_hk_workbench(cfg, day, payload, "a" * 64, publish_at, sealed_calendar=pinned_calendar)
    built, details = native_workbench.build_hk_workbench(cfg, day, payload, "a" * 64, publish_at, sealed_calendar=calendar)
    assert built["status"] == "READY"
    assert len(built["history"]) == 105
    assert len(built["scope"]) == 100
    assert details["window_gaps"] == {} and details["core_chart_count"] == 100


def test_hk_history_quarantines_unverified_raw_and_uses_independent_adjusted_close():
    def fetch(url, _cap, **_kwargs):
        if "gtimg.cn" in url:
            return json_bytes({"code": 0, "data": {"hk00001": {"day": [[PREVIOUS, 4, 4, 10, 3, 100]]}}})
        assert "/0001.HK?" in url
        point = datetime.fromisoformat(f"{PREVIOUS}T16:00:00+08:00")
        return json_bytes({"chart": {"result": [{"meta": {"symbol": "0001.HK", "currency": "HKD",
            "exchangeTimezoneName": "Asia/Hong_Kong", "dataGranularity": "1d"},
            "timestamp": [int(point.timestamp())], "indicators": {
                "quote": [{"open": [4], "high": [10], "low": [3], "close": [4], "volume": [100]}],
                "adjclose": [{"adjclose": [2]}],
            }}]}})

    raw, gap = native_source_capture._tencent_hk("00001.HK", "2026-10-01", PREVIOUS, fetch=fetch)
    assert raw is None and gap["reason"] == "TENCENT_VERIFIED_QFQ_SERIES_UNAVAILABLE"
    adjusted, _ = native_source_capture._verified_hk_history("00001.HK", "2026-10-01", PREVIOUS, fetch=fetch)
    assert adjusted["adjustment"] == HK_HISTORY_BASIS
    assert adjusted["bars"][-1]["adjusted_close"] == 2


def test_market_context_capture_fails_closed_without_source_date_workbench(capture_home):
    now = datetime.fromisoformat(f"{DAY}T08:30:05+08:00")
    pool_publication(capture_home)
    with pytest.raises(ValueError, match="MARKET_CONTEXT_WORKBENCH_SOURCE_DATE_UNAVAILABLE"):
        native_source_capture.capture_market_context(DAY, home=capture_home, clock=lambda: now,
                                                     fetch=lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))


def test_manager_input_builder_stages_a_discoverable_drop(capture_home):
    cfg = cfg_for(capture_home)
    now = datetime.fromisoformat(f"{DAY}T16:00:05+08:00")
    start = datetime.fromisoformat(f"{DAY}T16:00:00+08:00")
    native = NativePublications(cfg.data_dir, cfg.logs_dir)
    hk = native.publish(DAY, "workbench", HK_DAILY_SLOT, {"schema": "v4.native_workbench_hk_history.v1",
                        "window_gaps": {}, **SAFETY_FLAGS}, input_sha256="a" * 64,
                        observed_at=f"{DAY}T08:00:05+08:00", mode="NATURAL", run_id="hk")
    auth = native.publish(DAY, "announcements", "connect-membership", membership_payload(),
                          input_sha256="b" * 64, observed_at=f"{DAY}T08:00:05+08:00", mode="NATURAL",
                          run_id="auth")
    built = native_source_capture.build_workbench_manager_input(cfg, start, clock=lambda: now)
    assert built["status"] == "STAGED"
    assert built["hk_history_publication_id"] == hk["publication_id"]
    assert built["membership_publication_id"] == auth["publication_id"]
    collected = native_capture.collect_window_inputs(
        cfg, datetime.fromisoformat(f"{DAY}T16:10:00+08:00"), datetime.fromisoformat(f"{DAY}T16:20:00+08:00"),
    )
    assert collected["status"] == "PARTIAL"
    assert "manager/workbench-research" in collected["sources"]


def test_announcements_capture_is_injectable(capture_home):
    now = datetime.fromisoformat(f"{DAY}T15:40:05+08:00")
    member = {"role": "announcements/exact", "trade_date": DAY, "capture_mode": native_capture.REAL_CAPTURE,
              "observed_at": now.isoformat(), "source_timestamp": now.isoformat(), "fixture": False,
              "schema": "v4.hkex_documents.v1", "documents": [], **SAFETY_FLAGS}

    def fake_capture(day, *, max_documents, clock, fetch):
        assert fetch is native_source_capture._fetch_hkex
        return json_bytes(member), {"status": "PARTIAL", "body_count": 0}

    captured = native_source_capture.capture_announcements(
        DAY, home=capture_home, clock=lambda: now, hkex_capture=fake_capture,
    )
    assert captured["payloads"]["announcements/exact"] == json_bytes(member)


def test_capture_due_sources_maps_windows_without_network(monkeypatch, capture_home):
    calls = []

    def fake_child(home, day, window, *, runner):
        calls.append(window)
        return {"status": "STAGED", "window": window}

    monkeypatch.setattr(native_source_capture, "_child", fake_child)
    monkeypatch.setattr(native_source_capture, "build_workbench_manager_input",
                        lambda _cfg, start, **_kw: {"status": "STAGED", "window": start.strftime("%H%M")})
    cfg = cfg_for(capture_home)
    assert native_source_capture.capture_due_sources(cfg, datetime.fromisoformat(f"{DAY}T08:00:05+08:00")) == \
        {"status": "STAGED", "window": "0800"}
    assert native_source_capture.capture_due_sources(cfg, datetime.fromisoformat(f"{DAY}T20:00:05+08:00")) is None
    assert native_source_capture.capture_due_sources(cfg, datetime.fromisoformat(f"{DAY}T16:10:05+08:00")) == \
        {"status": "STAGED", "window": "1610"}
    assert native_source_capture.capture_due_sources(cfg, datetime.fromisoformat(f"{DAY}T16:00:05+08:00")) is None
    assert calls == ["0800"]


def test_futu_late_continuous_window_requests_hk_only(capture_home):
    cfg = cfg_for(capture_home)
    a_rows = [{"symbol": "600001.SH"}]
    hk_rows = [{"symbol": f"{i:05d}.HK", "target_date": DAY} for i in range(1, 101)]
    NativePublications(cfg.data_dir, cfg.logs_dir).publish(DAY, "pool", "d1", {
        "pools": {"a_share_main_pool": {"market": "A", "rows": a_rows},
                  "hk_connect_pool": {"status": "READY", "rows": hk_rows,
                                      "source_binding": {"role": "HK_CONNECT_D1_TOP100_0_2"}}},
    }, input_sha256="d" * 64, observed_at=f"{DAY}T09:25:00+08:00", mode="NATURAL", run_id="late-fixture")
    called = []

    class Quote:
        def get_market_snapshot(self, codes):
            called.extend(codes)
            rows = [{**dict.fromkeys(("open_price", "high_price", "low_price", "last_price", "prev_close_price"), 10),
                     "code": code, "name": "FIXTURE", "turnover": 1000,
                     "update_time": f"{DAY} 15:54:59"} for code in codes]
            return 0, SimpleNamespace(to_dict=lambda **_kw: rows)

        def close(self):
            pass

    start = datetime.fromisoformat(f"{DAY}T15:55:00+08:00")
    result = native_capture.prepare_futu_stage_snapshot(cfg, start, "stage/STAGE_1545_1555",
                                                        clock=lambda: start, open_quote=Quote)
    assert result["status"] == "STAGED" and result["history_requests"] == 0, result
    assert len(called) == 100 and all(code.startswith("HK.") for code in called)
    assert set(result["market_counts"]) == {"HK"}


def test_workbench_manager_without_market_context_stays_partial(capture_home, monkeypatch):
    plan_cfg = SimpleNamespace(base_dir=capture_home, data_dir=capture_home / "data",
                               logs_dir=capture_home / "logs", min_free_gib=0)
    day, previous = DAY, PREVIOUS
    now = datetime.fromisoformat(f"{day}T16:00:05+08:00")
    native = NativePublications(plan_cfg.data_dir, plan_cfg.logs_dir)
    pool = pool_publication(capture_home)
    auth = native.publish(day, "announcements", "connect-membership", membership_payload(members=(
        f"{i:05d}.HK" for i in range(1, 101)), day=day), input_sha256="b" * 64,
        observed_at=f"{day}T08:00:05+08:00", mode="NATURAL", run_id="auth")
    sessions = [(datetime.fromisoformat(previous) - timedelta(days=i)).date().isoformat()
                for i in reversed(range(61))]
    full = [{"trade_date": session, "open": 4, "high": 10, "low": 3, "close": 4,
             "adjusted_close": 2, "volume": 100} for session in sessions]
    source = {"observation_date": day, "source_date": previous, "captured_at": f"{day}T08:00:05+08:00",
              "source_refs": {"calendar": {"sha256": "d" * 64, "provenance": "test"}},
              "calendar": {"sessions": sessions, "sha256": "d" * 64,
                           "source_url": "https://www.hkex.com.hk/calendar"},
              "securities": [{"symbol": row["symbol"], "source_sha256": "e" * 64, "data_currency": "HKD",
                              "adjustment": HK_HISTORY_BASIS,
                              "source_url": "https://query1.finance.yahoo.com/chart", "bars": full}
                             for row in pool["payload"]["pools"]["hk_connect_pool"]["rows"]],
              **SAFETY_FLAGS}
    # Verify a historical source binds original calendar bytes before publishing.
    monkeypatch.setattr(native_workbench, "require_capture_config", lambda *_a, **_k: None)
    with pytest.raises(ValueError, match="HISTORICAL_REPLAY_REQUIRED"):
        native_workbench.build_hk_workbench(plan_cfg, day, source, "f" * 64, now)
    with pytest.raises(ValueError, match="HISTORICAL_CALENDAR_UNPINNED"):
        native_workbench.build_hk_workbench(plan_cfg, day, source, "f" * 64, now, historical_replay=True)
    calendar_raw = b"%PDF archived holiday fixture"
    calendar_sha = sha256(calendar_raw).hexdigest()
    calendar_ref = source["source_refs"]["calendar"]
    calendar_ref.update(path=f"{calendar_sha}.pdf", sha256=calendar_sha)
    source["calendar"]["sha256"] = calendar_sha
    staging = plan_cfg.data_dir / "native_inputs" / day / "staged"
    staging.mkdir(parents=True, exist_ok=True)
    (staging / calendar_ref["path"]).write_bytes(calendar_raw)
    payload, details = native_workbench.build_hk_workbench(
        plan_cfg, day, source, "f" * 64, now, historical_replay=True,
    )
    hk = native.publish(day, "workbench", HK_DAILY_SLOT, payload, input_sha256="f" * 64,
                        observed_at=f"{day}T08:00:05+08:00", mode="NATURAL", run_id="hk")
    disclosure = native.publish(day, "announcements", "exact", {"body_count": 6, "pdf_candidates": 143},
                                input_sha256="1" * 64, observed_at=f"{day}T15:40:10+08:00",
                                mode="NATURAL", run_id="disclosure")
    late_review = native.publish(day, "review", "close", {}, input_sha256="2" * 64,
                                 observed_at=f"{day}T21:15:00+08:00", mode="NATURAL", run_id="review")
    refs = {"schema": "v4.native_workbench_manager_input.v1", "observed_at": now.isoformat(),
            "hk_history_publication_id": hk["publication_id"],
            "membership_publication_id": auth["publication_id"],
            "announcements_exact_publication_id": disclosure["publication_id"]}
    plan = WorkflowOwner(plan_cfg)._workbench_manager(day, "workbench-research", refs, now)
    assert plan["lanes"]["oversold"]["status"] in {"PARTIAL", "READY"}
    assert plan["lanes"]["us_mapping"]["status"] == "CANNOT_CONFIRM"
    assert "WORKBENCH_MARKET_CONTEXT_PUBLICATION_UNAVAILABLE" in plan["lanes"]["us_mapping"]["cannot_confirm"]
    assert plan["lanes"]["oversold"]["coverage"]["window_coverage_label"] == "100 图 / 100 核心 / 100 完整 61 日 / 0 待核"
    assert plan["lanes"]["announcement"]["coverage"]["body_count"] == 6
    assert plan["workbench_source_sha256s"]["announcements_exact"] == "1" * 64
    with pytest.raises(ValueError, match="WORKBENCH_MANAGER_DEPENDENCY_AFTER_CUTOFF_OR_MISSING:review_close"):
        WorkflowOwner(plan_cfg)._workbench_manager(
            day, "workbench-research", {**refs, "review_close_publication_id": late_review["publication_id"]}, now,
        )
