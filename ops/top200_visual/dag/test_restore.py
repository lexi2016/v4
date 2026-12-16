import ops_live as o
from unittest.mock import patch
import tempfile
from pathlib import Path
root=Path(tempfile.mkdtemp(dir=o.L/'audit',prefix='restore-'))
src=root/'original'
o.atomic(src,b'example')
x=dict(src=o.ref(src),dst=str(root/'backup'),label='fixture')
with patch.object(o,'inspect_job',return_value=True):
 assert o.recovery_step(x,{'fixture'})=='UNCHANGED'
 assert o.recovery_step(x,set())=='BOOT'
 bridge=dict(x,label=o.bridge)
 assert o.recovery_step(bridge,set())=='HOLD_PLIST'
 action=o.recovery_step(bridge,{o.bridge})
 assert action=='BOOTOUT_AND_HOLD'
 with patch.object(o,'stop') as bootout,patch.object(o,'jobs',return_value={}),patch.object(o,'boot') as reload:
  o.hold_bridge(bridge,action)
  bootout.assert_called_once_with(o.bridge)
  reload.assert_not_called()
 assert not src.exists() and o.recovery_step(bridge,set())=='HELD_OFF'
 assert o.recovery_step(x,set())=='RESTORE'
 o.atomic(src,b'other')
 try:o.recovery_step(x,set())
 except ValueError:pass
 else:raise AssertionError
o.save(root/'test.json',dict(PASS=['UNCHANGED','BOOT','HOLD_PLIST','BOOTOUT_AND_HOLD','NO_RELOAD','HELD_OFF','RESTORE','DRIFT_REJECTED'],ops=o.ref(Path(o.__file__))))
print(root)
