"""Isolated checks. Does not issue provider, dispatcher or market receipts."""
import os,sys,json,tempfile,hashlib,copy
from pathlib import Path
from unittest.mock import patch
w=Path.cwd()
j=Path(os.environ['J'])
sys.path[:0]=[str(w),str(j),str(j/'upstreams')]
import ops,infrastructure
infrastructure.__path__.insert(0,str(w/'main/infrastructure'))
ops.__path__=[str(w/'main/ops'),*ops.__path__]
from infrastructure import hist_gap as g,quarantine_policy as q,source_history as h
from ops import research_a_daily_physical as ph
from panels import env
from drain import matches
from datetime import datetime,timedelta
from hashlib import sha256
tmp=Path(tempfile.mkdtemp(dir=w/'cases'))
g.OUT=tmp/'events'
def refuse(fn,*args,code=None):
    try:fn(*args)
    except (ValueError,KeyError,TypeError,OSError) as e:
        assert not code or code in str(e),e
        return
    raise AssertionError(fn)
def pin(name,obj):
    data=obj if isinstance(obj,bytes) else h.encode(obj)
    p=tmp/name
    p.write_bytes(data)
    return dict(path=str(p),sha256=sha256(data).hexdigest())
for command in ('/bin/zsh -c echo /xxx/plan_a_workbench_export_early.py','/usr/bin/python3 -c "test -m ops.macos_research_panel_daily"','/bin/sh -c " -m ops.run_v4_macos_scheduler"'):
    assert not matches(command)
for command in ('/a b/python -IBS /a b/plan_a_workbench_export_early.py','Python -B -m ops.macos_research_panel_daily', 'python3 /a/stage7_slot_supervisor.py'):
    assert matches(command),command
print('PASS drain shell text vs real Python')
os.environ.update(env)
receipt=json.loads((Path(env["V4_RESEARCH_PANEL_RECEIPT_ROOT"])/"a-20261218.json").read_bytes())
s=receipt["sync"];f=receipt["formula"];raw=s["authority"]
refuse(g.preflight,s,code="NON_WHITELISTED")
refuse(g.panel_gate,s,f,20261218,tmp,code="NON_WHITELISTED")
assert len(json.loads((g.OUT/"20261218/input/hist_gap_dlq.json").read_bytes())["quarantine_events"])==2
good,bad=g.partition(s)
kept,diff=q.partition_candidates(good|{"002717.SZ","688121.SH"},bad)
assert set(kept)==good and diff["symbols"]==["002717.SZ","688121.SH"] and diff["reason"]=="QUARANTINED_AUTHORITY"
refuse(q.validate_pit,f,f,good,code="PIT_REQUIRED")
print("PASS 12/18 real scope",len(kept),diff,"DLQ only; no retroactive proof")
for n in [0,1,2,10,11]:assert g.classify(n)==("FAIL_CLOSED" if n>10 else "PASS_WITH_QUARANTINE" if n else "PASS")
dates=["20261223","20261222","20261221","20261218","20261217","20261216","20261215","20261214","20261211"]
cal={"year":2026,"timezone":"Asia/Shanghai","markets":{"a_share":{"holiday_periods":[]}}}
for i in range(5):
    assert q.sessions(dict(target_date=dates[i],previous_session=dates[i+1]),cal)==dates[i:i+5]
    if i<4:h.observe(tmp/'repeat',dates[4-i:9-i],[dict(symbol="000001.SZ")])
refuse(h.observe,tmp/'repeat',dates[:5],[dict(symbol="000001.SZ")],code="FAIL_SOURCE_DEGRADATION")
for i in range(3):
    item=dict(status="PASS_WITH_QUARANTINE",generation="c"*64,owner_sha256="e"*64,pair_sha256="f"*64,
              target_date=dates[2-i],quarantine_events=[dict(symbol=f"00000{i}.SZ")])
    if i<2:
        assert h.history(tmp/"hist",dates[2-i:7-i],item)==h.history(tmp/"hist",dates[2-i:7-i],item,True)
    else:refuse(h.history,tmp/"hist",dates[:5],item,code="FAIL_SOURCE_DEGRADATION")
print("PASS 5 sessions same symbol, 3 sessions market, weekend and threshold")
def fixture(reason,failure):
    r=dict(symbol="600000",market=1,path="sh600000.day",reason_code=reason,failure_type=failure,quarantine=True,target_date_ready=False)
    sync=dict(scope_eligibility=dict(unresolved_eligible=[r],unresolved_eligible_count=1,verified_obsolete=[],verified_obsolete_count=0),
              quarantine_count=1,authority={"symbol_reconciliation":[r]})
    return sync
