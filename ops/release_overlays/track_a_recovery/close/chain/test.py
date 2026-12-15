"""Offline A receipt compatibility test. No files are created, no job is run."""
import os, ast, json, hashlib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from hashlib import sha256
root = Path('close/stage')
def load_selected(path, names):
    source = path.read_bytes()
    print(path.name,hashlib.sha256(source).hexdigest())
    nodes = [n for n in ast.parse(source).body if
        getattr(n,'name',None) in names or isinstance(n,ast.Assign) and
        any(getattr(t,'id',None) in names for t in n.targets)]
    exec(compile(ast.Module(nodes,type_ignores=[]),str(path),'exec'),globals())
    assert all(n in globals() for n in names)
load_selected(Path(os.environ['M'])/'contracts/runtime_tasks.py',{'A_DAILY_PANEL_SLOTS'})
load_selected(Path(os.environ['A'])/'contracts/workflows.py',{'ZONE','SAFE','safe_record','aware_timestamp'})
load_selected(root/'a_workbench_original_owner.py',{'OwnerPending','OWNER_SLOTS','_require','owner_window','_completion'})
class MemoryReceipt:
    def __init__(self,slot):self.slot=slot
    def __truediv__(self,slot):
        item=MemoryReceipt(slot)
        item.present=self.slot==slot
        return item
    def glob(self,glob):return [self] if self.present else []
def _raw(item,root):
    r=dict(workload_id='research_panel_daily_a',status='SUCCEEDED',daily_derivatives={'top200':dict(status='REUSED')},
           formula_groups=dict(status='COMMITTED'),perfect_pattern=dict(status='PUBLISHED'),**SAFE)
    return json.dumps(dict(mode='LIVE',target_date='20261215',slot=item.slot,
           finished_at='2026-12-15T'+item.slot[:2]+':'+item.slot[2:]+':02+08:00',workload_results=[r],**SAFE)).encode()
now=datetime.fromisoformat('2026-12-15T17:00:00+08:00')
gaps=[]
for slot in A_DAILY_PANEL_SLOTS:
    try:
        assert _completion(MemoryReceipt(slot),'20261215',now)[2]['slot']==slot
        print('SIMULATION',slot,'matched')
    except OwnerPending:
        gaps.append(slot)
        print('SIMULATION',slot,'A_WORKBENCH_OWNER_COMPLETION_NOT_READY')
print('exporter',OWNER_SLOTS,'main',A_DAILY_PANEL_SLOTS,'mismatch',gaps)
assert not gaps and tuple(A_DAILY_PANEL_SLOTS)==OWNER_SLOTS
fn=next(n for n in ast.parse(Path('close/chain/stage/native_capture.py').read_bytes()).body if getattr(n,'name','')=='submit_a_workbench_completion')
assert any(isinstance(n,ast.Set) and all(isinstance(v,ast.Constant) for v in n.elts) and ast.literal_eval(n)==set(OWNER_SLOTS) for n in ast.walk(fn))
for slot,time in [('1620','17:00:00'),('1630','16:30:01'),('1630','18:30:00')]:
 try:_completion(MemoryReceipt(slot),'20261215',datetime.fromisoformat('2026-12-15T'+time+'+08:00'))
 except OwnerPending:pass
 else:raise AssertionError('unsafe receipt')
print('PASS submitter slots and time negatives')
