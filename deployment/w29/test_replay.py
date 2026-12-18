"""Synthetic owner + real strict PREP and candidate reader. No live writes."""
import csv
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

base = Path.cwd()
stage = Path(os.environ["C"])
sys.path[:0] = [str(stage), str(stage/"upstreams")]
import infrastructure
infrastructure.__path__.insert(0,str(base/"stage/infrastructure"))
import infrastructure._stage_acquisition_universe_contracts_parts as cp
import infrastructure._stage_acquisition_universe_commit_parts as mp
for module in (cp,mp):
    module.__path__.insert(0,str(base/"stage/infrastructure"/module.__name__.split(".")[-1]))
import ops
ops.__path__ = [str(base/"main/ops"), str(base/"stage/ops"), str(stage/"ops")]
import ops._run_stage_center_nodes_parts as nodes
nodes.__path__.insert(0,str(base/"stage/ops/_run_stage_center_nodes_parts"))
from infrastructure import dualcore_intake as intake
from ops import dualcore_freeze as dc
import runpy
dc.SafeRoot = runpy.run_path(str(Path(os.environ["J"])/"infrastructure/owned_io.py"))["SafeRoot"]
from ops.materialize_stage_acquisition_universe import materialize_stage_acquisition_universe
from stage_center.candidate_input import read_candidate_input
from stage_center.input_contracts import REQUIRED_A_STAGE_POOL_IDS,a_pool_contract
from infrastructure.preselection_pool_store import PreselectionPoolStore

day = "20261218"
signal = "2026-12-17"
symbols = ["000678.SZ","600030.SH","920627.BJ","300079.SZ","688820.SH"]
root = base / "cases" / str(os.getpid())
root.mkdir(parents=True)
intake.SIGNED = root
def write(name,obj):
    raw = dc.wire(obj)
    path = root/name
    path.write_bytes(raw)
    return dict(path=str(path),sha256=sha256(raw).hexdigest())
gen="c"*64
quar = write("quarantine.json",dict(generation_id=gen,reasons={"000004.SZ":"SUSPENDED"}))
selector_data=b"V4_LOGICAL_PANEL_V1\n{}"
selector_sha=sha256(selector_data).hexdigest()
panel = dict(pit_certified=True,schema="a_share_qfq_panel_v1",candidate_sha256=dict(selector=selector_sha),generation_id=gen,asof_date=20261217,market_basis={"A":dict(price_basis="QFQ_ASOF",asof_date=20261217)},
    sync_status="PARTIAL",quarantine_events=[{"symbol":"000004.SZ"}],quarantine_manifest=quar,
    daily_symbol_coverage=dict(accepted_target_codes=symbols,raw_quarantined_target_codes=["000004.SZ"],
                               factor_excluded_target_codes=[]),
    qfq_prefixes={s:dict(asof=signal,complete=True,pit_certified=True,generation_id=gen,
                         prefix_sha256=sha256(s.encode()).hexdigest()) for s in symbols})
inc = dict(date=signal,market="A",source_verified=True,FIT=0,source_generation=gen,source=write("source.json",panel))
intake.REGISTRY = root/"registry"
intake.REGISTRY.mkdir()
pointer = root/"CURRENT_SELECTOR_READY_PANEL.txt"
os.environ["V4_STAGE_A_MEMBERSHIP_SELECTOR_POINTER"] = str(pointer)
pointer.write_text(str(root/"selector"))
history=root/"quarantine_events"/"source_history"
history.mkdir(parents=True)
def register(source,source_status="PASS_WITH_QUARANTINE"):
    date_file=history/"20261217.json"
    if date_file.exists():date_file.chmod(0o600)
    write(date_file,dict(target_date="20261217",source_status=source_status,owner_sha256=source["sha256"],
          pair_sha256="c"*64,generation=gen,unexplained_symbols=["000004.SZ"],alarm=dict(status=source_status)))
    date_file.chmod(0o400)
    write(pointer.with_suffix(".json"),dict(schema_version="review_core.selector_pointer.v1",
        producer="ops.research_panel_qfq.publish_pair",source_date="20261217",temporal_cutoff_safe=True,
        source_manifest_path=source["path"],source_manifest_sha256=source["sha256"],
        selector_path=str(root/"selector"),selector_sha256=selector_sha,generation_id=gen))
    (intake.REGISTRY/(source["sha256"]+".json")).write_bytes(Path(source["path"]).read_bytes())
try:
    intake.authority(dc.wire(inc),signal,symbols)
except (KeyError, ValueError):pass
else:raise AssertionError("unregistered certification")
register(inc["source"])
for replaced in [False,True]:
    if replaced:
        (root/"selector").write_bytes(selector_data+b" ")
    try:
        intake.authority(dc.wire(inc),signal,symbols)
    except ValueError as e:
        assert str(e) in {"UNSAFE_OR_MISSING","DIGEST_MISMATCH"}
    else:raise AssertionError("missing or replaced selector accepted")
(root/"selector").write_bytes(selector_data)
print("PASS no registry, absent selector, substituted selector denied")
ref = write("increment.json",inc)
last = dict(date=signal,files=dict(receipt=ref))
write(signal+".json",last)
names = root/"names.csv"
names.write_text("ts_code,name\n"+"".join(s+",test\n" for s in symbols))
engine = root/"fixture.py"
engine.write_text("from pathlib import Path\nimport sys\n(Path(sys.argv[-1])/'b1_60_scores.csv').write_text("+repr(
    "ts_code,signal_date,edge20_pass,final_score\n"+"".join(f"{s},{signal},True,1\n" for s in symbols))+")")
