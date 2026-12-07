"""Custody and pure-ranking extracts for W4. Every IS file is already physically pure."""
import argparse
import csv
from datetime import date
from hashlib import file_digest, sha256
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent
ARCH = Path.home()/"Desktop/待删除文件夹"
W2 = ARCH/"V4_W2_R10_FINAL_INTEGRATION_20261207"
ORIGINAL = ROOT.parent/"V4_POOL_20Y_PROP_QFQ_20261207"
TOP200 = ARCH/"V4_DIAG_TOP200_PORTRAIT_01"
PURE = TOP200/"pure_is"
IS_END = date(2021,12,31)
OOS_START = date(2022,1,4)
OOS_END = date(2026,12,4)
FIRST = date(2008,1,2)
PURE_INPUTS = {
    "quotes": (PURE/"IS_QUOTES.parquet","801b8a6c72a4ae752899682878f6370b6f0f4620b0f88ff241c6eb8b76dd95a4"),
    "pool": (PURE/"IS_COMMON_POOL.parquet","4a843b888da6024657282cae08e2ee217ccb5992cd5b41aead5e7018236711bc"),
    "calendar": (PURE/"IS_CALENDAR.csv","8d061765e3dfa8936b5e0b0778c6d1038fabed9f5f79dbf75ac5eec3177a37fa"),
}
ORIGINAL_INPUTS = {
    "quotes": (ORIGINAL/"PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet","31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868"),
    "pool": (ORIGINAL/"PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet","0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72"),
    "calendar": (ORIGINAL/"TC20Y_PROP_QFQ_DAILY_ROUTING.csv","cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12"),
}
DEV_PIN="b1300c6c5e10453bc13269312a4ad53389f5155787f2a689f15dd606300e0187"
INTENT_PIN="e26bf19fea72b753478c0e2822fa687eb0b0f41514bea7a3d09b748b9b1416ae"
W2_POLICY="8b7afc48237cdc8542870398a0cdb361a8f3fc22daebe0434ca8af98945cdc84"
W3 = {"PURE_PICK_AUDIT_20261207.md":"b19ea434f087191bfae29ef84d15c20f8c2cb72489b74b80d1a0ec7da44dadb5",
      "PURE_PICK_AUDIT_20261207.csv":"2db2c312e394782ed2664bb946cefea069e784f3918d8455cc29916b4e292a34"}
BASELINE_COLS = ("trade_date","arm","ts_code","rank")

def sha(path):
    with path.open("rb") as f:
        return file_digest(f,"sha256").hexdigest()

def verified(path,pin):
    assert path.is_file() and not path.is_symlink() and sha(path)==pin,path
    return {"path":str(path),"sha256":pin,"bytes":path.stat().st_size}

def j(path):
    return json.loads(path.read_bytes())

def write_json(path,obj):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n")
    tmp.rename(path)

def day_max(path,column):
    parquet=pq.ParquetFile(path)
    ci=parquet.schema.names.index(column)
    meta=parquet.metadata
    stats=[meta.row_group(i).column(ci).statistics for i in range(meta.num_row_groups)]
    assert all(s is not None and s.has_min_max for s in stats),path
    return min(s.min for s in stats),max(s.max for s in stats),meta.num_rows

def catalog_is():
    custody=j(PURE/"TOP200_STAGE0_PROJECTION_RECEIPT.json")
    original={a["projected_file"]:a for a in custody["outputs"]}
    facts={}
    for key,(path,pin) in PURE_INPUTS.items():
        assert original[path.name]["output_sha256"]==pin
        facts[key]=verified(path,pin)
        if key!="calendar":
            lo,hi,rows=day_max(path,"trade_date")
            assert hi==IS_END and lo>=date(2006,1,1)
            facts[key].update(min_date=str(lo),max_date=str(hi),rows=rows)
    routing=pd.read_csv(PURE_INPUTS["calendar"][0],dtype={"trade_date":str})
    assert len(routing)==3890 and routing.trade_date.iloc[-1]==str(IS_END)
    assert routing.trade_date.iloc[483]==str(FIRST) and routing.trade_date.is_unique
    return facts,routing

def source_module(path):
    spec=importlib.util.spec_from_file_location("frozen_edge_w4",path)
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

def verify_annual(pin,year,projection=None):
    path=projection or Path(pin["path"])
    ref=verified(path,pin["output_sha256" if projection else "sha256"])
    lo,hi,rows=day_max(path,"trade_date")
    assert lo.year==hi.year==year and hi<=IS_END,(path,lo,hi)
    return path,dict(ref,min_date=str(lo),max_date=str(hi),rows=rows)

