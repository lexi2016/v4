from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from stage_center.hk_stage8 import rtdata
from stage_center.hk_stage8.watchdog import inspect_claim


FUTU = SimpleNamespace(RET_OK=0, SubType=SimpleNamespace(RT_DATA="RT_DATA"))
CODES = tuple(f"HK.{n:05d}" for n in range(1, 101))
STAGE = "STAGE_1545_1555"


class Gateway:
    def __init__(self, *, retire_behavior="ok", foreign=0, rows=None):
        self.now = 0.0
        self.conn = 9
        self.foreign = foreign
        self.leases = {}
        self.withheld = 0
        self.events = []
        self.retire_behavior = retire_behavior
        self.rows = rows
        self.waiting = Event()
        self.release_wait = None

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.waiting.set()
        if self.release_wait is not None:
            assert self.release_wait.wait(timeout=4)
        self.now += seconds
        if self.retire_behavior == "reconnect":
            self.conn += 1

    def get_sync_conn_id(self):
        return self.conn

    def query_subscription(self, *, is_all_conn):
        assert is_all_conn is False
        self.now += 0.004
        self.events.append(("query", self.now, tuple(self.leases)))
        total = len(self.leases) + self.foreign + self.withheld
        return 0, {"total_used": total, "remain": 100 - total, "own_used": len(self.leases),
                   "sub_list": {"RT_DATA": list(self.leases)}}

    def subscribe(self, codes, subtypes, *, subscribe_push):
        assert subtypes == ["RT_DATA"] and subscribe_push is False
        assert len(codes) <= 30 and self.foreign + len(codes) + len(self.leases) <= 100
        assert set(codes).isdisjoint(self.leases)
        self.now += 0.02
        self.events.append(("subscribe", self.now, tuple(codes)))
        self.leases.update(dict.fromkeys(codes, self.now))
        return 0, None

    def get_rt_data(self, code):
        assert code in self.leases
        self.now += 0.035
        self.events.append(("get", self.now, (code,)))
        return 0, self.rows.get(code, []) if self.rows is not None else [{"code": code, "time": "15:55:00"}]

    def unsubscribe(self, codes, subtypes):
        assert subtypes == ["RT_DATA"]
        assert all(self.now - self.leases[c] >= 60 for c in codes)
        self.events.append(("unsubscribe", self.now, tuple(codes)))
        self.now += 0.02
        for code in codes:
            del self.leases[code]
        if self.retire_behavior == "missing_credit":
            self.withheld += len(codes)
        return (-1, "negative ACK with changed membership") if self.retire_behavior == "bad_ack" else (0, None)

    def close(self):
        self.events.append(("close", self.now, tuple(self.leases)))


def fetch(gateway, **kwargs):
    return rtdata._fetch_hk_stage8_rtdata(CODES, quote_context_factory=lambda **_: gateway,
                                        futu_module=FUTU, clock=gateway.clock, sleep=gateway.sleep,
                                        **kwargs)


def test_single_context_30_30_30_10_then_deferred_verified_cleanup():
    gateway = Gateway()
    cutoff = 60

    def acquired(snapshot):
        assert snapshot["completed_code_count"] == 100
        assert not [e for e in gateway.events if e[0] in {"unsubscribe", "close"}]
        gateway.events.append(("frozen", gateway.now, ()))

    result = fetch(gateway, deadline=cutoff, on_acquired=acquired)
    assert [len(e[2]) for e in gateway.events if e[0] == "subscribe"] == [30, 30, 30, 10]
    assert all(at < cutoff for action, at, _ in gateway.events if action in {"get", "frozen"})
    assert [len(e[2]) for e in gateway.events if e[0] == "unsubscribe"] == [30, 30, 30, 10]
    assert len({code for op, _, codes in gateway.events if op == "unsubscribe" for code in codes}) == 100
    assert result["lease_cleanup"]["status"] == "VERIFIED"
    assert result["lease_cleanup"]["verified_released_codes"] == list(CODES)
    assert result["lease_cleanup"]["initial_global_remain"] == result["lease_cleanup"]["final_global_remain"] == 100
    assert gateway.events[-1][0] == "close"


@pytest.mark.parametrize("behavior", ["bad_ack", "missing_credit", "reconnect"])
def test_incomplete_cleanup_cannot_claim_quota_recovery(behavior):
    gateway = Gateway(retire_behavior=behavior)
    result = fetch(gateway, deadline=60)
    cleanup = result["lease_cleanup"]
    assert result["completed_code_count"] == 100
    assert cleanup["status"] == "CANNOT_CONFIRM"
    assert cleanup["verified_released_codes"] == []
    if behavior == "reconnect":
        assert not [e for e in gateway.events if e[0] == "unsubscribe"]
    else:
        # Membership gone (including negative ACK) may never cause a duplicate unsubscribe.
        assert len([e for e in gateway.events if e[0] == "unsubscribe"]) == 4


