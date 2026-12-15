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