def b1_edges(routing, quote_path):
    edge_path=ARCH/"B1_60_FINAL_20261207/vendor/edge_rolling.py"
    proposal=j(W2/"dev/W2_DEV_POLICY_PROPOSAL.json")
    # Compare against W2 pre-draw manuscript, which is metadata and contains no scores.
    manifest=j(W2/"PRE_DRAW_MANIFEST_LOCK.json")
    def find_edge(obj):
        if isinstance(obj,dict):
            for key,val in obj.items():
                if str(key).endswith("/edge_rolling.py") and isinstance(val,(str,dict)):
                    return val if isinstance(val,str) else val.get("sha256")
                result=find_edge(val)
                if result:
                    return result
        if isinstance(obj,list):
            for item in obj:
                result=find_edge(item)
                if result:
                    return result
        return None
    pin=find_edge(manifest) or find_edge(proposal)
    assert pin, "MISSING_PINNED_EDGE_ESTIMATOR"
    proof=verified(edge_path,pin)
    estimator=source_module(edge_path).edge_rolling
    quote_cols=["open","high","low","close"]
    frame=pq.read_table(quote_path,columns=["trade_date","ts_code",*quote_cols]).to_pandas()
    days=routing.trade_date.to_numpy(dtype="datetime64[D]")
    symbols=np.unique(frame.ts_code.to_numpy())
    p=np.searchsorted(days,frame.trade_date.to_numpy(dtype="datetime64[D]"))
    q=np.searchsorted(symbols,frame.ts_code.to_numpy())
    assert np.array_equal(days[p],frame.trade_date.to_numpy(dtype="datetime64[D]"))
    arrays={}
    for col in quote_cols:
        arr=np.full((len(symbols),len(days)),np.nan)
        arr[q,p]=frame[col].to_numpy()
        arrays[col]=arr
    del frame
    edge=np.full((len(days),len(symbols)),np.nan)
    with np.errstate(all="ignore"):
        for k in range(len(symbols)):
            prices=pd.DataFrame({col:array[k] for col,array in arrays.items()},copy=False)
            edge[:,k]=estimator(prices,window=20).to_numpy()
    return days,symbols,edge,proof

def pft_rows(pft,regimes):
    scored=pft[pft.has_model_score&pft.stock_guard_pass&np.isfinite(pft.raw_score)]
    ordered=scored.sort_values(["trade_date","rank_in_pool","ts_code"],kind="stable")
    for day,rows in ordered.groupby("trade_date",sort=True):
        key=str(day)
        assert rows.market_regime.eq(regimes[key]).all(),key
        for rank,code in enumerate(rows.ts_code.iloc[:5],1):
            if regimes[key]=="R1":
                yield (key,"OLD28_R1",code,rank)
            yield (key,"OLD28_UNGATED",code,rank)

def prepare_is():
    facts,routing=catalog_is()
    dev_path=W2/"W2_R10_DEV_SOURCE_PINS.json"
    verified(dev_path,DEV_PIN)
    dev=j(dev_path)
    assert dev["cutoff"]==str(IS_END)
    years=range(2008,2022)
    assert set(dev["b1_year_shards"])==set(map(str,years))
    roster=j(PURE/"TOP200_STAGE0_PROJECTION_RECEIPT.json")
    roster={r["projected_file"]:r for r in roster["outputs"]}
    days,symbols,edges,edge_proof=b1_edges(routing,PURE_INPUTS["quotes"][0])
    proof=[edge_proof]
    regimes=dict(zip(routing.trade_date,routing.market_regime,strict=True))
    out=ROOT/"input_is/baselines.csv"
    with out.open("x",newline="") as f:
        w=csv.writer(f)
        w.writerow(BASELINE_COLS)
        for year in years:
            p,ref=verify_annual(dev["b1_year_shards"][str(year)],year)
            proof.append(ref)
            b=pq.read_table(p,columns=["trade_date","ts_code","rank_in_pool","top5_flag"]).to_pandas()
            b.sort_values(["trade_date","rank_in_pool"],kind="stable",inplace=True)
            for day,rows in b.groupby("trade_date",sort=True):
                if not rows.top5_flag.any():
                    continue
                assert rows.top5_flag.sum()==5 and rows.top5_flag.iloc[:5].all()
                d=np.searchsorted(days,np.datetime64(day,"D"))
                codes=rows.ts_code.to_numpy()
                ix=np.searchsorted(symbols,codes)
                assert np.array_equal(symbols[ix],codes),day
                values=pd.Series(edges[d,ix],copy=False)
                keep=values.rank(method="average",pct=True).le(.80).to_numpy()
                w.writerows((str(day),"B1-60",c,k) for k,c in enumerate(codes[keep][:5],1))
            name=f"IS_PFT_{year}.parquet"
            p,ref=verify_annual(roster[name],year,PURE/name)
            proof.append(ref)
            data=pq.read_table(p,columns=["trade_date","ts_code","raw_score","rank_in_pool","has_model_score",
                                           "stock_guard_pass","market_regime"]).to_pandas()
            w.writerows(pft_rows(data,regimes))
            print("IS baseline",year,flush=True)
    facts["baselines"]=verified(out,sha(out))
    return facts,proof,None

