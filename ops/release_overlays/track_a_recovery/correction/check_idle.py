import datetime,os,re,subprocess,hashlib,json
from pathlib import Path as P
now=datetime.datetime.now().astimezone()
assert now.strftime('%Y%m%d')=='20261215' and 2<=now.hour<4
domain='gui/'+str(os.getuid())
def job(tag):
 return subprocess.check_output(['/bin/launchctl','print',domain+'/'+tag],text=True)
for tag in ('com.lexi.v4.scheduler','com.lexi.v4core.r21-plan-admitted'):
 s=job(tag);assert 'state = running' in s
 pid,=re.findall(r'(?m)^\s*pid = (\d+)$',s)
 assert int(pid)>1 and subprocess.run(['/usr/bin/pgrep','-P',pid],capture_output=True).returncode==1
 if tag=='com.lexi.v4.scheduler':assert int(pid)==json.loads(P('evidence/activation.json').read_bytes())['new']['daemon_pid']
assert 'state = not running' in job('com.lexi.stage-center.scheduler')
plan=P(os.environ['H']).parent/'logs/plan_ledger/2026-12-15/plan.json'
raw=plan.read_bytes()
events=json.loads(raw)['events']
assert len(events)==56 and all(x['pending_recovery'] is None and x['state'] in ('NOT_DUE','DEFERRED_USER','PARTIAL','SUCCEEDED','COMPLETED','READY') for x in events.values())
assert all(datetime.datetime.fromisoformat(x['spec']['scheduled_for'])>now+datetime.timedelta(minutes=10) for x in events.values() if x['state']=='NOT_DUE')
assert plan.read_bytes()==raw
assert hashlib.sha256(raw).hexdigest()=='2d1d43ba780ceb303243e37a2d202a975b01b301e117f04ef82b0c7bbdcb8665'
assert all(datetime.datetime.fromisoformat(x['spec']['claim_before'])<now for x in events.values() if x['state']=='PARTIAL')
processes=subprocess.check_output(['/bin/ps','-axo','pid=,ppid=,pgid=,command='],text=True)
for line in processes.splitlines():
 fields=line.strip().split(None,3)
 if len(fields)!=4:continue
 pid,ppid,pgid,cmd=fields
 if not re.match(r'^/[^ ]*(?:.*?/)?(?:python[.0-9]*|Python) ',cmd):continue
 assert not any(x in cmd for x in ('build_increment.py','research_panel_qfq.py','run_v4_macos_scheduler_slot','plan_dispatch.py','a_qfq_recovery.py','research_panel_daily_authority.py','spawn_main(')),pid
print(now,'idle',hashlib.sha256(raw).hexdigest())
