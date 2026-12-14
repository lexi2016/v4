"""Hash the installed reader pair under its launchd-bound path; never run Hub code."""
import hashlib,json,os,re,subprocess,plistlib,stat
from pathlib import Path
home=Path.home()
l=Path(os.environ['L'])
w=Path(os.environ['Y'])
hub=home/'Library/Application Support/com.top200.hub.research/runtime'
candidate=Path(os.environ['HUB'])/'03_ISOLATED_STAGING/W7_R09_HUB_PATCH_20261214/candidate'
pairs={('b7862622af20f8f2ce2dba21f7df82cfa668391c7270b4df66acf6e29c88e072','7a2b32cbbb7462e8c8a8d1f506c81fa15f98dd6ffa333c2f6c0fb7f7c3f7016a'):400,
       ('853a993fbc95e61aae037ba6881a87323d7071ac76bde84987c446cea27ae16f','222fdbdb1ca62df1bed202ac5c6393eecaee8753dbfa61600d4031da88a84742'):600}
def raw(p):
 s=p.lstat()
 if not (p.resolve()==p and stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and s.st_size<=2048*1024):raise ValueError('unsafe')
 b=p.read_bytes()
 if p.lstat()!=s:raise ValueError('changed')
 return b
def sha(p):return hashlib.sha256(raw(p)).hexdigest()
def label(name):
 p=home/'Library/LaunchAgents'/(name+'.plist')
 a=plistlib.loads(raw(p));assert a['Label']==name
 detail=subprocess.check_output(['launchctl','print','gui/'+str(os.getuid())+'/'+name],text=True)
 assert str(p) in detail and a['ProgramArguments'][2] in detail
 print(name,re.search(r'(?m)^\s*state = (.+)$',detail)[1],sha(p)[:12])
 return a,detail
for n in ['sop12_check','premarket_check']:
 a,_=label('com.top200.hub.research.'+n)
 assert Path(a['ProgramArguments'][2])==hub/'w6_control.py'
a,info=label('com.lexi.stage-center.scheduler')
b,pre=label('com.lexi.stage-center.a-opening-precapture')
app=Path(a['EnvironmentVariables']['V4_APP_ROOT'])
preapp=Path(b['ProgramArguments'][2]).parents[1]
assert str(app) in info and str(preapp) in pre
def verify(root,apps):
 f=root/'w6_v4_readers.json'
 reader=sha(f)
 spec=json.loads(raw(f))
 h=[sha(p/'infrastructure/a_auction_final.py') for p in apps]
 assert h[0]==h[1]==spec['bridge_sha256']
 cap=pairs[(h[0],reader)]
 assert ('READER_PIN = "'+reader+'"') in raw(root/'hub_e1_sources.py').decode()
 assert all(sha(p/'stage_center/candidate_input.py')==spec['candidate_sha256'] for p in [preapp,app])
 assert [l/x for x in spec['roots']]==[preapp,app]
 assert sha(f)==reader
 print('matched',cap,h[0],reader)
 return cap
print('loaded launch definitions only, natural receipt pending')
assert verify(hub,[preapp,app])==400
print('offline candidate')
assert verify(candidate,[w/'backend/precapture',w/'backend/stage'])==600
(a,b),(c,d)=pairs
assert (a,d) not in pairs and (c,b) not in pairs
print('cross pairing rejected x2. Live 600 NOT ACTIVE')
