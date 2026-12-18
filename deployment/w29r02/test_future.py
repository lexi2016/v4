"""Use a synthetic signal and successor in a disposable tree and the stage-only imports."""
from pathlib import Path
from unittest.mock import patch
import json,sys,os,tempfile,hashlib,copy
w=Path.cwd()
c=Path(os.environ['C'])
sys.path[:0]=[str(c),str(c/'upstreams')]
import infrastructure
if not os.environ.get('POST_INSTALL'):
    infrastructure.__path__.insert(0,str(w/'stage/infrastructure'))
from infrastructure import close_authority as a
def put(p,obj):
    p.parent.mkdir(parents=True,exist_ok=True)
    data=(json.dumps(obj,sort_keys=True)+'\n').encode()
    p.write_bytes(data)
    p.chmod(0o400)
    return dict(path=str(p),sha256=hashlib.sha256(data).hexdigest())
def deny(fn,*args):
    try:fn(*args)
    except (ValueError,KeyError,OSError):return
    raise AssertionError("did not reject")
with tempfile.TemporaryDirectory(dir=w/'cases') as tmp:
    root=Path(tmp);a.ROOT=root/'registry'
    state=root/'state';signal='20270104';target='20270105';slot='1610';run='f'*32
    pointer=state/'workspace/dataset/data_layer_interface_current/pointer.json'
    gen='1'*64;pin='2'*64;key='3'*64;pair='4'*64
    status='PASS'
    history=put(a.ROOT/'quarantine_events/source_history'/(signal+'.json'),
                dict(generation=gen,target_date=signal,source_status=status,owner_sha256=pin,pair_sha256=pair,alarm={'status':status}))
    dated=put(state/'research_panel_daily/receipts'/('a-'+signal+'.json'),{'fixture':True})
    core=put(a.ROOT/'numeric_close'/signal/(key+'.json'),
             dict(run_id=run,slot=slot,source_status=status,generation=gen,source_manifest_sha256=pin,
                  workload_claim_sha256=key,dated_source_receipt=dated))
    task=dict(numeric_close_receipt=core,workload_id='research_panel_daily_a',status='SUCCEEDED',
              provider_invoked=True,source_recomputed=True,source_status=status,dated_source_receipt=dated)
    receipt=put(state/'dispatcher/receipts/live'/signal/slot/(run+'.dispatch-receipt.json'),
                dict(mode='LIVE',business_date=signal,slot=slot,run_id=run,status='SUCCEEDED',
                     finished_at='2027-01-04T17:12:10+08:00',workload_results=[task]))
    proof=dict(source_status=status,source_history=history,generation_id=gen,owner_sha256=pin,pair_sha256=pair,
               numeric_close=core,source_receipt_sha256=dated['sha256'],dispatch_path=receipt['path'],
               dispatch_sha256=receipt['sha256'])
    path=a.ROOT/('asof_prefixes-'+target+'.json')
    ref=put(path,proof)
    deny(a.daily_enrollment,path,signal,pointer)
    put(a.ROOT/'numeric_close'/signal/(key+'.prefix.json'),dict(ref,numeric_close=core,dispatch_sha256=receipt['sha256']))
    assert a.daily_enrollment(path,signal,pointer)==(ref['sha256'],status)
    deny(a.daily_enrollment,path,signal,root/'elsewhere/pointer.json')
    path.chmod(0o600);put(path,dict(proof,modified=True))
    deny(a.daily_enrollment,path,signal,pointer)
    print('PASS next close stage-only imports, valid source chain, missing anchor, wrong root and changed contents')
