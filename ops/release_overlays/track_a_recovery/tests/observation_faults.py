from pathlib import Path
import os,sys,json,tempfile,shutil
sys.path.insert(0,os.environ['X']+'/r16_v4_core')
from v4_core.api import five_observation as a
from unittest.mock import patch
d=Path.cwd()
with tempfile.TemporaryDirectory(dir=d/'connect') as tmp:
 state=Path(tmp)/'state'
 shutil.copytree(d/'connect/stage',state)
 with patch.object(a,'STATE',state):
  index,=(state/'research/a_model_observation').glob('*.json')
  when=index.stem
  original=index.read_bytes()
  info=json.loads(original)
  assert a.project(when)['observation_count']==56
  for field,value in [('market','HK'),('signal_date',when),('manifest_sha256','f'*64),('stage_selection_eligible',True),('mode','NATURAL')]:
   index.chmod(0o600);index.write_text(json.dumps(info|{field:value}))
   try:a.project(when)
   except a.ERRORS:pass
   else:raise AssertionError(field)
  import hashlib
  digest=lambda b:hashlib.sha256(b).hexdigest()
  src=state/'data/research/a_model_observation'/when/info['manifest_sha256']
  other=src.parent/'alternate'
  shutil.copytree(src,other)
  mf=other/'SHA256_MANIFEST.json'
  refs=json.loads(mf.read_bytes())
  name=a.FILES['B1-60']
  lane=other/name
  altered=json.loads(lane.read_bytes())
  altered['rows'][0]['basis']='substitution'
  lane.chmod(0o600)
  lane.write_text(json.dumps(altered))
  refs[name]=dict(bytes=lane.stat().st_size,sha256=digest(lane.read_bytes()))
  mf.chmod(0o600)
  mf.write_text(json.dumps(refs))
  alternate=digest(mf.read_bytes())
  other.rename(src.parent/alternate)
  index.write_text(json.dumps(info|{'manifest_sha256':alternate}))
  try:a.project(when)
  except ValueError:pass
  else:raise AssertionError('coherent replacement')
  with patch.object(a,'REVIEWED_PREVIEW_SHA',digest(index.read_bytes())):
   assert a.project(when)['groups']['B1-60']['rows'][0]['basis']=='substitution'
  print('self-consistent alternate registration denied; positive control required changing the independent pin')
  index.write_bytes(original)
  for n,file in a.FILES.items():
   lane=src/file
   raw=lane.read_bytes();lane.chmod(0o600);lane.write_bytes(raw+b' ')
   for op in ('tamper','missing'):
    if op=='missing':lane.unlink()
    groups=a.project(when)['groups']
    assert groups[n]['status']=='ISOLATED' and groups[n]['count'] is None and not groups[n]['rows']
    assert all(x['status']!='ISOLATED' for k,x in groups.items() if k!=n)
   lane.write_bytes(raw)
  assert a.project(when)['observation_count']==56
print('5 invalid registrations rejected, 10 corrupt or missing individual lane cases isolated, unaffected groups preserved')
