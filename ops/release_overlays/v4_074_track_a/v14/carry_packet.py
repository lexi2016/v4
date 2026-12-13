"""Offline fixture for Native Stage7 admission via the real Stage packet builder and reader.
No producer, live mailbox, service or publication is invoked. All example packet bytes remain private.
"""
from project import *
from datetime import datetime
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
from unittest.mock import patch
from test_carry_chain import load, shared
wf=load("v14_carrier",RUN/"backend/native/workflow_owner.py")
fixture="2099-01-07"
compact=fixture.replace("-","")
stage="STAGE_1445_1500"
point=lambda t:datetime.fromisoformat(fixture+"T"+t+"+08:00")
safety=dict(shared.SAFE,RESEARCH_ONLY=True)
stamp=lambda t:point(t).isoformat()
def canonical(x):return (json.dumps(x,sort_keys=True,ensure_ascii=False,allow_nan=False)+"\n").encode()
owner=digest((FOLDER/"19").read_bytes())
scope=json.loads((FOLDER/"30").read_bytes())["roles"][OWNER]["binding"]
reg={k:v for k,v in scope["stage_a_handoff"].items() if k!="module_sha256"}
reg.update(current_owner_effective_at=jobs[3]["V4_NATIVE_HANDOFF_ROLES_EFFECTIVE_AT"],current_owner_manifest_sha256=owner,
           historical_handoff_sha256=scope["historical_handoffs"]["stage"])
assert digest(Path(shared.__file__).read_bytes())==scope["stage_a_handoff"]["module_sha256"]
def packet():
    content=("code,trade_date,temporal_cutoff_safe,window_start,window_end,update_time,bar_count,last_price,open_price,high_price,low_price,volume\n"
             f"SH.600000,{compact},True,{stamp('14:46')},{stamp('15:00')},{stamp('15:00')},15,2,1,3,1,500\n").encode()
    wake=dict(phase='SCHEDULER_WAKE',trade_date=compact,evaluated_at_is_synthetic=False,wall_time_utc=stamp("15:00:00"))
    available=dict(phase='RAW_PUBLISH_COMPLETED',market='A_SHARE',wall_time_utc=stamp('15:00:30'))
    dispatch=dict(**safety,trade_date=compact,stage_id=stage,runner="stage_center",schema_version="stage_center.runner.receipt.v1",
                  dispatch_mode="NATURAL",recorded_at=stamp("15:00:45"),write_performed=True,bundle_id="offline-unit",
                  end_to_end_deadline=dict(deadline_met=True,natural_verified=True,final_receipt=dict(receipt_durable=True),events=[wake,available]))
    raw=dict(**safety,trade_date=compact,stage_id=stage,market="A_SHARE",run_id="offline-raw",role="A_SHARE_1MIN_STAGE_1445_1500",
             owner="stage_center",source_id="pytdx_hq",status="READY",requested_rows=1,row_count=1,cutoff_at="15:00:00",
             temporal_cutoff_safe=True,artifact_sha256=digest(content),manifest_sha256="e"*64)
    bundle=dict(**safety,owner="stage_center",trade_date=compact,stage_id=stage,bundle_id="offline-unit",
                markets={"A_SHARE":dict(artifact_sha256=raw["artifact_sha256"],run_id=raw["run_id"],manifest_sha256="e"*64,receipt_sha256=sha(raw))})
    with patch.dict(os.environ,{"V4_R21_STAGE_A_SCOPE":""}):
        x=shared.build_stage_packet(dispatch,raw,sha(dispatch),sha(raw),content,bundle,sha(bundle),
                                    day=fixture,stage=stage,owner_manifest_sha=owner,now=point("15:01:00"))
    x["handoff_payload_sha256"]=digest(canonical(x))
    return x

def run(root):
    pin=shared.owner_pin(fixture,stage)
    assert pin==owner
    item=packet()
    sourcefile=root/shared.relative_path(fixture,stage)
    sourcefile.parent.mkdir(parents=True)
    raw=canonical(item)
    sourcefile.write_bytes(raw)
    seen=point("15:01:30")
    group,proof=shared.stage_group_for_d1(shared.read_packet(root,fixture,stage),day=fixture,stage=stage,
           owner_manifest_sha=pin,now=seen,d1={"600000.SH":{"name":"fixture","pool_score":1,"pool_rank":1}})
    assert group["status"]=="READY"
    claim=dict(status="READY",**proof)
    src=dict(markets={"A":group,"HK":{"status":"CANNOT_CONFIRM"}},capture_mode=wf.REAL_CAPTURE,observed_at=seen.isoformat(),
            upstream_evidence={"shared_stage_a":claim,"market_counts":{"A":{"eligible_d1_rows":1,"same_window_verified":1}}})
    rec=dict(trade_date=fixture,observed_at=seen.isoformat(),payload={"shared_a_source":claim},execution_mode="NATURAL",input_sha256=sha(src))
    faults={"positive":None,"absent":"A_MARKET_MISSING","drift":"HANDOFF_SHA_MISMATCH","count":"COVERAGE_UNVERIFIED",
            "late":"CARRY_WINDOW_CLOSED","foreign_pin":"SCOPE_INVALID","recovery":"ORIGINAL_PROOF_UNBOUND","row":"ORIGINAL_PROOF_UNBOUND"}
    for case,want in faults.items():
        data=copy.deepcopy(src)
        record=copy.deepcopy(rec)
        at=point("15:02:05")
        if case=="absent":del data["markets"]["A"]
        if case=="count":data["upstream_evidence"]["market_counts"]["A"]["same_window_verified"]=True
        if case=="row":data["markets"]["A"]["candidate_rows"][0]["volume"]=123
        if case=="recovery":record["execution_mode"]="RECOVERY"
        if case=="late":at=point("15:05:00")
        if case=="drift":sourcefile.write_bytes(raw.replace(b"offline-raw",b"offline-bad"))
        else:sourcefile.write_bytes(raw)
        setting=reg if case!="foreign_pin" else {**reg,"current_owner_manifest_sha256":"0"*64}
        record["input_sha256"]=sha(data)
        obj=NS(config=NS(data_dir=root))
        with patch.dict(os.environ,{"V4_R21_STAGE_A_SCOPE":json.dumps(setting)}):
            try:out,h,pr=wf.WorkflowOwner._registered_stage7_a_input(obj,record,data,sha(data),at)
            except ValueError as e:
                assert want and want in str(e),(case,str(e))
                print(case,str(e))
            else:
                assert not want and pr==proof and out["markets"]["HK"]==src["markets"]["HK"]
                assert out["markets"]["A"]["candidate_rows"][0]["raw_artifact_sha256"]==proof["raw_artifact_sha256"]
                print("OFFLINE ONLY",case,"BOUND",h)
with TemporaryDirectory(dir=HERE/"box") as box,patch.dict(os.environ,{"V4_R21_STAGE_A_SCOPE":json.dumps(reg)}):
    run(Path(box))
print("8/8, real packet reader, offline data only, publications=0")