def prepare_oos(lock,digest):
    lockproof=verified(lock,digest)
    policy=j(lock)
    body=dict(policy)
    canonical=body.pop("lock_sha256",None)
    derived=sha256(json.dumps(body,sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    required={"RESEARCH_ONLY":True,"FIT":0,"orders_sent":False,"production_allowed":False,
              "buy_gate_updated":False,"8873_18874_access":0,"B2_runs":0,"pit_certified":False}
    if policy.get("safety") != required:
        raise ValueError("W4_STAGE2_SAFETY_POLICY_MISMATCH_BEFORE_INPUT_ACCESS")
    assert canonical==derived and policy["status"]=="FROZEN_IS_ONLY"
    assert policy["FIT"]==0 and policy["IS_2022_plus_quote_bytes"]==policy["IS_2022_plus_parquet_footer_bytes"]==0
    assert policy["official_resid_variant"] in ("A","B")
    assert policy["controller_code_sha256"]["prepare_inputs.py"]==sha(Path(__file__))

    ints=W2/"frozen/W2_FROZEN_SIGNALS.parquet"
    proof=[verified(ints,INTENT_PIN)]
    facts={k:verified(*v) for k,v in ORIGINAL_INPUTS.items()}
    for key in ("quotes","pool"):
        lo,hi,rows=day_max(ORIGINAL_INPUTS[key][0],"trade_date")
        assert hi==OOS_END and lo>=date(2006,1,1)
        facts[key].update(min_date=str(lo),max_date=str(hi),rows=rows)

    routing=pd.read_csv(ORIGINAL_INPUTS["calendar"][0],dtype={"trade_date":str})
    regimes=dict(zip(routing.trade_date,routing.market_regime,strict=True))
    pft=j(W2/"W2_R10_CUSTODY_SOURCE_PINS.json")["pft_year_shards"]
    out=ROOT/"input_oos/baselines.csv"
    with out.open("x",newline="") as f:
        w=csv.writer(f)
        w.writerow(BASELINE_COLS)
        options=[("signal_date",">=",str(OOS_START)),("arm","==","B1-60"),("leg","==","B1")]
        t=pq.read_table(ints,columns=["signal_date","ordered_pick_codes"],filters=options)
        for row in t.to_pylist():
            w.writerows((row["signal_date"],"B1-60",c,k) for k,c in enumerate(row["ordered_pick_codes"][:5],1))
        for year in range(2022,2027):
            item=pft[str(year)]
            p=Path(item["path"])
            proof.append(verified(p,item["sha256"]))
            data=pq.read_table(p,columns=["trade_date","ts_code","raw_score","rank_in_pool","has_model_score",
                "stock_guard_pass","market_regime"],filters=[("trade_date","<=",OOS_END)]).to_pandas()
            w.writerows(pft_rows(data,regimes))
    facts["baselines"]=verified(out,sha(out))
    return facts,proof,lockproof

def main():
    if not __debug__:
        raise RuntimeError("W4_CUSTODY_REQUIRES_ASSERTIONS_ENABLED")
    parser=argparse.ArgumentParser()
    parser.add_argument("phase",choices=["is","oos"])
    parser.add_argument("--lock",type=Path)
    parser.add_argument("--lock-sha")
    args=parser.parse_args()
    target=ROOT/f"input_{args.phase}"
    target.mkdir(exist_ok=True)
    if args.phase=="is":
        prior=[verified(TOP200/"V4_DIAG_TOP200_PORTRAIT_01_20261207.zip",
                       "abb67804c39bc8cc996a512f751f795bd0640fa100a28ea223486754e09172c7")]
        # W3-R09 2026 artifacts are verified only after the Stage 1 lock.
        facts,proof,lockproof=prepare_is()
    else:
        assert args.lock and args.lock_sha and len(args.lock_sha)==64
        facts,proof,lockproof=prepare_oos(args.lock,args.lock_sha)
        prior=[verified(ARCH/"V4_PURE_PICK_AUDIT_20261207"/name,pin) for name,pin in W3.items()]
    data={k:v["path"] for k,v in facts.items()}
    data.update(files=facts,baseline_source_witness=proof,prior_source_witness=prior,stage1_lock=lockproof)
    write_json(target/"inputs.json",data)
    print(json.dumps({k:v for k,v in data.items() if k in ("quotes","pool","calendar","baselines")}),flush=True)

if __name__=="__main__":
    main()
