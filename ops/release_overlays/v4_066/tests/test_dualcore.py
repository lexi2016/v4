from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import pytest
import ops
ops.__path__=[str(Path(__file__).resolve().parents[1]/"main_source/ops"),*ops.__path__]
from ops import dualcore_freeze as d

def clock(monkeypatch):
    monkeypatch.setattr(d,"now",lambda:datetime(2026,12,14,8,2,tzinfo=d.ZONE))

def test_live_preflight(tmp_path,monkeypatch):
    clock(monkeypatch)
    result=d.issue(tmp_path,"20261214")
    print(json.dumps(result))
    assert result["status"]=="UPSTREAM_POOL_MISSING"
    assert not (tmp_path/"preselection_pools").exists()
    assert d.issue(tmp_path,"20261214")["status"]=="ALREADY_CLAIMED"

@pytest.mark.parametrize("fault",["ok","slow_prepare","slow_link","bad_date","bad_gate","bad_rank","bad_digest","non_r1","late","child_error"])
def test_legs(tmp_path,monkeypatch,fault):
    clock(monkeypatch)
    codes=[f"{i:06}.SZ" for i in range(1,6)]
    names=tmp_path/"names.csv"
    names.write_text("ts_code,name\n"+"".join(c+",unit\n" for c in codes))
    info=dict(status="BOUND",signal_date="2026-12-11",regime="R2" if fault=="non_r1" else "R1",
              bound={},engine=str(tmp_path/"fixture.py"),names=str(names))
    monkeypatch.setattr(d,"inputs",lambda day:info.copy())
    if fault=="late":
        monkeypatch.setattr(d,"now",lambda:datetime(2026,12,14,8,30,tzinfo=d.ZONE))
        assert d.issue(tmp_path,"20261214")["status"]=="NOT_DUE"
        return
    if fault=="bad_digest":
        with pytest.raises(ValueError):d.checked(names,"0"*64)
        return
    Path(info['engine']).write_text("""import sys
from pathlib import Path
if %r: sys.exit(7)
p=Path(sys.argv[-1])/("b1_60_scores.csv" if sys.argv[1]=="b1" else "old28_r1_scores.csv")
p.write_text("ts_code,signal_date,trade_date,market_regime,edge20_pass,stock_guard_pass,raw_score,final_score\\n"+"".join(c+",%s,2026-12-11,R1,%s,True,1,1\\n" for c in %r))
"""%(fault=="child_error","2026-12-10" if fault=="bad_date" else "2026-12-11",fault!="bad_gate",codes if fault!="bad_rank" else codes[:1]*5))
    if fault in {"slow_prepare","slow_link"}:
        method = "write_bytes" if fault=="slow_prepare" else "link_exact_bytes"
        original = getattr(d.SafeRoot,method)
        def delayed(self, path, *args, **kwargs):
            result = original(self,path,*args,**kwargs)
            if path.endswith("index.pending"):
                monkeypatch.setattr(d,"now",lambda:datetime(2026,12,14,8,30,1,tzinfo=d.ZONE))
            return result
        monkeypatch.setattr(d.SafeRoot,method,delayed)
        with pytest.raises(ValueError,match="INDEX_LATE"):
            d.issue(tmp_path,"20261214")
        assert not list(tmp_path.rglob("*.v2_sources.json"))
        assert list(tmp_path.rglob("index.pending"))
        return
    if fault.startswith("bad") or fault=="child_error":
        with pytest.raises((ValueError,d.subprocess.CalledProcessError)):d.issue(tmp_path,"20261214")
        assert not list(tmp_path.glob("preselection_pools/*/receipts/*.json"))
        return
    result=d.issue(tmp_path,"20261214")
    assert result["status"]==("FROZEN" if fault=="ok" else "PARTIAL")
    root=tmp_path/"preselection_pools/20261214"
    for role in ("B1-60","OLD28_R1"):
        if fault=="non_r1" and role=="OLD28_R1":
            assert not (root/(role+".csv")).exists()
            continue
        raw=(root/(role+".csv")).read_bytes()
        doc=json.loads((root/"receipts"/(role+".json")).read_bytes())
        assert doc["artifact_sha256"]==hashlib.sha256(raw).hexdigest()
        assert doc["row_count"]==5 and doc["artifact_bytes"]==len(raw)

    import v2_card_inputs as hub
    ref=result['owner_sources']
    raw=Path(ref["path"]).read_bytes()
    assert ref['sha256']==hashlib.sha256(raw).hexdigest() and ref['bytes']==len(raw)
    payload=json.loads(raw)
    excluded={}
    pools=hub.load_pools(payload["frozen_sources"]["pools"],"2026-12-14","2026-12-11",
                         datetime(2026,12,14,8,35,tzinfo=d.ZONE),excluded)
    assert set(pools)==({"B1-60"} if fault=="non_r1" else {"B1-60","OLD28_R1"}),excluded
    assert all(list(pool)==codes for pool in pools.values())
    (root/"B1-60.csv").write_bytes(b"ts_code\n")
    excluded={}
    pools=hub.load_pools(payload["frozen_sources"]["pools"],"2026-12-14","2026-12-11",
                         datetime(2026,12,14,8,35,tzinfo=d.ZONE),excluded)
    assert "B1-60" in excluded and "B1-60" not in pools
