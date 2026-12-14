"""Only the isolated test harness connects to the approved offline replay."""
import os,sys,json,hashlib
from pathlib import Path
import uvicorn
from launch.serve_act032_read_only import build_app
assert sys.argv[1]=='--manifest' and sys.argv[3]=='--uds' and len(sys.argv)==5 and '/' not in sys.argv[4]
app=build_app(Path(sys.argv[2]),os.environ['V4_RELEASE_MANIFEST_SHA256'])
from v4_core.api.verified_reader import read
def receipt(target):
 folder=Path(os.environ['D'])/'five/验收'/target/os.environ['OBS_KEY']
 refs=json.loads(read(folder/'SHA256_MANIFEST.json',folder.name))
 return read(folder/'观察回执.json',refs['观察回执.json']['sha256'])
app.state.read_a_observation=receipt
uvicorn.run(app,uds=sys.argv[4],log_level='warning',access_log=False)
