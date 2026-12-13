"""Exercise the installed dualcore reader with the personal workspace denied by Seatbelt."""
import ctypes,os,sys,json
from pathlib import Path
from hashlib import sha256
if not __debug__:raise RuntimeError("checks required")
v=Path.home()/'Library/Application Support/com.lexi.v4.local'
l=v/'candidates'/os.environ['CANDIDATE_NAME']
sys.path.insert(0,str(l/'source/r16_v4_core'))
from v4_core.read_models.dualcore import registered_freeze
p=l/'release_manifest_live_18874.json'
assert sha256(p.read_bytes()).hexdigest()=='f5bdbc9dcad972d38bd3bc831a25cda4f9abd1bab80eb3fd6624015ebb93112f'
j=json.loads(p.read_bytes())
assert j['inputs']['owner_root']==str(v/'state')
scope=j['inputs']['d1_owner_display']['dualcore']
assert scope['sha256']=='1f6ed6bcfcc31230a416379011680c37d222d0305d7424563b12ba83910b5c3c'
root=v/'state/data'
check=ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
check.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
check.restype=ctypes.c_int
for x in ('Desktop/学习/agents调试/_active_runs','Desktop/学习/v4_app','Library/Application Support/com.lexi.v35.local','Library/Application Support/com.lexi.v4.local/state/research_panel_daily/a_history_authority'):
 for op in ('file-read-data','file-read-metadata','file-write-data'):
  assert check(os.getpid(),op.encode(),1,ctypes.c_char_p(os.fsencode(Path.home()/x/'sentinel')))==1
print('12 policy checks PASS')
got=[]
def observe(evt,args):
 if evt=='open' and isinstance(args[0],str):got.append(args[0])
sys.addaudithook(observe)
a,b=registered_freeze(root,'2026-12-14',scope)
assert not b and len(a['B1-60']['rows'])==5 and not a['OLD28_R1']['rows']
assert a['OLD28_R1']['status']=='BLOCKED_NON_R1'
assert all(x['source_binding']['pit_certified'] is False for x in a.values())
assert all(registered_freeze(root,other,scope) is None for other in ['2026-12-11','2026-12-15'])
assert not any('/Desktop/' in x for x in got)
print('READS',sorted(set(x.replace(str(v),'V4') for x in got)))
print('passed installed reader 5/0 with entire Desktop denied; isolated process only')
