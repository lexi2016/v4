from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from threading import Event

import pytest

from v4_core.contracts.workflows import SAFE
from v4_core.runner import preopen_board_gate as gate
from v4_core.runner.plan import plan_for_date
from v4_core.runner.plan_dispatch import PlanDispatcher, SourceDecision, TaskContext
from v4_core.runner.plan_ledger import PlanLedger, RecoveryInput
from v4_core.runner.state import publish_json


DAY = "2026-12-02"
NEXT_DAY = "2026-12-03"
NOW = datetime.fromisoformat(f"{DAY}T07:00:01+08:00")
SEAL = "a" * 64
OTHER_SEAL = "b" * 64
COMMIT = "verified-release"
PREOPEN_TASK = "fixed:0700:preopen_research"
HOURLY_TASK = "fixed:0700:hourly_research"


def _pass(*_):
    return {"status": "PASS", "observation_date": DAY, "source_date": "2026-12-01",
            "checks": {name: {"status": "PASS"} for name in ("d35c", "perfect_group", "stage7")}}


def _fail(*_):
    raise RuntimeError("simulated child failure")


def _plan(logs):
    ledger = PlanLedger(logs / "execution_plan", origin=gate.NATURAL_OBSERVER)
    ledger.register(DAY, plan_for_date(DAY), at=NOW)
    return ledger


def _run_natural(logs, ledger, key, attempt_id, *, execute=_pass, window="0700", seal=SEAL):
    return gate.run_gate(logs, DAY, {}, commit=COMMIT, release_seal=seal, execute=execute,
                         origin=gate.NATURAL_OBSERVER, window=window, attempt_id=attempt_id,
                         plan=ledger, event_key=key)


