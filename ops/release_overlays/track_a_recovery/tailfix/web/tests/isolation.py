from pathlib import Path
import sys,os,json,copy
from types import SimpleNamespace
sys.path.insert(0,str(Path(os.environ['X'])/'r16_v4_core'))
from v4_core.read_models.natural_selection import _native_a
day='2026-12-15';stage='STAGE_1445_1500'
f=Path(os.environ['H'])/'publications'/day/'stage'/stage/'68e6a813700074ac1ea2e99564fcc63186ba870a6896259535d1fece101c16fe.json'
p=json.loads(f.read_bytes())
assert p['publication_id']==f.stem
def view(x):
 return SimpleNamespace(owned={'stage':{stage:x}},owned_stages={stage:x['payload']['markets']},source_index={'A/'+stage:dict(product_publication_id=f.stem,artifact_sha256=f.stem)})
assert _native_a(view(p),day,stage)
for keys,value in [(('execution_mode',),'RECOVERY'),(('trade_date',),'2026-12-14'),(('publication_id',),'b'*64),(('slot',),'STAGE_0925'),(('payload','shared_a_source','dispatch_sha256'),None),(('payload','markets','A','rows',0,'formal_eligible'),True),(('payload','markets','A','rows',0,'market'),'OTHER')]:
 item=copy.deepcopy(p);target=item
 for key in keys[:-1]:target=target[key]
 target[keys[-1]]=value
 assert _native_a(view(item),day,stage) is None
print('Matched exact Native A dispatch. Rejected recovery, wrong date, ID, stage, missing SHA, eligibility and market drift.')
from v4_core.api import panel_coverage as panel
from unittest.mock import patch
def fixture(path,*args,**kwargs):
 if path.name.endswith('.names.json'):
  path=Path.cwd()/'tailfix/web/private/names.json'
 return original(path,*args,**kwargs)
original=panel.read
with patch.object(panel,'read',side_effect=fixture):
 r=panel.display_roster('20261215')
 assert len(r['rows'])==len({i['symbol'] for i in r['rows']})==340
 assert sum(bool(i['name']) for i in r['rows'])==340
 assert {i['symbol']:i['name']for i in r['rows']}['920627.BJ']=='力王股份'
 assert not r['stage_selection_eligible'] and r['display_only']
 print('Verified 340 names bound to original SHA, 920627.BJ and no qualification.')
def corrupt(path,*args,**kwargs):
 if path.name=='receipt.json':raise ValueError('bad receipt')
 return original(path,*args,**kwargs)
with patch.object(panel,'read',side_effect=corrupt):
 try:panel.display_roster('20261215')
 except ValueError:pass
 else:raise AssertionError('bad receipt')
print('Invalid receipt rejected.')

from v4_core.api import cross_line_board as board
with patch.object(board,'snapshot',side_effect=AssertionError('unapproved file read')):
 assert json.loads(board.read_one('2026-12-15',board.ROOT/'TOP200_CROSS_LINE_BOARD_20261215.json').body)['reason']=='NO_APPROVED_RECEIPT'
print('Absent date approval prevents a read even with a file present.')
