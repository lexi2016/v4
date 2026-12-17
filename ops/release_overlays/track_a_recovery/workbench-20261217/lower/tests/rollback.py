"""Isolated tests for the drain barrier only, no launchd or process calls."""
import ast,subprocess
from pathlib import Path
from types import SimpleNamespace
tree=ast.parse((Path(__file__).parents[1]/'install.py').read_text())
fn=next(f for f in tree.body if isinstance(f,ast.FunctionDef) and f.name=='stop_failed_candidate')
for mode in ['removed','delayed','busy','unknown','stuck']:
 calls=[];clock=[0]
 def sleep(t):clock[0]+=t
 def registered():
  if mode=='unknown':raise RuntimeError('unknown')
  return mode=='stuck' or (mode=='delayed' and clock[0]<1)
 def stop():
  calls.append('bootout')
  raise subprocess.TimeoutExpired('simulated',1)
 def drain(n):
  calls.append('drain')
  if mode=='busy':raise RuntimeError('busy')
 env=dict(registered=registered,unregister=stop,drained=drain,subprocess=subprocess,time=SimpleNamespace(monotonic=lambda:clock[0],sleep=sleep))
 exec(compile(ast.Module([fn],type_ignores=[]),'barrier','exec'),env)
 try:env['stop_failed_candidate']()
 except RuntimeError as exc:
  assert mode in ('busy','unknown','stuck') and 'ROLLBACK_PENDING_DRAIN' in str(exc)
 else:
  assert mode in ('removed','delayed') and calls[-1]=='drain'
 assert clock[0]<=35.25 and calls.count('bootout')<=1
 print(mode,'PASS',clock[0])
