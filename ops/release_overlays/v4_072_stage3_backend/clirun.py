from pathlib import Path
import os,sys,subprocess,hashlib,json
c=Path('backend/hub/w6_control.py').resolve()
env=dict(os.environ,PYTHONPATH=os.environ['H'])
print('cli_sha',hashlib.sha256(c.read_bytes()).hexdigest())
for day in ('2026-12-11','2026-12-14'):
 p=subprocess.run([sys.executable,'-B',str(c),'--inspect-v4',day],capture_output=True,env=env,timeout=10)
 print('candidate_uninstalled',day,p.returncode,p.stderr.decode().strip().splitlines()[-1][:110] if p.stderr else p.stdout.decode()[:92])
 assert p.returncode!=0 and b'source drift' in p.stderr
 # Use the identical CLI file in the test box, bound to the deployed reader via its module search path.
 t=Path('box/w6_control.py').resolve()
 t.write_bytes(c.read_bytes())
 assert t.read_bytes()==c.read_bytes()
 p=subprocess.run([sys.executable,'-B',str(t),'--inspect-v4',day],capture_output=True,env=env,timeout=10)
 if p.returncode!=2:print(p.stderr.decode()[-220:])
 assert p.returncode==2
 r=json.loads(p.stdout)
 assert r['inspection_only'] is True and r['trade_date']==day and not r['registry'] and not r['dualcore']
 assert (r['current'] or {}).get('count')==(317 if day.endswith('11') else None)
 print('cli_with_installed_readers',day,p.returncode,r['status'],(r['current'] or {}).get('count'))
