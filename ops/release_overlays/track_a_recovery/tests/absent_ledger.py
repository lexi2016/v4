import os,httpx
assert os.environ['SOCKET']=='service.sock'
with httpx.Client(transport=httpx.HTTPTransport(uds='service.sock'),trust_env=False) as c:
 r=c.get('http://127.0.0.1:18874/api/v4/tasks/status?date=20261215').raise_for_status().json()
 p=r['native_plan']
 assert p['status']=='CANNOT_CONFIRM' and p['ledger_sha256'] is None and not p['task_runs']
 assert r['scheduler_observation']['receipt_origin'] is None
 print('owner ledger denied, CANNOT_CONFIRM without origin, no private evidence substituted')