for pair,reason in q.ALLOWED.items():
    assert q.scope_events(fixture(*pair))[0]["reason"]==reason
for pair in [(g.GAP,g.GAP),("INVALID_BAR","invalid_bar:other"),("MISSING_FACTOR",None),("SHA_DRIFT",None),("TARGET_DATE_MISSING","global")]:
    refuse(q.scope_events,fixture(*pair))
print("PASS exact whitelist and rejected aliases")
# Build signed-by-hash fixture from real row shapes, never publish it.
a=next(r for r in raw["symbol_reconciliation"] if r["symbol"]=="000001" and r["market"]==0)
b=next(r for r in raw["symbol_reconciliation"] if r.get("reason_code")=="TARGET_DATE_MISSING")
sym=b["symbol"]+"."+g.MARKETS[b["market"]]
datestr="20261221"; day=int(datestr);gen="1"*64
src=pin("official",dict(target_date=day,previous_session=20261218,calendar=pin("cal",cal)))
inp=pin("manifest",dict(target_date=day,files=[dict(relative_path="vipdoc/sz/lday/sz000001.day",path=a["path"],sha256=a["source_sha256_after"])]))
sync=dict(fixture("TARGET_DATE_MISSING","target_date_missing"),target_count=2,accepted_count=1,target_date=day,formula_input_mode="ACCEPTED_ONLY",formula_input_manifest=inp["path"])
sync["scope_eligibility"]["unresolved_eligible"]=[b]
sync["authority"]=dict(symbol_reconciliation=[a,b],target_date=datestr,official_daily_source=dict(input_ref=src,package={}))
snap=pin("factor",dict(asof_date=day,historical_PIT=True,research_factor_receipts=dict(asof_date=day,historical_PIT=True,symbols={"000001.SZ":{"valid":True}}),
                 symbols={"000001.SZ":dict(event_coverage_complete=True,events=[],accepted_evidence=["e"])}))
cov=dict(target_date=day,official_daily_input=src,official_daily_package={},raw_accepted_count=1,raw_quarantined_target_codes=[sym],factor_excluded_target_codes=[],accepted_target_codes=["000001.SZ"])
quar=pin("quarantine",dict(generation_id=gen,reasons={sym:dict(original_status=dict(b,classification="QUARANTINED"))}))
formula=dict(status="READY",asof_date=day,authority=dict(generation_id=gen,final_status="PASS_QFQ_FULL_HISTORY",source_sha256="a"*64),
             input_sha256="a"*64,generation_id=gen,market_basis={"A":dict(price_basis="QFQ_ASOF",asof_date=day)},run_dir="fixture",
             daily_symbol_coverage=cov,quarantine_manifest=quar,candidate_sha256={},pit_certified=True,factor_cache_sha256="b"*64,
             adjustment_snapshot=snap,snapshot_file_sha256=snap["sha256"],paired_publication=dict(sha256="9"*64),
             qfq_prefixes={"000001.SZ":dict(pit_certified=True,complete=True,asof="2026-12-21",generation_id=gen,prefix_sha256="8"*64)})
for role in ("selector","backtest"):
    ref=pin(role,b"V4_LOGICAL_PANEL_V1\n"+h.encode(dict(excluded_symbols=[sym])))
    formula[role]=ref["path"];formula[role+"_sha256"]=formula["candidate_sha256"][role]=ref["sha256"]
assert g.preflight(sync)
with patch.object(ph,"ready_receipts",return_value=dict(candidate_receipt=pin("owner",formula))),patch.object(ph,"pair_reference",return_value=formula["paired_publication"]):
    gate=g.panel_gate(sync,formula,day,tmp)
    assert gate["status"]=="PASS_WITH_QUARANTINE" and gate==g.panel_gate(sync,formula,day,tmp,verify=True)
    assert g.queue(gate)==g.queue(gate,verify=True)
    provider=dict(schema="v4.natural_source_provider_partial_invocation.v1",accepted_partial=dict(quarantine_events=gate["quarantine_events"]))
    assert g.allow_partial(gate,provider) and not g.allow_partial(dict(gate,status="PASS"),provider)
    for change in [dict(pit_certified=False),dict(selector_sha256="0"*64),dict(paired_publication={}),dict(factor_cache_sha256=None),dict(adjustment_snapshot={}),dict(market_basis={"A":dict(price_basis="QFQ_ASOF",asof_date=20261220)})]:
        refuse(g.panel_gate,sync,dict(formula,**change),day,tmp)
    Path(snap["path"]).write_bytes(b"{}")
    refuse(g.panel_gate,sync,formula,day,tmp,code="FACTOR_SHA")
print("PASS admitted only complete PIT QFQ, source status, pair/date/factor/SHA reject")
