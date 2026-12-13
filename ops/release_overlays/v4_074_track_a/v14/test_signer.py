"""Execute against an isolated copy only. The installed application supplies owned_io."""
from pathlib import Path
import datetime as dt
from hashlib import sha256
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from unittest.mock import patch

if not __debug__: raise RuntimeError("checks required")
here=Path(__file__).absolute().parent
sys.path.insert(0,os.environ["M"])
s=importlib.util.spec_from_file_location("tested_freeze",here/"main/ops/dualcore_freeze.py")
d=importlib.util.module_from_spec(s)
s.loader.exec_module(d)
pin=json.loads((here/"evidence/intake.json").read_bytes())
day=dt.date.fromisoformat(pin["day"])
ymd=day.strftime("%Y%m%d")
clock=dt.datetime.combine(day,dt.time(8,0,10),tzinfo=d.ZONE)
relative=Path("preselection_pools")/ymd/"dualcore"
real=d.DATA/relative
names=json.loads((real/"originals.receipt.json").read_bytes())["originals"]
full={"B1-60":5,"OLD28_R1":0}
assert len(names)==6
with patch.dict(os.environ,{"V4_DUALCORE_INTAKE_PIN":json.dumps(pin),"V4_DUALCORE_CONFIG_PIN":""}):
    verified=d.inputs(day)
    assert verified["research_counts"]==full and not verified["rejected_legs"]
    assert verified["pit_certified"] is False and verified["regime"]=="R2"
    assert d.readonly_d1_trend(day)["status"]=="CANNOT_CONFIRM"
    assert d.inputs(day-dt.timedelta(days=1))["status"]=="NOOP_NON_TRADING_DAY"
    assert d.inputs(day+dt.timedelta(days=1))["status"]=="UPSTREAM_POOL_MISSING"
    print("READ_ONLY",verified)
cases=[(c,f) for f in [*names,"originals.receipt.json","research.receipt.json"]
       for c in ("missing","drift","symlink","hardlink","mode")]
cases += [(c,None) for c in ("valid","foreign","bad_pin","bad_date","wrong_clock","early","late","both","duplicate","prior_artifact")]
for fault,leaf in cases:
    with tempfile.TemporaryDirectory(dir=here/"box") as temp:
        target=Path(temp)/"native"
        slot=target/relative.parent
        frozen=target/relative
        frozen.mkdir(parents=True)
        for name in [*names,"originals.receipt.json","research.receipt.json"]:
            shutil.copy2(real/name,frozen/name)
        token=dict(pin)
        claims=target/"dualcore_freeze"/ymd
        before=clock
        other=Path(temp)/"other"
        if leaf:
            f=frozen/leaf
            if fault=="missing":f.unlink()
            if fault=="drift":
                data=f.read_bytes()
                f.unlink()
                f.write_bytes(bytes([data[0]^1])+data[1:])
                f.chmod(0o600 if leaf=="research.receipt.json" else 0o400)
            if fault=="symlink":f.rename(other);f.symlink_to(other)
            if fault=="hardlink":os.link(f,other)
            if fault=="mode":f.chmod(0o640)
        if fault=="bad_pin":token["originals"]={"bytes":1339,"sha256":"0"*64}
        if fault=="bad_date":token["signal_date"]=day.isoformat()
        if fault=="wrong_clock":before=clock-dt.timedelta(days=1)
        if fault=="early":before=clock.replace(hour=7,minute=59)
        if fault=="late":before=clock.replace(minute=30)
        if fault=="prior_artifact":(slot/"OLD28_R1.csv").write_bytes(b"prior")
        env={"V4_DUALCORE_INTAKE_PIN":json.dumps(token),"V4_DUALCORE_CONFIG_PIN":"{}" if fault=="both" else ""}
        leg=next((k for k in full if (leaf or "").startswith(k+".")),None)
        with patch.object(d,"DATA",target),patch.object(d,"now",return_value=before),patch.dict(os.environ,env),patch.object(d.subprocess,"run",side_effect=AssertionError):
            try:result=d.issue(other if fault=="foreign" else target,ymd)
            except (OSError,ValueError) as err:
                assert (leaf and not leg) or fault in ("foreign","bad_pin","bad_date","both","prior_artifact"), (fault,leaf,str(err))
                if fault=="prior_artifact":assert (slot/"OLD28_R1.csv").read_bytes()==b"prior"
                else:assert not claims.exists()
                assert not (slot/"OLD28_R1.receipt.json").exists()
                continue
            if fault in ("wrong_clock","early","late"):
                assert result["status"]=="NOT_DUE" and not claims.exists()
                continue
            assert leg or fault in ("valid","duplicate"),(fault,leaf)
            assert result["research_counts"]=={k:v for k,v in full.items() if k!=leg}
            assert result["status"]=="PIT_UNCERTIFIED" and not (slot/"B1-60.csv").exists()
            assert set(result["rejected_legs"])==({leg} if leg else set())
            assert not (slot/(day.isoformat()+".v2_sources.json")).exists()
            if leg=="OLD28_R1":
                assert result["legs"]=={} and not (slot/"OLD28_R1.csv").exists()
            else:
                rc=json.loads((slot/"OLD28_R1.receipt.json").read_bytes())
                raw=(slot/"OLD28_R1.csv").read_bytes()
                assert raw==b"ts_code\n" and rc["trade_date"]==day.isoformat() and rc["signal_date"]==pin["signal_date"]
                assert rc["bytes"]==8 and rc["sha256"]==sha256(raw).hexdigest() and rc["status"]=="BLOCKED_NON_R1"
                assert rc["row_count"]==0 and rc["pit_certified"] is False and rc["market"]=="A"
            if fault=="duplicate":assert d.issue(target,ymd)["status"]=="ALREADY_CLAIMED"
print("PASS offline 08:00 cases",len(cases),"natural_runs=0")
