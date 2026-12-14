"""Read-only regression for the actual isolated owner, never invoke the producer."""
from pathlib import Path
import os,httpx,json
base=Path(os.environ['D'])
ref=json.loads((base/'evidence/owner-real0100.json').read_bytes())
addr=os.getenv('SOCKET')
client=httpx.Client(base_url='http://127.0.0.1:18874',transport=httpx.HTTPTransport(uds=addr) if addr else None,trust_env=False,timeout=10)
def read(day,pin=None):
 query={'date':day} if day else {}
 if pin:query['publication_id']=pin
 return client.get('/api/v4/tasks/status',params=query)
def validate(q):
 data=q.raise_for_status().json()
 plan=data['native_plan']
 assert plan['status']=='PLAN_LEDGER_READ',plan['status']
 assert plan['ledger_sha256']==ref['ledger'] and plan['owner_release_sha256']==ref['owner_release']
 assert plan['execution_date']=='2026-12-15' and data['publication_id']==ref['composite']
 assert plan['recorded_attempt_count']==1 and len(plan['task_runs'])==1
 task,=plan['task_runs']
 assert task['execution_ref']==ref['tasks'][0]['execution_ref'] and task['status']=='PARTIAL'
 assert plan['recorded_attempts'][0]['execution_mode']=='NATURAL'
 assert data['scheduler_observation']['receipt_origin']=='VERIFIED_NATIVE_OWNER'
 assert data['scheduler_observation']['receipt_count']==1
 assert not any(data[k] for k in ('production_allowed','orders_sent','buy_gate_updated'))
 print('owner',plan['ledger_sha256'][:12],task['execution_ref'][:36],task['status'])
for q in [read('20261215'),read('20261215',ref['composite']),read(None)]:validate(q)
assert read('20261215','a'*64).status_code==404
assert read(None,ref['composite']).status_code==422
future=read('20261216').raise_for_status().json()
assert not future['native_plan']['ledger_sha256'] and not future['scheduler_observation']['receipt_origin']
prior=read('20261214').raise_for_status().json()
assert prior['native_plan']['execution_date']=='2026-12-14'
assert prior['native_plan']['ledger_sha256'] and prior['native_plan']['ledger_sha256']!=ref['ledger']
print('prior date isolated, future has no receipt, false pin and undated pin rejected')
