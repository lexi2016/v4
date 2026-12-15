import os,sys,plistlib,json,hashlib
from pathlib import Path
job=Path.home()/'Library/LaunchAgents/com.lexi.v4.scheduler.plist'
p=plistlib.loads(job.read_bytes())
assert p['Label']==job.stem
e=p['EnvironmentVariables']
app=Path(e['V4_APP_ROOT'])
assert p['ProgramArguments']==['/bin/bash',str(app/'ops/launch_v4_macos_scheduler.sh')]
os.environ.update(e)
sys.path.insert(0,str(app))
from ops.run_v4_macos_scheduler_daemon import _verify_main_runtime_role
assert Path(_verify_main_runtime_role.__code__.co_filename).is_relative_to(app)
path=app.parent/'startup-manifest.json'
assert str(path)==e['V4_RELEASE_MANIFEST_PATH']
manifest=json.loads(path.read_bytes())
assert manifest['release_id']==e['V4_RELEASE_ID'] and manifest['app_root']==str(app)
assert manifest['RESEARCH_ONLY'] is True and all(manifest[k] is False for k in ('buy_gate_updated','production_allowed','orders_sent'))
_verify_main_runtime_role(e['V4_MAIN_CURRENT_ROLE_PIN'],app,e['V4_RELEASE_ID'],manifest)
print('Main binding and all current inventory files verified',hashlib.sha256(path.read_bytes()).hexdigest()[:12])
