import json, sys, runpy, os, logging
from pathlib import Path
from unittest.mock import Mock
from copy import deepcopy
k=Path(os.environ["X"])/'r16_v4_core'
sys.path.insert(0,str(k))
from v4_core.read_models.native_access import NativeAccess
inputs=json.loads(Path('next.json').read_bytes())['inputs']
NativeAccess.verify(inputs)
for key in inputs['native_roots']:
    for field in ('volume_uuid','path','inode'):
        bad=deepcopy(inputs)
        bad['native_roots'][key][field]='mismatch'
        try: NativeAccess.verify(bad)
        except ValueError as e: assert str(e)=='NATIVE_ROOT_IDENTITY_CHANGED'
        else: raise AssertionError
try: NativeAccess.verify(dict(inputs,publication_id='0'*64))
except (OSError,ValueError): pass
else: raise AssertionError
start=runpy.run_path(str(k/'launch/serve_act032_read_only.py'))['_bounded_start']
logging.disable(logging.CRITICAL)
for fail in (ValueError(),SystemExit(1)):
    job=Mock(side_effect=fail)
    delays=[]
    try: start(job,delays.append)
    except (ValueError,SystemExit) as e: assert e is fail
    else: raise AssertionError
    assert job.call_count==3 and delays==[2,4]
assert start(Mock(side_effect=[OSError(),42]),lambda n:None)==42
print('valid + 12 substitutions + source tamper + 2 persistent failures + transient recovery passed')
