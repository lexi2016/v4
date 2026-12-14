import os,sys,importlib.util,json
from pathlib import Path
from datetime import datetime,timedelta
from unittest.mock import patch
sys.path.insert(0,str(Path.cwd()))
import intake,hourly_check
cal,cfg,original=intake.runtime()
hourly_check.contract()
def load(key):
    name='v4_core.runner.'+key
    spec=importlib.util.spec_from_file_location(name,Path('native')/(key+'.py'))
    m=importlib.util.module_from_spec(spec)
    sys.modules[name]=m
    spec.loader.exec_module(m)
    return m
formal=load('formal_hourly_archive')
w=load('workflow_owner')
owner=w.WorkflowOwner(cfg)
day='2026-12-15'
cutoff=datetime.fromisoformat(day+'T01:00:00+08:00')
class SimClock(datetime):
    @classmethod
    def now(cls,tz=None): return cutoff.astimezone(tz)
active,_=w.available_adjacent_sessions(cal,day,previous=True)
print('simulation only',active,flush=True)
with patch.object(formal,'datetime',SimClock):
    values,gaps=owner._overnight_materials(active,day,cutoff)
    print('materials',len(values),'gaps',len(gaps),[s for s in gaps if 'REJECT' in s or 'UNBOUND' in s][:16])
    print('slots',sorted({v.get('handoff_slot','') for v in values}))
    assert values and all('publication_id' not in v and v['selection_eligible'] is False for v in values)
    assert len(set((v['article_id'],v['symbol']) for v in values))==len(values)
    assert all(datetime.fromisoformat(v['first_seen_at'])<=cutoff for v in values)
    for slot in ('0900','1500','1800'):
        assert any('REJECTED:2026-12-14/'+slot in g for g in gaps)
    source='2026-12-14'
    pin=formal.enabled_owner_pin(source,'2300')
    for when,late,role in [(cutoff,False,pin),(cutoff,True,'0'*64),(cutoff+timedelta(days=1),True,pin)]:
        try:formal.read_handoff(cfg.data_dir,source,'2300',role,when,overnight=late)
        except ValueError:pass
        else:raise AssertionError
    print('rejection tests passed')
import ast
tree=ast.parse(Path('native/plan_native_owner.py').read_text())
fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_read_formal_hourly_during_claim')
for arrive in (14,48,200):
    ticks=[0]
    def wait(t):ticks[0]+=t
    def fetch(*args):
        if ticks[0]<arrive:raise FileNotFoundError
        return True
    scope=dict(beijing_time=lambda x:x,sleep=wait,read_handoff=fetch,CLAIM_WINDOW=timedelta(minutes=2))
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'bounded-wait','exec'),scope)
    try:
        assert scope[fn.name](None,day,cutoff,None,cutoff,lambda:cutoff+timedelta(seconds=ticks[0]))
        assert ticks[0]==arrive
    except FileNotFoundError:assert arrive==200 and ticks[0]==55
print('14s/48s delayed delivery, timeout and bound OK')
# Inject a deeply nested JSON value into just one registered reader call.
original_read=formal.read_handoff
def corrupted(*args,**kwargs):
    if args[2]=='1000':
        deep=json.loads('['*5000+'0'+']'*5000)
        json.dumps(deep,sort_keys=True)
        # Iterative JSON codecs may accept this depth. Exercise the recursive codec failure explicitly.
        raise RecursionError('injected nested input')
    return original_read(*args,**kwargs)
with patch.object(formal,'datetime',SimClock),patch.object(formal,'read_handoff',corrupted):
    rest,issues=owner._overnight_materials(active,day,cutoff)
    assert 'OVERNIGHT_HANDOFF_REJECTED:2026-12-14/1000:RecursionError' in issues
    assert rest and len(rest)<len(values) and len({v['handoff_slot'] for v in rest})==11
    print('nested JSON rejected in 1000, other 11 preserved',len(rest))