def test_controlled_and_historical_status_cannot_be_used_as_current_natural(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    replay = gate.run_gate(logs, DAY, {}, commit=COMMIT, release_seal=SEAL, execute=_pass,
                           origin="CONTROLLED_REPLAY", window="0700", attempt_id="replay")
    assert gate.read_gate(logs, DAY)["status"] == "NOT_RUN"
    assert gate.read_gate(logs, DAY)["availability"] == "WAITING_INPUT"
    assert gate.read_gate(logs, NEXT_DAY)["availability"] == "NOT_DUE"
    assert gate.read_gate(logs, DAY, origin="CONTROLLED_REPLAY", release_seal=SEAL,
                          window="0700", attempt_id="replay") == replay
    assert gate.read_gate(logs, DAY, release_seal=SEAL, commit=COMMIT)["status"] == "NOT_RUN"
    assert gate.read_gate(logs, DAY, origin=gate.NATURAL_OBSERVER)["status"] == "NOT_RUN"

    old_default = gate.run_gate(logs, DAY, {}, commit=COMMIT, release_seal=SEAL, execute=_pass)
    assert old_default["origin"] == "CONTROLLED_LEGACY"
    assert gate.read_gate(logs, DAY, origin=gate.NATURAL_OBSERVER, attempt_id=old_default["attempt_id"])["status"] == "NOT_RUN"

    legacy = {**_pass(), **SAFE, "observation_date": NEXT_DAY, "schema": "v4.preopen_board_gate.v1",
              "origin": gate.NATURAL_OBSERVER, "window": "0700", "commit": COMMIT,
              "release_manifest_sha256": SEAL}
    publish_json(logs / "preopen_board_gate" / f"{NEXT_DAY}.json", legacy)
    assert gate.read_gate(logs, NEXT_DAY, release_seal=SEAL, commit=COMMIT)["status"] == "NOT_RUN"
    assert gate.read_gate(logs, NEXT_DAY)["status"] == "NOT_RUN"


def test_natural_read_is_scoped_to_the_exact_plan_window_seal_and_attempt(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    ledger = _plan(logs)
    natural = ledger.claim(DAY, PREOPEN_TASK, at=NOW, release_sha256=SEAL)
    attempt_id = natural["attempt_id"]
    with pytest.raises(ValueError, match="NATURAL_PLAN_REQUIRED"):
        gate.run_gate(logs, DAY, {}, commit=COMMIT, release_seal=SEAL, execute=_pass,
                      origin=gate.NATURAL_OBSERVER)
    for options in ({"window": "0810"}, {"seal": OTHER_SEAL}):
        with pytest.raises(ValueError, match="NATURAL_ATTEMPT_CHANGED"):
            _run_natural(logs, ledger, PREOPEN_TASK, attempt_id, **options)
    good = _run_natural(logs, ledger, PREOPEN_TASK, attempt_id)
    pending = gate.read_gate(logs, DAY, release_seal=SEAL, commit=COMMIT)
    assert (pending["status"], pending["reason"], pending["attempt_id"]) == (
        "BLOCKED", "PREOPEN_GATE_PLAN_COMMIT_PENDING", attempt_id)
    assert "checks" not in pending
    assert gate.read_gate(logs, DAY, release_seal=OTHER_SEAL)["reason"] == "PREOPEN_GATE_RECEIPT_RELEASE_CHANGED"
    assert gate.read_gate(logs, DAY, commit="another")["reason"] == "PREOPEN_GATE_RECEIPT_RELEASE_CHANGED"
    assert gate.read_gate(logs, DAY, attempt_id="older")["reason"] == "PREOPEN_GATE_RECEIPT_ATTEMPT_CHANGED"
    assert gate.read_gate(logs, DAY, window="0810", release_seal=SEAL)["status"] == "NOT_RUN"
    assert gate.read_gate(logs, NEXT_DAY, release_seal=SEAL)["status"] == "NOT_RUN"
    with pytest.raises(ValueError, match="ATTEMPT_ALREADY_RECORDED"):
        _run_natural(logs, ledger, PREOPEN_TASK, attempt_id, execute=_fail)

    monkeypatch.setattr(gate, "_now", lambda: NOW + timedelta(minutes=11))
    assert gate.read_gate(logs, DAY, release_seal=SEAL)["reason"] == "PREOPEN_GATE_NATURAL_ATTEMPT_CHANGED"
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    ledger.complete(DAY, PREOPEN_TASK, attempt_id, at=NOW, status="DONE", refs=(gate._result_ref(logs, good),))
    assert gate.read_gate(logs, DAY, release_seal=SEAL, commit=COMMIT) == good
    current = gate._scope(logs, DAY, "0700", gate.NATURAL_OBSERVER) / "current.json"
    publish_json(current, {**good, "verified_at": (NOW + timedelta(seconds=1)).isoformat()})
    assert gate.read_gate(logs, DAY, release_seal=SEAL)["reason"] == "PREOPEN_GATE_NATURAL_VERIFICATION_TIME_UNBOUND"
    publish_json(current, good)
    # The API verifies the actual archived bytes as well as the plan reference.
    gate._attempt_path(logs, good).write_bytes(gate._attempt_path(logs, good).read_bytes() + b" ")
    assert gate.read_gate(logs, DAY, release_seal=SEAL)["reason"] == "PREOPEN_GATE_PLAN_RECEIPT_UNCOMMITTED"


def test_older_late_pass_can_never_replace_a_newer_natural_block(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    ledger = _plan(logs)
    old = ledger.claim(DAY, PREOPEN_TASK, at=NOW, release_sha256=SEAL)["attempt_id"]
    new = ledger.claim(DAY, HOURLY_TASK, at=NOW, release_sha256=SEAL)["attempt_id"]
    started, release = Event(), Event()

    def delayed(*args):
        started.set()
        assert release.wait(5)
        return _pass(*args)

    with ThreadPoolExecutor(max_workers=1) as pool:
        previous = pool.submit(_run_natural, logs, ledger, PREOPEN_TASK, old, execute=delayed)
        try:
            assert started.wait(5)
            pending = gate.read_gate(logs, DAY, release_seal=SEAL)
            assert (pending["status"], pending["attempt_id"], pending["verified_at"]) == ("BLOCKED", old, None)
            current = _run_natural(logs, ledger, HOURLY_TASK, new, execute=_fail)
            assert (current["status"], current["reason"], current["attempt_id"]) == ("BLOCKED", "PREOPEN_GATE_RUNTIMEERROR", new)
        finally:
            release.set()
        previous_pass = previous.result(timeout=5)
    assert previous_pass["status"] == "PASS"
    assert gate.read_gate(logs, DAY, release_seal=SEAL) == current
    assert gate.read_gate(logs, DAY, attempt_id=old)["status"] == "NOT_RUN"
    old_receipt = logs / "preopen_board_gate" / DAY / "0700" / gate.NATURAL_OBSERVER / "attempts" / f"{old}.json"
    assert json.loads(old_receipt.read_bytes()) == previous_pass


def test_reconciled_plan_cannot_keep_its_earlier_receipt(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    ledger = _plan(logs)
    old = ledger.claim(DAY, PREOPEN_TASK, at=NOW, release_sha256=SEAL)["attempt_id"]
    assert _run_natural(logs, ledger, PREOPEN_TASK, old)["status"] == "PASS"
    ledger.complete(DAY, PREOPEN_TASK, old, at=NOW, status="FAILED", reason="fixture failure")
    failed = gate.read_gate(logs, DAY, release_seal=SEAL)
    assert (failed["status"], failed["reason"]) == ("NOT_RUN", "PREOPEN_GATE_PLAN_RECEIPT_UNCOMMITTED")
    ledger.recover(DAY, PREOPEN_TASK, at=NOW, evidence=RecoveryInput(DAY, PREOPEN_TASK, OTHER_SEAL, NOW))
    assert gate.read_gate(logs, DAY, release_seal=SEAL)["status"] == "NOT_RUN"
    recovery = ledger.claim(DAY, PREOPEN_TASK, at=NOW, release_sha256=SEAL)["attempt_id"]
    with pytest.raises(ValueError, match="NATURAL_ATTEMPT_CHANGED"):
        _run_natural(logs, ledger, PREOPEN_TASK, recovery)


@pytest.mark.parametrize("execute", [
    lambda *_: {},
    lambda *_: {**_pass(), "observation_date": NEXT_DAY},
    lambda *_: {**_pass(), "checks": {"d35c": {"status": "BLOCKED"}}},
    lambda *_: {**_pass(), "unsafe_metric": float("nan")},
])
def test_invalid_child_result_replaces_earlier_controlled_pass_with_block(tmp_path, execute):
    logs = tmp_path.resolve()
    initial = gate.run_gate(logs, DAY, {}, commit=COMMIT, release_seal=SEAL, execute=_pass)
    blocked = gate.run_gate(logs, DAY, {}, commit=COMMIT, release_seal=SEAL, execute=execute)
    assert blocked["attempt_id"] != initial["attempt_id"]
    assert (blocked["status"], blocked["reason"]) == ("BLOCKED", "PREOPEN_GATE_VALUEERROR")
    assert gate.read_gate(logs, DAY, origin="CONTROLLED_LEGACY") == blocked


_BROWSER = {"node": "/sealed-fixture/node", "playwright": "/sealed-fixture/playwright.js"}
_PROTECTED = ("/protected-legacy-fixture",)
_SCHEDULED = NOW.replace(second=0)


def _context(attempt_id, *, seal=SEAL, mode="NATURAL", when=_SCHEDULED):
    return TaskContext(
        execution_date=DAY, event_key=PREOPEN_TASK, task="preopen_research", scheduled_for=when,
        capture_from=None, capture_through=None, attempt_id=attempt_id, execution_mode=mode, release_sha256=seal,
        session_scopes=(), recovery_input=None, heartbeat=lambda: None,
    )


def _owner(logs, ledger, execute, *, config=_BROWSER, roots=_PROTECTED):
    return gate.make_preopen_gate_owner(
        logs, plan=ledger, config=config, release_seal=SEAL, commit=COMMIT, protected_roots=roots, execute=execute,
    )


def _receipt_for_ref(logs, ref):
    namespace, digest, path = ref.split(":", 2)
    assert namespace == "preopen_gate"
    assert not path.startswith("/")
    raw = (logs / path).read_bytes()
    assert sha256(raw).hexdigest() == digest
    return json.loads(raw)


def test_dispatch_claims_real_natural_context_and_commits_exact_stage_gap_receipt(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    ledger = PlanLedger(logs / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    calls = []

    def stage_gap(day, config, roots, *, timeout):
        calls.append((day, config, roots, timeout))
        attempt = ledger.read(DAY)["events"][PREOPEN_TASK]["attempts"][-1]
        pending = gate.read_gate(logs, DAY, release_seal=SEAL, attempt_id=attempt["attempt_id"])
        assert (pending["status"], pending["verified_at"]) == ("BLOCKED", None)
        return {**_pass(), "status": "PASS_WITH_STAGE7_GAP", "checks": {
            **_pass()["checks"], "stage7": {"status": "GAP_ONLY", "reason": "A_EXACT_MINUTES_UNAVAILABLE"},
        }}

    dispatcher = PlanDispatcher(
        ledger, clock=lambda: NOW, release_sha256=SEAL,
        resolve_source=lambda *_: SourceDecision("READY", "FIXTURE_DAILY_SCOPE"),
        owners={"preopen_research": _owner(logs, ledger, stage_gap)},
    )
    dispatcher.tick()
    event = ledger.read(DAY)["events"][PREOPEN_TASK]
    attempt = event["attempts"][-1]
    assert calls == [(DAY, _BROWSER, _PROTECTED, 35.0)]
    assert attempt["status"] == "PARTIAL"
    assert attempt["reason"] == "PREOPEN_GATE_STAGE7_GAP:A_EXACT_MINUTES_UNAVAILABLE"
    receipt = _receipt_for_ref(logs, attempt["refs"][0])
    assert receipt["status"] == "PASS_WITH_STAGE7_GAP"
    assert receipt["attempt_id"] == attempt["attempt_id"]
    assert receipt["plan_ref"]["origin"] == "NATURAL_ADMITTED_OWNER"
    assert gate.read_gate(logs, DAY, release_seal=SEAL, attempt_id=receipt["attempt_id"]) == receipt


def test_preopen_gate_cannot_cross_the_fixed_window_even_with_live_lease(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    near_deadline = _SCHEDULED + timedelta(seconds=110)
    deadline = _SCHEDULED + timedelta(seconds=120)
    current = near_deadline
    monkeypatch.setattr(gate, "_now", lambda: current)
    ledger = _plan(logs)
    attempt = ledger.claim(DAY, PREOPEN_TASK, at=near_deadline, release_sha256=SEAL)

    def too_late(day, config, roots, *, timeout):
        nonlocal current
        assert timeout == 10.0
        current = deadline
        return _pass()

    result = _owner(logs, ledger, too_late)(_context(attempt["attempt_id"]))
    assert (result.status, result.reason) == ("FAILED", "PREOPEN_GATE_WINDOW_ELAPSED")
    receipt = _receipt_for_ref(logs, result.refs[0])
    assert receipt["status"] == "BLOCKED"
    assert gate.read_gate(logs, DAY, release_seal=SEAL) == receipt


def test_missing_policy_blocks_the_verified_natural_attempt_before_browser(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    ledger = _plan(logs)
    attempt = ledger.claim(DAY, PREOPEN_TASK, at=NOW, release_sha256=SEAL)

    def never(*_args, **_kwargs):
        pytest.fail("Chrome called without sealed policy")

    result = _owner(logs, ledger, never, config=None)(_context(attempt["attempt_id"]))
    assert (result.status, result.reason) == ("FAILED", "PREOPEN_GATE_BROWSER_POLICY_UNBOUND")
    receipt = _receipt_for_ref(logs, result.refs[0])
    assert (receipt["origin"], receipt["status"]) == (gate.NATURAL_OBSERVER, "BLOCKED")
    assert gate.read_gate(logs, DAY, release_seal=SEAL) == receipt


def test_wrong_or_controlled_plan_attempts_only_leave_rejection_evidence(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    ledger = _plan(logs)
    attempt = ledger.claim(DAY, PREOPEN_TASK, at=NOW, release_sha256=SEAL)
    context = _context(attempt["attempt_id"])

    def never(*_args, **_kwargs):
        pytest.fail("Chrome called with an invalid natural claim")

    owner = _owner(logs, ledger, never)
    for invalid, reason in (
        (replace(context, attempt_id="foreign"), "PREOPEN_GATE_NATURAL_PROOF_UNAVAILABLE"),
        (replace(context, attempt_id="replay", execution_mode="RECOVERY"), "PREOPEN_GATE_PLAN_CONTEXT_UNBOUND"),
        (replace(context, attempt_id="other-window", scheduled_for=NOW), "PREOPEN_GATE_SCHEDULED_WINDOW_UNBOUND"),
        (replace(context, attempt_id="other-release", release_sha256=OTHER_SEAL), "PREOPEN_GATE_PLAN_CONTEXT_UNBOUND"),
    ):
        result = owner(invalid)
        assert (result.status, result.reason) == ("FAILED", reason)
        receipt = _receipt_for_ref(logs, result.refs[0])
        assert (receipt["origin"], receipt["status"]) == ("REJECTED_PLAN_CONTEXT", "BLOCKED")
        assert gate.read_gate(logs, DAY, attempt_id=invalid.attempt_id, release_seal=SEAL)["status"] == "NOT_RUN"

    controlled = PlanLedger(logs / "controlled_plan", origin="CONTROLLED_ADMITTED_OWNER")
    controlled.register(DAY, plan_for_date(DAY), at=NOW)
    attempt = controlled.claim(DAY, PREOPEN_TASK, at=NOW, release_sha256=SEAL)
    rejected = _owner(logs, controlled, never)(_context(attempt["attempt_id"]))
    assert (rejected.status, rejected.reason) == ("FAILED", "PREOPEN_GATE_NATURAL_PROOF_UNAVAILABLE")
    assert _receipt_for_ref(logs, rejected.refs[0])["origin"] == "REJECTED_PLAN_CONTEXT"
    assert gate.read_gate(logs, DAY, release_seal=SEAL)["status"] == "NOT_RUN"


def test_browser_process_boundary_failure_records_natural_block(tmp_path, monkeypatch):
    logs = tmp_path.resolve()
    monkeypatch.setattr(gate, "_now", lambda: NOW)
    ledger = _plan(logs)
    attempt = ledger.claim(DAY, PREOPEN_TASK, at=NOW, release_sha256=SEAL)

    def subprocess_denied(*_args, **_kwargs):
        raise PermissionError("sealed fence has no Chrome capability")

    result = _owner(logs, ledger, subprocess_denied)(_context(attempt["attempt_id"]))
    assert (result.status, result.reason) == ("FAILED", "PREOPEN_GATE_PERMISSIONERROR")
    assert gate.read_gate(logs, DAY, release_seal=SEAL) == _receipt_for_ref(logs, result.refs[0])


def test_chrome_blocks_before_direct_browser_io(monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail("direct Chrome must block before process, socket or runtime I/O")

    monkeypatch.setattr(gate.subprocess, "Popen", unexpected)
    monkeypatch.setattr(gate, "_read_http", unexpected)
    monkeypatch.setattr(gate, "_sandbox_profile", unexpected)
    result = gate._chrome(DAY, {"node": "/unread-node", "playwright": "/unread-entry"}, _PROTECTED)
    assert result == {"status": "BLOCKED", "observation_date": DAY,
                      "reason": "PREOPEN_CHROME_CRASHPAD_PROCESS_UNADMITTED"}


def test_broker_uses_one_composite_for_artifacts_and_stage7_before_any_connection():
    from urllib.parse import parse_qs, urlsplit

    responses = []

    def transfer(method, path, _deadline):
        responses.append((method, path))
        body = {"composite_publication_id": SEAL, "days": [
            {"source_date":"2026-12-01","observation_date":DAY,"revision":SEAL,"generation":OTHER_SEAL},
        ]}
        return 200, {"content-type":"application/json"}, json.dumps(body).encode()

    broker = gate._GateReadBroker(DAY, transfer=transfer)

    def receive(method, path):
        return broker.reply({"method":method, "url":gate._ORIGIN+path}, 100)

    source = gate._PANEL + "/days/2026-12-01"
    denied_before_history = receive("GET", source + "/formula-daily-k/002014.SZ")
    assert denied_before_history["reason"] == "SCOPE_DENIED" and not responses
    assert receive("GET", gate._HISTORY)["ok"] and broker.pin == SEAL
    assert receive("GET", gate._HISTORY)["ok"] and len(responses) == 1
    candidates = (
        ("POST", source + "/formula-daily-k/002014.SZ", "METHOD_DENIED"),
        ("GET", source + "?revision=" + OTHER_SEAL, "SCOPE_DENIED"),
        ("GET", source + "?revision=" + SEAL + "&revision=" + SEAL, "SCOPE_DENIED"),
        ("GET", gate._D1_PATH + "?date=20261201", "SCOPE_DENIED"),
        ("GET", source + "/perfect-pattern/original/report", "SCOPE_DENIED"),
        ("GET", "/research-panel/%2e%2e/gate.js", "SCOPE_DENIED"),
        ("GET", "/api/v4/workbench/stage/ensure", "SCOPE_DENIED"),
    )
    for method, path, reason in candidates:
        assert receive(method, path)["reason"] == reason
    assert broker.reply({"method":"GET","url":"http://127.0.0.1:59999/assets/fixture.js"}, 100)["reason"] == "SCOPE_DENIED"
    assert len(responses) == 1, "A denied method/authority/path reached the transport"
    for path, query in (
        (source + "/formula-daily-k/002014.SZ", {"revision":[SEAL]}),
        (source + "/observations", {"revision":[SEAL], "observation_date":[DAY]}),
        (source + "/perfect-pattern/original/report?sha256=" + OTHER_SEAL, {"revision":[SEAL], "sha256":[OTHER_SEAL]}),
        (gate._PANEL + "/perfect-pattern?close_date=2026-12-01", {
            "revision":[SEAL], "close_date":["2026-12-01"], "observation_date":[DAY]}),
        (gate._D1_PATH + "?date=20261202&limit=3", {"publication_id":[SEAL], "date":["20261202"], "limit":["3"]}),
    ):
        assert receive("GET", path)["ok"]
        assert parse_qs(urlsplit(responses[-1][1]).query) == query


def test_sealed_broker_rejects_wrong_history_identity_before_further_connections():
    from v4_core.runner.preopen_board_gate import _GateReadBroker, _ORIGIN, _HISTORY

    contacted = []

    def transfer(method, path, deadline):
        contacted.append((method, path))
        old = "a" * 64
        return 200, {}, json.dumps({"composite_publication_id": old, "days": [
            {"source_date": "2026-12-01", "observation_date": "2026-12-02", "revision": old,
             "generation": "b" * 64},
        ]}).encode()

    broker = _GateReadBroker("2026-12-02", transfer, expected_pin="c" * 64)
    assert broker.reply({"method": "GET", "url": _ORIGIN + _HISTORY}, 100) == {
        "ok": False, "reason": "HISTORY_COMPOSITE_MISMATCH",
    }
    wrong_day = _ORIGIN + "/api/v4/research/workbench/days/2026-12-01?revision=" + "a" * 64
    assert broker.reply({"method": "GET", "url": wrong_day}, 100) == {"ok": False, "reason": "SCOPE_DENIED"}
    assert contacted == [("GET", _HISTORY)]
    assert broker.refused == broker.provenance_rejections == 1
