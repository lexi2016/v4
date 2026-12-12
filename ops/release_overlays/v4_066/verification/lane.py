import json,sys,os
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
import ops
ops.__path__=[str(Path(os.environ["O"])/"main_source/ops"),*ops.__path__]
from ops import run_v4_macos_scheduler as s,dualcore_freeze as d
from infrastructure.scheduling.execution_ledger import ExecutionLedger
root=Path.cwd()
ledger=root/'ledger'
owner=ExecutionLedger(ledger)
fd=owner.try_acquire_scheduler_lane('DEFAULT')
os.environ.update(V4_SCHEDULER_LANE_FD=str(fd),V4_SCHEDULER_LANE_NAME='DEFAULT',V4_SCHEDULER_RESOLVED_DATE='20261214',V4_SCHEDULER_RESOLVED_SLOT='0800')
instant=datetime(2026,12,14,8,0,5,tzinfo=d.ZONE)
old=ExecutionLedger.validate_scheduler_lane
def validate(self,day,slot):
    return old(self,day,slot,now=instant)
s.run_scheduled_slot=lambda **kw:dict(status="NO_DUE_WORKLOADS")
s._emit=lambda result:print(json.dumps(result))
d.now=lambda:instant
args=['--slot','0800','--date','20261214','--data-root',str(root),'--ledger-root',str(ledger)]
with patch.object(ExecutionLedger,'validate_scheduler_lane',validate):
    assert s.main(args+['--dry-run'])==0 and not (root/'dualcore_freeze').exists()
    assert s.main(args)==0
    assert json.loads((root/'dualcore_freeze/20261214/missing.json').read_bytes())['status']=='UPSTREAM_POOL_MISSING'
    assert s.main(args)==0
    assert not (root/'preselection_pools').exists()
os.close(fd)
