"""Prepare an exact sandbox, run one canary, then admit one formal pass."""
import argparse
import gzip
import json
import resource
import time

import numpy as np

import source110 as src
import market110 as market
import study110 as study
from report110 import markdown

native=src.native


def prepare():
    contract=src.conf()
    entries,*_=src.source()
    selected=[e for e in entries if e["code"] in market.CANARY_CODES]
    native.require({e["code"] for e in selected}==set(market.CANARY_CODES),"canary inventory")
    for phase,rows,output in ((False,entries,src.PROFILE),(True,selected,src.CANARY_PROFILE)):
        native.emit(output,src.profile(rows,contract,sample=phase))
    lock=native.json_bytes(src.receipt(contract))
    native.emit(src.LOCK,lock)
    print("ACT110 execution lock",native.digest(lock),flush=True)


def flags_canary():
    x=np.arange(30,dtype=float)
    d,s,b,unknown,_=study.ols(.04+1.25*x,x,np.arange(19,30))
    assert len(d)==11 and np.allclose(s,1.25) and np.max(abs(b))<1e-11 and unknown==0
    alt=market.limit("GEM",np.array([20200821,20200824])).tolist()
    assert alt==[.10,.20]
    q=dict(ret=np.array([.295,.045,-.3]),good=np.ones(3,bool))
    buy,sell,_,unclear=market.execution(q,np.full(3,.3),np.ones(3,bool))
    assert buy.tolist()==[False,True,True] and sell.tolist()==[True,True,False] and unclear.tolist()==[False,True,False]
    close=np.ones(42)*2
    Y=np.r_[np.ones(21),np.ones(21)*1.2]
    t,count=market.trend({"close":close},Y)
    assert t[19:22].tolist()==[0,1,2] and count[20]==20
    assert all(ti!=2 for ti in market.trend({"close":close},Y[::-1])[0])
    weekly=market.AdaptiveWeekly()
    sealed=market.Weekly()
    week=np.arange(160)*7+1
    vals=1.+np.sin(week)+week
    w1=np.array([weekly.advance(int(a),b) for a,b in zip(week,vals,strict=True)])
    w2=np.array([sealed.advance(int(a),b) for a,b in zip(week,vals,strict=True)])
    assert np.array_equal(w1[113:],w2[113:]) and np.any(w1[3:113])
    return ["OLS_fitted_resid_zero","ST_order_proxy_overlap","GEM_reform_edge","H2_exchange_clock",
            "closed_week_after_full_history_parity"]


def sample_original(orig,market):
    keep=set(market)
    copy0={**orig,"paired_tape":{}}
    for name,lanes in orig["paired_tape"].items():
        copy0["paired_tape"][name]={f:{"nominal_full":[r for r in lanes[f]["nominal_full"] if r[1] in keep]}
                                  for f in study.FAMILIES}
    return copy0


def sample_injection(source,date_map,orig):
    # Canaries exercise all accounts and report boards before a formal read.
    d=800
    for c,cap in (("000001.SZ",7e7),("920000.BJ",3e7)):
        v=source[c];q=v["px"]
        end=d+23
        for name,val in (("open",1.),("close",1.02),("high",1.04),("low",.99),("amplitude",.03)):
            q[name][d:end]=val
        for field in ("good","buy","sell"):
            v["limited"].get(field,q[field])[d:end]=True
        v["median_amt"][d]=cap
        v["alt_amplitude"][d]=.03
        v["age"][d]=220
        # T01 golden and F3 flag, with unchanged slots simulated.
        f=v["alt_facts"]
        f["bits"][d]=market.base.taxonomy.CHAR[0]
        v["alt_core"].append((d,c,4,4,.04))
        v["trend"][d]=2 if c=="920000.BJ" else 1
        for bp in (0,40):
            orig["paired_tape"][f"validation_{bp}"]["F3"]["nominal_full"].append([d,c,.016,.005])
    date_map[d]=.28
    return d