def test_foreign_five_never_get_touched_and_acquisition_is_partial():
    gateway = Gateway(foreign=5)
    result = fetch(gateway, deadline=60)
    assert [len(e[2]) for e in gateway.events if e[0] == "subscribe"] == [30, 30, 30, 5]
    assert result["completed_code_count"] == 95
    assert result["missing_codes"] == CODES[-5:]
    assert result["lease_cleanup"]["initial_global_remain"] == result["lease_cleanup"]["final_global_remain"] == 95
    assert len(result["lease_cleanup"]["verified_released_codes"]) == 95


def test_late_return_not_presented_as_acquired():
    gateway = Gateway()
    provider_get = gateway.get_rt_data

    def slow_latest(code):
        result = provider_get(code)
        gateway.now = 60
        return result

    gateway.get_rt_data = slow_latest
    result = fetch(gateway, deadline=60)
    assert not result["rows"] and not result["raw_rows"]
    assert result["missing_codes"] == CODES
    assert result["lease_cleanup"]["verified_released_codes"] == list(CODES[:30])


def test_actual_non_daemon_owner_retains_claim_and_binds_immutable_receipt(tmp_path, monkeypatch):
    gateway = Gateway()
    gateway.release_wait = Event()
    opened = []
    implementation = rtdata._fetch_hk_stage8_rtdata

    def injected(codes, *, deadline, on_acquired):
        opened.append(tuple(codes))
        return implementation(codes, quote_context_factory=lambda **_: gateway, futu_module=FUTU,
                              clock=gateway.clock, sleep=gateway.sleep, deadline=60, on_acquired=on_acquired)

    monkeypatch.setattr(rtdata, "_fetch_hk_stage8_rtdata", injected)
    actual_persist = rtdata._persist_stage8_lease_cleanup
    receipt_written = Event()

    def checked_persist(*args):
        actual_persist(*args)
        receipt_written.set()

    monkeypatch.setattr(rtdata, "_persist_stage8_lease_cleanup", checked_persist)
    now = datetime.now(rtdata._SHANGHAI)
    kwargs = dict(trade_date=now.strftime("%Y%m%d"), stage_id=STAGE, codes=CODES,
                  acquisition_end=now + timedelta(seconds=8))
    try:
        snapshot, evidence, failed = rtdata._start_stage8_lease_capture(tmp_path, **kwargs)
        assert failed is None and snapshot["completed_code_count"] == 100
        assert gateway.waiting.wait(timeout=4)
        refs = dict(item.split("=", 1) for item in evidence)
        capture = Path(refs["stage8_rtdata_capture_path"])
        cleanup = Path(refs["stage8_rtdata_lease_cleanup_receipt_path"])
        original = capture.read_bytes()
        assert not cleanup.exists()
        assert inspect_claim(tmp_path, kwargs["trade_date"]) == "OWNER_BUSY"
        concurrent = rtdata._start_stage8_lease_capture(tmp_path, **kwargs)
        assert concurrent[2] == "HK_STAGE8_RTDATA_LEASE_OWNER_FAILED:LockAcquireTimeout"
        assert len(opened) == 1
    finally:
        gateway.release_wait.set()
    assert receipt_written.wait(timeout=4)
    assert capture.read_bytes() == original
    data = json.loads(cleanup.read_bytes())
    assert data["status"] == "VERIFIED"
    assert data["capture_sha256"] == sha256(original).hexdigest()
    claim = cleanup.parent/"claim.json"
    assert data["claim_sha256"] == sha256(claim.read_bytes()).hexdigest()
    # The terminal receipt must stay identical even if a caller attempts a new invocation.
    cleanup_sha = sha256(cleanup.read_bytes()).hexdigest()
    repeated = rtdata._start_stage8_lease_capture(tmp_path, **kwargs)
    assert repeated[2] == "HK_STAGE8_RTDATA_LEASE_ALREADY_CLAIMED"
    assert len(opened) == 1 and sha256(cleanup.read_bytes()).hexdigest() == cleanup_sha
    assert inspect_claim(tmp_path, kwargs["trade_date"]) == "CLEANUP_RECEIPT_VERIFIED"
    capture.write_bytes(b"{}")
    assert inspect_claim(tmp_path, kwargs["trade_date"]) == "PENDING_RECONCILIATION"


def test_real_sdk_does_not_replay_or_dispatch_on_replaced_transport(monkeypatch, tmp_path):
    from logging import FileHandler
    from threading import RLock

    # Futu's import creates a rotating log in the provider's directory by default.
    with monkeypatch.context() as patch:
        patch.setattr("logging.handlers.TimedRotatingFileHandler",
                      lambda *_args, **_kwargs: FileHandler(tmp_path / "sdk.log"))
        import futu
    from futu.common.constant import ContextStatus, ProtoId

    context_type = rtdata._stage8_quote_context_class(futu)
    context = object.__new__(context_type)
    context._lock = RLock()
    context._lease_transport = None
    context._transport_ready = Event()
    context._auto_reconnect = True
    context._status = ContextStatus.READY
    context._conn_id = 5
    context._opend_conn_id = 9
    context._sync_query_connect_timeout = 0
    attempted_sends = []
    context._net_mgr = SimpleNamespace(send=lambda *args: attempted_sends.append(args))
    context.close = lambda *args: None

    def reject_replay():
        pytest.fail("SDK subscription replay was invoked")

    context._sub_record = SimpleNamespace(get_sub_list=reject_replay)
    assert context.on_api_socket_reconnected() == (futu.RET_OK, "")
    assert not context._auto_reconnect
    assert context.wait_for_lease_transport(0)
    assert context.get_lease_transport() == (5, 9)
    assert context.can_send_proto(ProtoId.Qot_Sub)

    def pack_on_replaced_socket():
        # The caller passed the ownership check, then the socket changed before the SDK send.
        with context._lock:
            context._conn_id = 6
        return futu.RET_OK, "", b"unsubscribe", ProtoId.Qot_Sub, 1

    dispatch = context._get_sync_query_processor(pack_on_replaced_socket, None)
    assert dispatch()[0] == futu.RET_ERROR
    assert context.on_api_socket_reconnected() == (futu.RET_OK, "")
    assert context.get_lease_transport() is None
    assert not attempted_sends

