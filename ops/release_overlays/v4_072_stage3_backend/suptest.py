import contextlib,sys,io,json,os
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime
from unittest.mock import patch, MagicMock
import importlib
sys.path[:0]=[str(Path("backend/supervisor").resolve()),os.environ['ST']]
import stage7_slot_supervisor as sv
import stage_center.hk_stage8 as hk
hk.__path__.insert(0,str(Path('backend/stage/stage_center/hk_stage8').resolve()))
importlib.reload(hk.rtdata)
from stage_center.hk_stage8 import watchdog
assert all('/backend/' in m.__file__ for m in (sv,watchdog,hk.rtdata))
root=Path('box/supervisor_cases').resolve()
env=dict(V4_APP_ROOT=os.environ['ST'],V4_RELEASE_MANIFEST_SHA256='1'*64)
start=datetime(2026,12,14,15,55,tzinfo=sv.ZONE)
for i,(owner,status,want) in enumerate([(0,'CLEANUP_RECEIPT_VERIFIED',0),(0,'OWNER_BUSY',2),(0,'PENDING_RECONCILIATION',2),(5,'CLEANUP_RECEIPT_VERIFIED',5),(-9,'CLEANUP_RECEIPT_VERIFIED',137),(0,'PENDING_RECONCILIATION',2)]):
    r=root/str(i)/'receipts'
    r.mkdir(parents=True,exist_ok=True)
    err=io.StringIO()
    proc=MagicMock()
    proc.__enter__.return_value=proc
    proc.wait.side_effect=[sv.subprocess.TimeoutExpired('fixture',1),owner] if i==5 else [owner]
    with patch.object(sv.subprocess,'Popen',return_value=proc) as run, patch.object(watchdog,'inspect_claim',return_value=status) as inspect, contextlib.redirect_stderr(err):
        result=sv.stage8_after_owner(['fixture'],env,r,start)
        assert result==want and run.call_count==1
        assert inspect.call_count==(2 if i==5 else 1)
        inspect.assert_called_with(r.parent/'raw','20261214')
        proc.kill.assert_not_called()
        proc.terminate.assert_not_called()
    reports=list(map(json.loads,err.getvalue().splitlines()))
    if i==5:
        assert len(reports)==2 and reports[0]['status']=='OWNER_RUNNING_AT_CUTOFF' and reports[0]['owner_exit'] is None
    report=reports[-1]
    raw=Path(report['path']).read_bytes()
    assert sv.sha256(raw).hexdigest()==report['sha256']
    row=json.loads(raw)
    assert row['status']==status and row['owner_exit']==owner and row['trade_date']=='20261214' and row['stage_id']=='STAGE_1545_1555'
    assert row['stage_release_manifest_sha256']=='1'*64
    print(i,owner,status,result)
