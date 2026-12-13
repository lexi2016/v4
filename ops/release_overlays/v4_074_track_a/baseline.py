from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler
import sys,json,subprocess,os,hashlib,plistlib,time
V=Path(os.environ["V"]); D=V/"candidates"; L=Path(os.environ["L"]); T=V/"state"
labels=['com.lexi.v4.scheduler','com.lexi.stage-center.scheduler','com.lexi.stage-center.a-opening-precapture','com.lexi.v4core.r21-plan-admitted','com.lexi.v4core.r21-isolated-18874']
class NoRedirect(HTTPRedirectHandler):
 def redirect_request(self,*a,**kw):raise RuntimeError('redirect')
def api(day):
 with build_opener(ProxyHandler({}),NoRedirect).open('http://127.0.0.1:18874/api/v4/preselection-pools?date='+day+'&limit=10&offset=0',timeout=4) as r: return json.load(r)
def metadata():
 status={}
 for label in labels:
  p=Path.home()/'Library/LaunchAgents'/(label+'.plist')
  assert p.resolve()==p
  pl=plistlib.loads(p.read_bytes())
  info=subprocess.check_output(['launchctl','print',f'gui/{os.getuid()}/{label}'],text=True)
  keys=['state','pid','last exit code','runs','last terminating signal']
  status[label]={'plist':hashlib.sha256(p.read_bytes()).hexdigest(),'status':[l.strip() for l in info.splitlines() if l.strip().split(' = ')[0] in keys][:6], 'argv':[Path(s).name[:80] for s in pl.get("ProgramArguments",[]) if '=' not in s][:16]}
 return status
if __name__=='__main__':
 print(json.dumps(metadata(),indent=1))
 for d in ('20261211','20261214'):
  a=api(d); print(d, {k:a.get(k) for k in ('date','trade_date','publication_id','input_fingerprint','market_totals','status','data_status','pool_count')},[g['pool_id'] for g in a['pools']][:18])
