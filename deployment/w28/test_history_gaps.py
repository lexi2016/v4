"""Synthetic unit cases + in-memory replay. Never emits a provider or launchd receipt."""
from pathlib import Path
import os,sys,json,hashlib
from types import SimpleNamespace as NS
from unittest.mock import patch
import datetime as dt

base = Path.cwd()
app = Path(os.environ["J"])
sys.path[:0] = [str(app),str(app/"upstreams")]
import infrastructure, ops
infrastructure.__path__ = [str(Path(__file__).parent),*infrastructure.__path__]
ops.__path__ = [str(base/"main/ops"),*ops.__path__]
import infrastructure.scheduling as sched
sched.__path__ = [str(base/"main/infrastructure/scheduling"),*sched.__path__]
from infrastructure import hist_gap as g
from infrastructure.scheduling import executor_registry_review as rev, executor_registry as registry
import importlib
rev = importlib.reload(rev)
assert Path(rev.__file__).is_relative_to(base)
from ops import research_a_daily_physical as ph
from ops.macos_research_panel_daily_authority import _provider_invocation
from ops.research_panel_daily_product import compute_stock
from ops.macos_research_panel_daily_receipts import validate_a_receipt
from ops.research_a_daily_physical import ready_receipts
import plistlib
job = Path(os.environ["L"])/"com.lexi.v4.scheduler.plist"
env = plistlib.loads(job.read_bytes())["EnvironmentVariables"]
os.environ.update(env)
assert ph.physical_mode()
g.OUT = base/"evidence/quarantine_events"
day = "20261218"
root = Path(env["V4_RESEARCH_PANEL_RECEIPT_ROOT"])
path = root/("a-"+day+".json")
receipt = json.loads(path.read_bytes())
sync = receipt["sync"]
raw = sync["authority"]
formula = receipt["formula"]
data = Path(env["V4_RESEARCH_PANEL_A_DATA_ROOT"])
sample = next(r for r in raw["symbol_reconciliation"] if r.get("reason_code")==g.GAP)
def reject(fun,*args):
    try:
        fun(*args)
    except (ValueError,KeyError):
        return
    raise AssertionError(fun)
for n in (0,1,2,10,11):
    rows = [dict(sample,symbol=f"{600001+i}",market=1,path=f"sh{600001+i}.day") for i in range(n)]
    obj = dict(run_id=raw["run_id"],symbol_reconciliation=rows,failures=rows)
    if n>10:
        reject(g.events,obj)
    else:
        assert len(g.events(obj))==n
    print(n,g.classify(n))
reject(g.events,dict(obj,failures=[]))
reject(g.events,dict(obj,failures=rows[:1],symbol_reconciliation=rows[:1]*2))
actual=g.panel_gate(sync,formula,day,data)
assert actual["status"]=="PASS_WITH_QUARANTINE"
blocked = {x["symbol"] for x in actual["quarantine_events"]}
assert blocked=={"688121.SH","002717.SZ"}
assert g.queue(actual)==g.queue(actual,verify=True)
reject(g.queue,dict(actual,pair_sha256="0"*64))
reject(g.panel_gate,sync,dict(formula,paired_publication={}),day,data)
reject(g.panel_gate,sync,dict(formula,selector_sha256="0"*64),day,data)
reject(g.panel_gate,sync,dict(formula,backtest_sha256="0"*64),day,data)
reject(g.events,dict(raw,symbol_reconciliation=[dict(x,quarantine=False) if x is sample else x for x in raw["symbol_reconciliation"]]))
context = NS(quarantine=json.loads(g.bound(formula["quarantine_manifest"])))
for symbol in blocked:
    try:
        compute_stock(context,symbol,evaluate=lambda **k:sys.exit("evaluation leak"))
    except ValueError as err:
        assert str(err)==g.REASON
    else:
        raise AssertionError("evaluation leak")
product = json.loads(g.bound(receipt["daily_product"]["artifact"]))
assert product["source_generation"] == actual["generation"]
assert not blocked.intersection(r["symbol"] for r in product["rows"])
print("actual daily product rows",len(product["rows"]),"blocked overlap 0, pre-evaluation veto 2/2")
assert validate_a_receipt(receipt,day,selector_pointer=env["V4_RESEARCH_PANEL_A_SELECTOR_POINTER"],
                          backtest_pointer=env["V4_RESEARCH_PANEL_A_BACKTEST_POINTER"])=="PARTIAL_WITH_ROWS"