@pytest.mark.parametrize('failure',['query','ack','slow'])
def test_faults(failure):
    g=Gateway()
    q,u,get=g.query_subscription,g.unsubscribe,g.get_rt_data
    def query(**kwargs):
        if failure=='query' and g.now>=60 and not hasattr(g,'once'):
            g.once=True
            raise TimeoutError
        return q(**kwargs)
    def unsubscribe(*args):
        v=u(*args)
        if failure=='ack' and len(g.leases)==40:
            raise TimeoutError
        return v
    def delayed(code):
        if failure=='slow':g.now+=.385
        return get(code)
    g.query_subscription=query
    g.unsubscribe=unsubscribe
    g.get_rt_data=delayed
    r=fetch(g,deadline=60)
    c=r['lease_cleanup']
    assert [len(e[2]) for e in g.events if e[0]=='unsubscribe']==[30,30,30,10]
    if failure=="slow":
        assert 0 < r["completed_code_count"] < 100 and r["missing_codes"] and not c["acquisition_complete"]
    else: assert r["completed_code_count"]==100
    if failure=='ack':
        assert c['pending_reconciliation']==list(CODES[30:60]) and c['status']=='CANNOT_CONFIRM'
    else:assert c['status']=='VERIFIED'

def test_owner_process_exit(tmp_path,monkeypatch):
    import os,sys,subprocess
    code="""from stage_center.hk_stage8 import rtdata as r
from datetime import datetime,timedelta
import os,sys
r._fetch_hk_stage8_rtdata=lambda *a,**kw:os._exit(17)
n=datetime.now(r._SHANGHAI)
r._start_stage8_lease_capture(sys.argv[1],trade_date=n.strftime('%Y%m%d'),stage_id='STAGE_1545_1555',codes=['HK.00001'],acquisition_end=n+timedelta(seconds=5))
"""
    child=subprocess.run([sys.executable,'-B','-c',os.environ['BOOT']+code,str(tmp_path)],timeout=12)
    assert child.returncode==17
    claim=next(tmp_path.rglob('claim.json'))
    raw=claim.read_bytes()
    assert inspect_claim(tmp_path, claim.parent.parent.name) == "PENDING_RECONCILIATION"
    g=Gateway(foreign=5)
    monkeypatch.setattr(rtdata,'_quota_observer',lambda:g)
    n=datetime.now(rtdata._SHANGHAI)
    result=rtdata._start_stage8_lease_capture(tmp_path,trade_date=n.strftime('%Y%m%d'),stage_id=STAGE,codes=CODES[:1],acquisition_end=n+timedelta(seconds=5))
    assert 'ALREADY_CLAIMED' in result[2]
    alert=json.loads(next(tmp_path.rglob('*.alert.json')).read_bytes())
    assert alert['remain']==95 and alert['status']=='PENDING_RECONCILIATION'
    assert raw==claim.read_bytes() and all(e[0] in ('query','close') for e in g.events)
    late=rtdata._start_stage8_lease_capture(tmp_path,trade_date=n.strftime('%Y%m%d'),stage_id=STAGE,codes=CODES[:1],acquisition_end=n-timedelta(seconds=1))
    assert 'DEADLINE' in late[2] and len(list(tmp_path.rglob('*.alert.json')))==2
    assert claim.read_bytes()==raw


@pytest.mark.parametrize("fault", ["recover", "replaced", "exhausted"])
def test_bounded_backoff(fault):
    g = Gateway()
    query, sleep = g.query_subscription, g.sleep
    delays = []
    def fail(**kwargs):
        if g.now >= 60 and len(delays) < 2:
            raise TimeoutError
        return query(**kwargs)
    def wait(t):
        sleep(t)
        if t in (.05,.1):
            delays.append(t)
            if fault == "replaced":
                g.conn += 1
            elif fault == "exhausted":
                g.now += 999
    g.query_subscription, g.sleep = fail, wait
    result = fetch(g,deadline=60)
    assert delays == ([.05,.1] if fault == "recover" else [.05])
    if fault != "recover":
        assert not [e for e in g.events if e[0]=="unsubscribe"]
        assert result["lease_cleanup"]["status"] != "VERIFIED"
    else:
        assert result["lease_cleanup"]["status"] == "VERIFIED"