engine.write_text(engine.read_text()+"\n(Path(sys.argv[-1])/'runtime_inputs.json').write_text('{}')\n")
regime=sys.argv[1] if len(sys.argv)>1 else "R2"
if regime=="R1":
    engine.write_text(engine.read_text()+"\n(Path(sys.argv[-1])/'old28_r1_scores.csv').write_text("+repr(
        "ts_code,trade_date,stock_guard_pass,raw_score,market_regime\n"+"".join(
            f"{s},{signal},True,1,R1\n" for s in symbols))+")")
info = dict(status="BOUND",signal_date=signal,regime=regime,bound=dict(increments=[last],signal_date=signal),
            names=names,engine=str(engine),increment=dc.wire(inc))
def issue(minute,source):
    with patch.object(dc,"now",return_value=datetime(2026,12,18,8,minute,tzinfo=dc.ZONE)), \
         patch.object(dc,"inputs",return_value=source),patch.object(dc,"_display",return_value={"status":"NOT_RUN"}):
        return dc.issue(root,day)
missing = dict(status="UPSTREAM_POOL_MISSING",signal_date=signal)
for m in (1,2):
    assert issue(m,missing)["status"]=="MISSING"
    assert not (root/"dualcore_freeze"/day/"claim.json").exists()
for fault in ["missing_flag","other_symbols","incomplete"]:
    invalid=json.loads(json.dumps(panel))
    if fault=="missing_flag":del invalid["pit_certified"]
    if fault=="other_symbols":
        invalid["qfq_prefixes"]["000003.SZ"]=invalid["qfq_prefixes"].pop(symbols[0])
    if fault=="incomplete":invalid["qfq_prefixes"][symbols[1]]["complete"]=False
    ref_bad=write(fault+".json",invalid)
    register(ref_bad)
    bad_info=dict(info,increment=dc.wire(dict(inc,source=ref_bad)))
    assert issue(3,bad_info)["status"]=="MISSING"
    assert not (root/"dualcore_freeze"/day/"claim.json").exists()
register(inc["source"])
print("PASS missing top PIT, wrong five, incomplete prefix all no claim")
for status in [None,"UNKNOWN","PASS","FAIL_SOURCE_DEGRADATION"]:
    register(inc["source"],status)
    try:intake.authority(dc.wire(inc),signal,symbols)
    except ValueError as exc:assert "SOURCE_STATUS_UNBOUND" in str(exc)
    else:raise AssertionError("unknown or downgraded status")
register(inc["source"])
pool = REQUIRED_A_STAGE_POOL_IDS[0]
status,producer,role = a_pool_contract(pool)
PreselectionPoolStore(root).materialize(dict(schema_version="v3_5.preselection_pool.v1",trade_date=day,
    pool_id=pool,display_name=pool,market="A",status=status,producer_id=producer,source_role=role,
    source_path="fixture/input.json",source_sha256="a"*64,
    rows=[dict(pool_id=pool,symbol=x,market="A") for x in ["A.000001","A.000004"]],cannot_confirm=[],production_allowed=False,
    buy_gate_updated=False,orders_sent=False))
out = issue(5,info)
if regime=="R1":
    assert out["status"]=="FROZEN",out
else:
    assert out["status"]=="PARTIAL" and out["legs"]["OLD28_R1"]=="BLOCKED_NON_R1",out
assert issue(6,info)["status"]=="ALREADY_CLAIMED"
leg = intake.frozen(root,day)
assert out["source_status"]=="PASS_WITH_QUARANTINE"
assert all(item["source_status"]==out["source_status"] for item in leg.values())
print("PASS exact source status across owner, leg receipt, index, stage",out["source_status"])
assert set(leg)==({"B1-60","OLD28_R1"} if regime=="R1" else {"B1-60"})
result = materialize_stage_acquisition_universe(root,day,release_id="isolated")
actual = read_candidate_input(root,day)
assert set(actual.codes)=={"A.000001",*["A."+s[:6] for s in symbols]},actual.codes
assert "A.920627" in actual.codes
print("MISSING x2 -> B1-60 5/5 incl BJ; real strict reader",actual.codes,regime,out["status"])
for fault in ("quarantined","prefix"):
    bad = json.loads(json.dumps(panel))
    if fault=="quarantined":
        bad["quarantine_events"].append(dict(symbol=symbols[0]))
    else:
        bad["qfq_prefixes"][symbols[0]]["complete"]=False
    try:
        source=write(fault+".json",bad)
        register(source)
        intake.authority(dc.wire(dict(inc,source=source)),signal,symbols)
    except ValueError as e:
        assert str(e) in {"PIT_QFQ_PREFIX_UNPROVEN","CANDIDATE_QUARANTINED"}
    else:
        raise AssertionError(fault)
register(inc["source"])
(root/"preselection_pools"/day/"B1-60.csv").write_text("ts_code\n")
from ops.materialize_stage_acquisition_universe import build_artifact
bad = build_artifact(root,day)
assert bad["codes"]==["A.000001"] and any("DUALCORE_REJECTED" in s for s in bad["policy_notes"])
print("PASS tamper isolation, quarantine, incomplete prefix")
