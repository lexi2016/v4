"""Read the exact raw HTTP capture through the A preselection handler. No production writes."""
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
import os,json,sys,tempfile,copy
w=Path.cwd();j=Path(os.environ["J"])
sys.path[:0]=[str(j),str(j/'upstreams'),str(j/'components/hk_rollup_shared')]
import infrastructure.scheduling as sched,shared_data
if not os.environ.get("POST_INSTALL"):
    sched.__path__.insert(0,str(w/'main/infrastructure/scheduling'))
    shared_data.__path__.insert(0,str(w/'main/components/hk_rollup_shared/shared_data'))
from infrastructure.scheduling import executor_registry_preselection as ex
from shared_data import public_fupan as pf
import importlib
if not os.environ.get("POST_INSTALL"):
    if not Path(ex.__file__).is_relative_to(w/"main"):importlib.reload(ex)
    if not Path(pf.__file__).is_relative_to(w/"main"):importlib.reload(pf)
    assert all(Path(m.__file__).is_relative_to(w/"main") for m in (ex,pf))
from ops import materialize_d1_review_lanes as lanes
folder=w/'evidence/public-final-202715'
result=json.loads((folder/'capture.json').read_bytes())
r=result['receipt']
target=SimpleNamespace(business_date="20261218",target_date="20261221")
def simulate(public):
    def run(name,*args,**kwargs):
        if name=='scripts.capture_public_fupan':return dict(status='SUCCEEDED',_authoritative_payload=public)
        return dict(status='SUCCEEDED',exit_code=0)
    with tempfile.TemporaryDirectory(dir=w/'cases') as tmp:
        root=Path(tmp)
        handler=SimpleNamespace(_run=run,stage_selection_root=None,data_root=root,
                _verified_formal_pool_reuse=lambda _:None,shared_data_root=folder,hk_universe_root=root,
                repo_root=j,shared_package_root=j/'components/hk_rollup_shared',preselection_input_root=root,
                selector_data_root=root,shared_futu_python_executable=None,hk_0_2_python_executable=None,
                hk_0_2_tdx_root=None)
        with patch.object(ex,"_verified_formal_pool_reuse",return_value={"hk":True}),patch.object(
             ex,"resolve_selector_panel",return_value=root/'panel'):
            return ex._preselection_pools(handler,target)
def verify():
    accepted=simulate(r)
    assert accepted['a_selector_status']=='READY' and accepted["public_sentiment"]["data_status"]=="CANNOT_CONFIRM"
    assert accepted["public_sentiment"]["reason"]=="SOURCE_403" and len(accepted["public_core_http_status"])==6
    corrupt=copy.deepcopy(r);corrupt["files"]["amount.json"]["sha256"]="f"*64
    assert simulate(corrupt)['a_selector_status']=='CANNOT_CONFIRM'
    print("PASS A selector READY, sentiment OPTIONAL_DEGRADED/SOURCE_403, changed digest CANNOT_CONFIRM; peer workloads simulated")
if os.environ.get("POST_INSTALL"):
    verify()
else:
    with patch.object(lanes,"_load_shared_reader",return_value=pf.read_public_fupan):verify()
