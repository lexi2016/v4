"""Read actual V5 sweep. Exercise stage selectors without publishing a single row."""
from pathlib import Path
from unittest.mock import patch
import json, hashlib, os, sys, plistlib
w=Path.cwd()
base=Path(os.environ["C"])
sys.path[:0]=[str(base),str(base/"upstreams")]
import infrastructure,stage_center._selection_parts as parts
live=bool(os.environ.get("POST_INSTALL"))
if not live:
    infrastructure.__path__.insert(0,str(w/'stage/infrastructure'))
    parts.__path__.insert(0,str(w/'stage/stage_center/_selection_parts'))
from infrastructure import ranking_gate as g
from stage_center.selection import select_a_0925_auction, select_a_live_stage, select_a_stage
if not live:
    g.ROOT=w/'cases/enrolled'
env=plistlib.loads((Path(os.environ["L"])/"com.lexi.stage-center.scheduler.plist").read_bytes())["EnvironmentVariables"]
day="20261221"
with patch.dict(os.environ,env):
    actual,sha,members=g.current_sweep(day)
proof=json.loads((g.ROOT/"V5_RED_EXCLUDED-20261221.json").read_bytes())
assert sha==proof["risk_sha256"]
for name,info in proof["pools"].items():
    p=Path(os.environ["V"])/"state/data/preselection_pools"/day/(name+".json")
    data=p.read_bytes()
    assert hashlib.sha256(data).hexdigest()==info["input_sha256"]
    rows=[dict(code=r["symbol"]) for r in json.loads(data)["rows"]]
    accepted,notes=g.eligible(rows,day,[])
    assert [g.equity_code(i["code"]) for i in accepted]==info["ranked"]
    assert set(info['ranked'])<=members and not set(info['ranked'])&set(proof['red'])
    assert not {"688121","002717"}&set(info["ranked"])
    assert len(rows)==len(accepted)+len(info['excluded'])+len(info['not_equity'])
    assert all(proof['s1'][c]['status'] in ('OK','N/A_BY_SCOPE') for c in info["outside_s1_export"])
    print(name,len(rows),len(accepted),len(info['excluded']),len(info['not_equity']),len(info["outside_s1_export"]))
risk=next(c for c in proof["pools"]["a_share_research_recommendation_pool"]["ranked"] if proof["s1"][c]["count"])
codes=["A.002538","600476.SH","A.000660","A.510300",risk,"000001.SZ"]
rows=[dict(code=c,time='09:25',price=11,prev_close=10,amount=100000,formal_eligible=True,
           open=11,high=12,low=10,close=11,lastPrice=11,lastClose=10,volume=5000,bar_count=5,
           window_change_pct=1,close_position=.4) for c in codes]
for fn in [select_a_live_stage,select_a_0925_auction,select_a_stage]:
    args=[] if fn==select_a_0925_auction else ["STAGE_0930_0935"]
    d=fn(rows,day,*args,'a'*64)
    assert {r["code"] for r in d['rows']}==set(codes[-2:]),d['rows']
    assert "S1_RISK_WARNING:"+risk in d["source_evidence"]
    print("PASS",fn.__name__,d["selected_rows"],d["source_rows"])
with patch.object(g,"ROOT",w/'cases/absent'):
    try:g.eligible(rows,day,[])
    except (ValueError,OSError):pass
    else:raise AssertionError()
print("PASS red blocked, scope exclusions, S1 warning only, no write")
