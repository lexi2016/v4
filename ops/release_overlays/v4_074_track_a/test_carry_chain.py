"""Offline call-chain fixture. No market source, clock, scheduler or publication I/O."""
import importlib.util
import os
from pathlib import Path
import sys
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import patch
sys.path.insert(0,os.environ["NAT"])
from v4_core import runner
runner.__path__.insert(0,str(Path(os.environ["NR"]).resolve()))
from v4_core.runner import stage_a_shared_handoff as shared

def load(name, path):
    spec=importlib.util.spec_from_file_location("v4_core.runner."+name, path)
    obj=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=obj
    spec.loader.exec_module(obj)
    return obj

def attempt(plan, workflow, pin, mode, markets):
    day="2026-12-14"
    at=datetime.fromisoformat(day+"T15:02:10+08:00")
    class Fake(workflow.WorkflowOwner):
        def __init__(self):
            pass
        def _source(self,*args):
            return {"markets":markets,"upstream_evidence":{}}, "f"*64
        def carry_stage7(self,*args,**kwargs):
            return self._prepare_next_stage7({"trade_date":day}, {}, at, available_at=at)
    ctx=NS(scheduled_for=at,execution_date=day,execution_mode=mode,recovery_input=None)
    host=NS(_stage7_primary_pin=lambda day:"c"*64,owner_factory=lambda config:Fake(),
            config=None,calendar=None,clock=lambda:at)
    with patch.object(shared,"owner_pin",return_value=pin), patch.object(
            plan,"_carry_stage7_from_verified_shared_store",side_effect=ValueError("FALLBACK_TRIPWIRE")) as trip:
        result=plan.NativePlanOwners.carry_stage7(host,ctx)
        assert result.status=="FAILED"
        return trip.called, result.reason

if __name__=="__main__":
    workflow=load("candidate_workflow", Path("backend/native/workflow_owner.py"))
    orig=load("original_plan", Path(os.environ["NR"])/"plan_native_owner.py")
    hk={"HK":{"status":"READY"}}
    trigger=attempt(orig,load("before_fix",Path("review/carry-pre-chain.py")),None,"NATURAL",hk)
    assert trigger[0]
    print("REPRODUCED HK_ONLY no pin would dispatch fallback, captured before I/O",trigger,flush=True)
    if sys.argv[1:]==["reproduce"]:
        sys.exit(0)
    candidate=load("candidate_plan",Path("backend/native/plan_native_owner.py"))
    for mode in ("NATURAL","RECOVERY"):
        for pin in (None,"c"*64):
            for groups in (hk,{},{"A":None}):
                hit,reason=attempt(candidate,workflow,pin,mode,groups)
                print(mode,bool(pin),list(groups),hit,reason)
                assert not hit and "D1_STAGE7_A_MARKET_MISSING" in reason
    assert hk=={"HK":{"status":"READY"}}
    from tempfile import TemporaryDirectory
    from v4_core.runner import native_d1
    import json
    with TemporaryDirectory(dir=Path("box").absolute()) as testdir:
        home=Path(testdir)
        root=home/"Library/Application Support/com.lexi.v4.local/state/workspace/v3_shared_data/.runtime/data"
        root.mkdir(parents=True)
        host=NS(config=None)
        with patch.object(Path,"home",return_value=home), patch.object(
                native_d1,"next_market_session_binding",return_value={"target_date":"2026-12-15"}), patch.object(
                candidate,"require_capture_config"), patch.dict(os.environ,{"V4_SHARED_DATA_ROOT":str(root)}):
            for mode,expected in [("wrong_root","UNBOUND"), ("missing_index","SOURCE_UNAVAILABLE"),
                    ("bad_run","IDENTITY_INVALID"),("symlink","STORE_INVALID")]:
                os.environ["V4_SHARED_DATA_ROOT"]=str(home if mode=="wrong_root" else root)
                if mode in ("bad_run","symlink"):
                    ref={"status":"READY","run_id":"../escape" if mode=="bad_run" else "good"}
                    (root/"latest.json").write_text(json.dumps({"entries":{"20261214/"+native_d1.STAGE7_ROLE:ref}}))
                if mode=="symlink":
                    (root/"runs").symlink_to(home)
                try:
                    candidate._carry_stage7_from_verified_shared_store(host,"2026-12-14","c"*64,None,
                        datetime.fromisoformat("2026-12-14T15:02:10+08:00"))
                except ValueError as e:
                    print(mode,str(e))
                    assert expected in str(e)
                else:
                    raise AssertionError(mode)
