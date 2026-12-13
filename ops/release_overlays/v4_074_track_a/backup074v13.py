from inventory import *
from deploy import plan,rows,commit,bk,digest,job
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
import stat
if not __debug__:raise RuntimeError('checks')
now=datetime.now(ZoneInfo("Asia/Shanghai"))
assert now.strftime('%Y%m%d%H%M')<'202612140730'
e=Path.cwd()/'v13';out=e/'private';md=metadata()
def emit(p,d):
 with p.open('x') as f:
  print(json.dumps(d,indent=2,ensure_ascii=False),file=f);f.flush();os.fsync(f.fileno())
assert digest(plan)=='495849de33915305c66ceffd4110b0ee8386dc80ee3584b20846b433a6ad8873'
webpaths=set()
web=[]
for i,r in enumerate(rows):
 p=Path(r['dst'])
 assert digest(p)==r['after'] and digest(bk/str(i))==r['before']
 webpaths.add(p)
 web.append(dict(id=i,target=str(p),backup=str(bk/str(i)) if r['before'] else None,old=r['before'],live=r['after'],mode=r['mode']))
assert len(web)==16 and job in webpaths
roots={'main':Path(os.environ['M']),'native':Path(os.environ['NR']).resolve(),'stage':Path(os.environ['ST']),'precapture':Path(os.environ['AP']),'supervisor':Path(pl[1]['ProgramArguments'][2]).parent}
sources={}
def bind(k,p):
 assert p not in webpaths and '..' not in p.parts and p.resolve()==p
 assert p.is_relative_to(V/'candidates') or p==V/'config/v4_060_w13_r04_deployment_roles.json' or p in [Path(os.environ['LA'])/(a+'.plist') for a in labels[:4]]
 sources.setdefault(p,k)
for f in sorted(Path('backend').rglob('*.py')):
 rel=f.relative_to('backend')
 bind(str(rel),roots[rel.parts[0]]/Path(*rel.parts[1:]))
for i,n in enumerate(['main','stage','precapture','native']):
 p=Path(os.environ['LA'])/(labels[i]+'.plist')
 assert digest(p)==md[labels[i]]['plist']==json.loads(Path('evidence/ledger-preflight.json').read_bytes())['plist'][i]
 bind(n+'/job',p)
 if i<3:
  bind(n+'/startup',Path(jobs[i]['V4_RELEASE_MANIFEST_PATH']))
  bind(n+'/app-manifest',roots[n]/'release-manifest.json')
  bind(n+'/entry',Path(pl[i]['ProgramArguments'][1 if i==0 else 2]))
 if i in (1,2):bind(n+'/embedded',roots[n]/'stage_center_tick_config.json')
bind('native/owner-entry',Path(pl[3]['ProgramArguments'][2]))
bind('native/addon-manifest',Path(os.environ['N']).parent/'addon_manifest.json')
bind('backend/paired-roles',V/'config/v4_060_w13_r04_deployment_roles.json')
assert len(sources)<45 and sum(p.stat().st_size for p in sources if p.exists())<16*1024**2
backend=[]
for i,(p,n) in enumerate(sources.items()):
 h=digest(p);backup=out/'backend'/str(i)
 if h:
  with backup.open('xb') as f:
   f.write(p.read_bytes());f.flush();os.fchmod(f.fileno(),0o400);os.fsync(f.fileno())
  assert digest(backup)==h==digest(p)
 else:assert n.endswith('.py')
 backend.append(dict(id=i,role=n,target=str(p),backup=str(backup) if h else None,old=h,
                     mode=stat.S_IMODE(p.stat().st_mode) if h else None))
def plan_for(role,labels1,entries,phase):
 d=dict(scope=role,labels=labels1,phase=phase,at=now.isoformat(),rows=entries,
        reverse=[r['id'] for r in reversed(entries)],guard='Require independent PASS on exact forward scope. Compare authorized current and saved bytes. Stop on drift. No cross-group labels. No reload at or after 07:30.')
 if role=='web':
  d.update(prior_plan_sha=digest(plan),rehearsal='0..16 x2 + first failed attempt reverted writes 11..15',before_reverse='If v1.3 intake exists, first withdraw only matching new receipt and both new JSON copies; restore 0600 for four originals. Do not withdraw unrelated dates or change backend.')
 else:d.update(forward=None,eligible=False,reason='No backend deployment. Re-pin complete forward scope and rehearse before reload. No rollback is needed now.')
 emit(out/role/'rollback.json',d)
 return dict(labels=labels1,phase=phase,targets=len(entries),backups=sum(r['old'] is not None for r in entries),
             rollback_sha=digest(out/role/'rollback.json'),rows=[{k:v for k,v in r.items() if k not in ('target','backup')} for r in entries])
a=plan_for('web',labels[4:],web,'LIVE_V12')
b=plan_for('backend',labels[:4],backend,'PREIMAGE_ONLY')
emit(e/'evidence/independent-backups.json',dict(web=a,backend=b,intersection=len(webpaths.intersection(sources))))
print('web and backend',[(t['targets'],t['backups']) for t in [a,b]],'overlap',len(webpaths.intersection(sources)))
