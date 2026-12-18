from pathlib import Path
import hashlib,os,json,collections,re,sys,datetime
from hashlib import sha256
w=Path.cwd()
b=Path(os.environ["B"])/"preselection_pools/20261221"
p=Path(os.environ["H"])/"v5-216/runs/20261218/1900/V5_EVENING_1900_RISK_SWEEP_20261221.json"
raw=p.read_bytes()
r=json.loads(p.with_suffix(".receipt.json").read_bytes())
v=json.loads(raw)
meta,=[i for i in r["files"] if i["file_name"]==p.name]
assert meta["sha256"]==sha256(raw).hexdigest() and meta["bytes"]==len(raw)
assert r["status"]=="PASS" and r["trade_date"]==v["trade_date"]=="2026-12-21" and r["signal_date"]==v["signal_date"]=="2026-12-18"
assert r["FIT"]==0 and all(r[k] is False for k in ("orders_sent","production_allowed","buy_gate_updated"))
assert datetime.datetime.fromisoformat(r["completed_at"])<=datetime.datetime.now().astimezone()
rows=v["pool_dual_light_rows"]+v["red_list"]+v["yellow_anomaly_list"]
red={a["code"] for a in rows if "RED" in {a["announcement_light"],a["composite_gate_light"]}}
ok={a["code"] for a in rows if a["s1_data_status"]=="OK" and a["announcement_light"] in ("GREEN","YELLOW") and a["composite_gate_light"] in ("GREEN","YELLOW")}
ok-=red|{a["code"] for a in rows if a["s1_data_status"]!="OK"}
result=dict(mode="READ_ONLY_PROJECTION_NOT_PUBLISHED",risk_sha256=meta["sha256"],trade_date="20261221",FIT=0)
for name in ("a_d1_premarket_pool","a_share_research_recommendation_pool","hkconnect_d1_top100"):
    data=(b/(name+".json")).read_bytes()
    doc=json.loads(data);assert doc["trade_date"]=="20261221"
    syms=[r["symbol"] for r in doc["rows"]]
    assert len(syms)==len(set(syms))
    out=result[name]=dict(sha256=sha256(data).hexdigest(),count=len(syms),status=doc["status"])
    if name.startswith("hk"):
        assert all(re.fullmatch("HK[.][0-9]{5}",c) for c in syms) and len(syms)==100
    else:
        assert all(re.fullmatch("A[.][0-9]{6}",c) for c in syms)
        codes={s[2:] for s in syms}
        bad=codes&{"688121","002717"}
        allowed=(codes&ok)-bad
        out.update(gaps=sorted(bad),red=sorted(codes&red),unknown=sorted(codes-ok-red),
                   evidence_eligible=sorted(allowed),eligible_count=len(allowed))
        assert not bad and not allowed&red and len(codes)==len(allowed)+len(codes&red)+len(codes-ok-red)
    print(name,out["count"],len(out.get("red",[])),len(out.get("unknown",[])),out.get("eligible_count"),out["sha256"])
q=json.loads((w/"evidence/workbench_to_stage_funnel.receipt.json").read_bytes())
assert q["raw_admitted"]==53 and q["raw_risk_intersection"]==["300767.SZ"] and len(q["stage_admitted"])+sum(q["excluded_by_reason"].values())==q["workbench_count"]==77 and not q["unexplained_drop_count"]
print("77 raw 53 eligible",len(q["stage_admitted"]),q["excluded_by_reason"])
out=w/"evidence"/("ledger-"+datetime.datetime.now().strftime("%H%M%S")+".json")
out.write_text(json.dumps(result,indent=2));out.chmod(0o400);print(out)
