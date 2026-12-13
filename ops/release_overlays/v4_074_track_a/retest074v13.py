from deploy import *
from baseline import api,NoRedirect
from urllib.request import build_opener,ProxyHandler
import ctypes, statistics, hashlib
if not __debug__:raise RuntimeError('checks required')
v=E/'v13'; out=v/'evidence'
pid=(E/'evidence/new.pid').read_text().strip()
assert pid=='92034' and digest(v/'managed2.cjs')==json.loads((P/'review-set2.json').read_bytes())['managed2.cjs']
clock=lambda:datetime.datetime.now().astimezone().isoformat()
begin=clock()
def snapshot():
 assert run('lsof','-nP','-a','-iTCP:18874','-sTCP:LISTEN','-t')==pid
 assert 'pid = '+pid in run('launchctl','print',target)
 assert subprocess.run(['pgrep','-P',pid],capture_output=True).returncode==1
 assert git('rev-parse','HEAD')==commit
 assert all(digest(Path(r['dst']))==r['after'] for r in rows)
 assert re.search(r'"LastExitStatus"\s*=\s*0;',run('launchctl','list',label))
 with build_opener(ProxyHandler({}),NoRedirect).open('http://127.0.0.1:18874/api/v4/runtime/history-status',timeout=5) as response:
  st=json.load(response)
 assert st['pid']==int(pid) and st['protected_open_denials']==0
 return dict(pid=int(pid),at=clock(),peak=st['rss_peak_bytes']/1048576,worker_count=1,last_exit=0,protected_open_denials=0,head=commit)
def sample():
 return int(run('ps','-p',pid,'-o','rss='))/1024
fn=ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
fn.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
fn.restype=ctypes.c_int
checks={}
for name,x in [('v35',Path.home()/'Library/Application Support/com.lexi.v35.local'),('oldweb',Path.home()/'Desktop/学习/v4_app')]:
 for op in ('file-read-data','file-read-metadata','file-write-data'):
  checks[name+'_'+op]=fn(int(pid),op.encode(),1,ctypes.c_char_p(os.fsencode(x/'denied-sentinel')))
assert set(checks.values())=={1}
for k,x in [('materialized_input',folder/'B1-60.csv'),('manifest',manifest),('temporary_capability_only',E/'evidence/anchors.json')]:
 checks[k]=fn(int(pid),b'file-read-data',1,ctypes.c_char_p(os.fsencode(x)))
assert checks['materialized_input']==checks['manifest']==0
with open(out/'webkit.log','x') as log:
 pre=snapshot()
 start=time.monotonic()
 proc=subprocess.Popen(['node',v/'managed2.cjs'],stdout=log,stderr=subprocess.STDOUT)
 measurements=[]
 while proc.poll() is None:
  measurements.append(sample())
  if time.monotonic()-start>70:
   proc.terminate();proc.wait(timeout=15);raise TimeoutError
  time.sleep(.08)
 assert proc.returncode==0
after=snapshot()
rest=[]
for i in range(40):
 time.sleep(.1);rest.append(sample())
end=snapshot()
a=api('20261214')
g={r['pool_id']:r for r in a['pools']}
assert a['market_totals']=={'A':5,'HK':0} and len(a['a_all_pool_rows'])==5
assert g['OLD28_R1']['status']=='BLOCKED_NON_R1' and g['OLD28_R1']['rows']==[]
assert g['B1-60']['pool_size']==5
assert all(g[n]['source_binding']['pit_certified'] is False and g[n]['source_binding']['natural_slot'] is False for n in ('B1-60','OLD28_R1'))
assert len(set(r['symbol'] for r in a['a_all_pool_rows']))==5
assert all(not r['stage_selection_eligible'] for r in a['a_all_pool_rows'])
log=(out/'webkit.log').read_text()
assert '{"errors":[]}' in log and log.count('PASS ')==7
assert len(measurements)>5 and max(rest[-20:])<=220 and max(measurements+rest+[pre['peak'],after['peak'],end['peak']])<=250
shot={n:digest(out/'ui'/('live-'+n+'.png')) for n in ['B1','OLD28','union']}
assert all(shot.values())
print(json.dumps(dict(pre=pre,immediate=after,settled=end,console=0,page_error=0,sha256=shot,peak_sample=max(measurements),steady=max(rest[-20:]),during_capture=measurements,settle=rest,policy_checks=checks,groups={'B1-60':5,'OLD28_R1':'BLOCKED_NON_R1 (0)'},union=5,pit_certified=False,natural_slot=False,observed_only=True),indent=2))
