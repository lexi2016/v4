from pathlib import Path
from unittest.mock import patch
from datetime import datetime
import json,sys,os,tempfile,plistlib
w=Path.cwd()
j=Path(os.environ["J"])
sys.path[:0]=[str(j),str(j/"upstreams")]
import ops,infrastructure
ops.__path__=[str(w/"main/ops"),*ops.__path__]
infrastructure.__path__.insert(0,str(w/"main/infrastructure"))
from ops import dualcore_freeze as dc
from infrastructure import dualcore_intake as intake
from hashlib import sha256
env=plistlib.loads((Path(os.environ['L'])/'com.lexi.v4.scheduler.plist').read_bytes())["EnvironmentVariables"]
os.environ.update(env)
root=Path(tempfile.mkdtemp(dir=w/"cases"))
from infrastructure import close_authority
close_authority.ROOT=root / "absent-evidence"
item=json.loads((intake.SIGNED/"2026-12-18.json").read_bytes())
ref=item["files"]["receipt"]
data=Path(ref["path"]).read_bytes()
assert sha256(data).hexdigest()==ref["sha256"]
inc=json.loads(data)
panel=intake.registered_panel(inc["source"],"20261218")
print("registered panel",panel["generation_id"],"pit_certified",panel.get("pit_certified"),"prefixes",len(panel.get("qfq_prefixes",{})))
info=dict(status="BOUND",bound=dict(increments=[item]),increment=data,signal_date="2026-12-18")
for minute in [1,5,29]:
    with patch.object(dc,'inputs',return_value=info),patch.object(dc,'now',return_value=datetime(2026,12,21,8,minute,tzinfo=dc.ZONE)):
        outcome=dc.issue(root,"20261221")
        print(minute,outcome['status'],outcome.get('reason'))
        assert outcome["status"]=="MISSING" and outcome["reason"]=="PIT_QFQ_PREFIX_UNPROVEN" and not (root/'dualcore_freeze/20261221/claim.json').exists()
print("PASS no claim with real unproven PIT. Future issuance NOT_CONFIRMED")