print("review",rev.__file__,"ph",ph.__file__)
ref=rev._dated_source_receipt_ref(str(root),day,receipt)
assert ref and ref["sha256"]==hashlib.sha256(path.read_bytes()).hexdigest()
assert not rev._verified_natural_receipt(receipt,sync["natural_dispatch_context"],day,audited_status="PARTIAL_WITH_ROWS")
print("actual bytes",path.stat().st_size,"SHA",ref["sha256"],"actual natural proof absent, refusal PASS")
evidence=ph.accepted_partial_provider(sync,int(day),root)
assert evidence["quarantine_events"]==actual["quarantine_events"]
reject(ph.accepted_partial_provider,dict(sync,pending_count=1),int(day),root)
print("actual pair",actual["pair_sha256"],"accepted", sync["accepted_count"],"gaps",sorted(blocked))
# Entire simulated dispatch remains in process memory. Real owner receipts and pair stay read-only.
ctx=dict(sync["natural_dispatch_context"],run_id="e"*32,dispatcher_pid=os.getppid())
provider=_provider_invocation(raw,int(day),ctx,partial_evidence=evidence)
assert provider is not None
auth=formula["authority"]
refs=ready_receipts(env["V4_RESEARCH_PANEL_A_RETURN_ROOT"],formula["run_dir"],auth["generation_id"],
                    int(day),auth["source_sha256"],{k:receipt[k] for k in ("selector","backtest")})
proof=dict(schema="v4.qfq_natural_physical_execution.v1",status="PAIRED_OWNER_READY",already_current=False,
           target_date=day,dispatch=ctx,provider_invocation=provider,generation_id=auth["generation_id"],
           input_sha256=auth["source_sha256"],pair=formula["paired_publication"],**refs)
fixture=dict(receipt,formula=dict(formula,natural_execution=proof),history_gap_gate=actual,
             sync=dict(sync,provider_invocation=provider,natural_dispatch_context=ctx))
assert rev._verified_natural_receipt(fixture,ctx,day,audited_status="PARTIAL_WITH_ROWS")
assert not rev._verified_natural_receipt(fixture,dict(ctx,run_id="0"*32),day,audited_status="PARTIAL_WITH_ROWS")
assert not rev._verified_natural_receipt(dict(fixture,history_gap_gate={}),ctx,day,audited_status="PARTIAL_WITH_ROWS")
print("simulated producer + physical validation PASSED, rejected displaced claim and missing gate")
# Observe the exact scheduler admission branch with an in-memory child envelope.
request = NS(mode=NS(value="LIVE"),business_date=day,target_date=day,slot="1610")
envelope=dict(target_date=day,status="PARTIAL",overall_status="PARTIAL",
              lanes={"A":dict(status="PARTIAL",target_date=day,sha256=receipt["sha256"])})
runner=NS(hk_0_2_python_executable="/unused",_run=lambda *a,**kw:dict(status="SUCCEEDED",exit_code=0),
          _decoded_stdout=lambda r:dict(envelope))
def read_fixture(*args,receipt_reference,**kw):
    receipt_reference.update(ref)
    return fixture,None
def expect_window(hh,mm):
    moment=dt.datetime(2026,12,18,hh,mm,tzinfo=rev.SHANGHAI)
    with patch.object(registry,"_read_exact_dated_receipt",read_fixture), \
         patch.object(rev,"_natural_dispatch_context",return_value=(ctx,None)), \
         patch.object(rev,"_dated_source_receipt_ref",return_value=ref), \
         patch.object(registry,"shanghai_now",return_value=moment), \
         patch.object(rev.time,"time_ns",side_effect=[path.stat().st_mtime_ns-1,path.stat().st_mtime_ns+1]):
        return rev._research_panel_daily(runner,request,lane="A")
res=expect_window(16,46)
assert res["status"]=="SUCCEEDED" and res["history_gap_gate"]==actual and res["provider_invoked"] is True
try:
    expect_window(17,3)
except registry.WorkloadExecutionError:
    pass
else:
    raise AssertionError("late natural admission")
print("simulated scheduler 16:46 accepted, 17:03 denied, no live dispatch writes")

assert not g.allow_partial(dict(status="PASS",gap_count=0,quarantine_events=[]),provider)
assert not g.allow_partial(dict(actual,gap_count=0),provider)
assert not g.allow_partial(actual,dict(provider,accepted_partial={}))
assert g.allow_partial(actual,provider)
assert len(g.partition(sync)[0])==5571 and len(g.partition(sync)[1])==271
print("other partial + PASS cannot elevate, actual full partition 5571 + 271 matched")