def evaluate(workers,sample):
    t=time.monotonic()
    guard=src.guard(sample)
    contract=src.conf()
    lock_raw=src.LOCK.read_bytes()
    locked=json.loads(lock_raw)
    native.require(locked==src.receipt(contract),"scope/code/inputs profile freeze drift")
    original=src.prior.load(src.PINS["ACT109R"])
    entries,dates,daily,_,mapping=src.source()
    native.require(original["date_index"]==dates and original["gates"]["G0"]=="PASS" and
                   original["v1"]["after"]==locked["v1"] and original["guards"]==src.prior.GUARDS
                   and original["paired_tape_columns"]["nominal"]==
                       ["D_index","ticker","net_family_return","net_all_A_return"],"ACT109R signed comparator")
    b=np.array([a["breadth"]["fraction"] if a["breadth"]["fraction"] is not None else np.nan for a in daily])
    targets=[e for e in entries if e["code"] in market.CANARY_CODES] if sample else entries
    data,physical=market.collection(targets,dates,daily,workers,sample=sample)
    if sample:
        checks=flags_canary()
        original=sample_original(original,data)
        d=sample_injection(data,b,original)
    basis={c:{**s["px"],"buy":s["limited"]["buy"],"sell":s["limited"]["sell"]} for c,s in data.items()}
    windows=study.win_ix(dates)
    bench=study.ac.benchmark(basis,list(basis),windows,(5,10,20),len(dates))
    print("ACT110 benchmark",len(bench),flush=True)
    h1=study.evaluate_h1(data,dates,b,mapping,original,windows,bench)
    print("ACT110 H1 replay",flush=True)
    h2=study.evaluate_h2(data,dates,original)
    del original
    control,risk=study.h3_pool(data,b,dates)
    h3=study.h3_controls(data,control,b,dates,windows,bench)
    print("ACT110 H2 and H3 reconciled",flush=True)
    after=native.v1(contract)
    gates=study.gates(h1,h2,h3)
    result=dict(task="ACT-110",status="WRITER_EVIDENCE_READY",required_review=src.PASS_SIGNAL,
        H1=h1,H2=h2,H3=h3,RISK02=risk,gates=gates,dates=dates,
        physical_read=physical,board_counts=src.prior.BOARD_COUNTS,universe=len(data),
        HISTORICAL_ST_PIT_STATUS=src.prior.ST,ST_filter_applied=False,guards=src.prior.GUARDS,
        v1=dict(before=locked["v1"],after=after),sources=locked["source"],
        formal_profile=guard,execution_lock_sha256=native.digest(lock_raw),
        resource=dict(workers=workers,elapsed_s=round(time.monotonic()-t,3),
                      maxrss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    encoded=native.json_bytes(result)
    zipped=gzip.compress(encoded,mtime=0)
    md=markdown(result)
    native.require(len(zipped)<=9_000_000 and len(md)<=8_000,"delivery byte ceiling")
    if sample:
        g=h1["validation"]["40"]
        assert g["BJ_n"]>0
        assert h2["validation"]["40"]["groups"]["F3_TRUE_UPTREND"]["overall"]["n"]
        assert h2["validation"]["40"]["groups"]["F3_WEAK_CHOP"]["overall"]["n"]
        assert risk["rolling_counts"]["mathematical_strict_pos_n"]==0
        native.emit(src.CANARY,native.json_bytes(dict(status="PASS",physical=physical,formal_profile=guard,
            flags=checks,paired_benchmarks=len(bench),synthetic_D=dates[d],H1_BJ=g["BJ_n"],
            H2_group_n=[h2["validation"]["40"]["groups"][k]["overall"]["n"] for k in ("F3_TRUE_UPTREND","F3_WEAK_CHOP")],
            gz_bytes=len(zipped),md_bytes=len(md))))
        print("ACT110 canary PASS",flush=True)
    else:
        native.require(after==locked["v1"] and gates["G0"]=="PASS","governance drift")
        native.emit(src.GZ,zipped)
        native.emit(src.MD,md)
        print("ACT110 exact",len(zipped),len(md),json.dumps(gates,ensure_ascii=False),flush=True)


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument("phase",choices=("freeze","canary","compute"))
    cli.add_argument("--workers",type=int,default=10)
    args=cli.parse_args()
    if args.phase=="freeze":
        prepare()
    else:
        evaluate(args.workers,args.phase=="canary")


if __name__=="__main__":
    main()
