from pathlib import Path
import sys,json,os,hashlib
assert __debug__ and sys.flags.isolated and sys.dont_write_bytecode
sys.path.insert(0,os.path.join(os.environ['C'],'source/r16_v4_core'))
from v4_core.api.plan_status import read_plan_status,read_isolated_owner_plan_source,plan_readback
from v4_core.publication_index import PublicationIndex
current=json.loads(Path(os.environ['C'],'release_manifest_live_18874.json').read_bytes())
root=Path(current['inputs']['publication_root'])
assert root==Path(os.environ['H'])
index=PublicationIndex(root,root.parent/'logs')
head=index.native.manifests.active()
day='2026-12-15'
logs,seal=read_isolated_owner_plan_source(index,day)
p=read_plan_status(logs,day,index.native,head,seal)
q=plan_readback(p)
assert q['ledger_sha256']==hashlib.sha256((logs/'plan_ledger'/day/'plan.json').read_bytes()).hexdigest()
assert q['status']=='PLAN_LEDGER_READ'
print(json.dumps(dict(history=current['inputs']['historical_replay']['mode'],owner_release=seal,composite=head.publication_id,ledger=q['ledger_sha256'],status=q['status'],attempts=q['recorded_attempt_count'],tasks=[{k:i.get(k) for k in ('task','status','result_code','reason','finished_at','execution_mode','execution_ref')} for i in q['task_runs']]),indent=2))
