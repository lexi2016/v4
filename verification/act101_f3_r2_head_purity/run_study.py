#!/usr/bin/env python3
"""ACT101 bounded F3 capacity replay and deterministic audited delivery."""
import argparse
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act100_f3_r5_adaptation"))
import run_regime as P
from bound_data import LAST, file_sha
from evaluate099 import account_pairs, account_summary
from evaluation import account_window
from family099 import F3_20, LEGACY, isolated_plans
from cohort097 import assign_temperature
from portfolio import pearson
from retest099 import freeze_digest
import ledger100 as L
from ledger101 import ARMS, ALL, BASE, EX10, EX5, annual_flat, capital, cohort_summary, contrasts, opportunities, run
from report101 import gates, report

OUT=HERE.parents[2]/"output"
STEM="ACT101_F3_R2_REGIME_AND_HEAD_PURITY_20261203"
DISPATCH=OUT/"ACT101_DRIVE_DISPATCH.txt"
DISPATCH_SHA="f1a51511befe3a779bdea6fb1fc2f32a8e1b0b3de1e5834d794737d170ce99b2"
METHOD=HERE/"ACT101_METHOD_FREEZE.md"
METHOD_SHA="2c1d17aceea873bbd76c1a3e67ba82067ef22789fcf9c73740fc5bc4ba2612a0"
BASE_COMMIT="edc266778b144134290fb30745ade6746105d9a3"
ARCHIVE100=Path("/Users/lexi/Desktop/待删除文件夹")/P.STEM/"output"
A100=P.STEM+".json"
MD100=P.STEM+".md"
BINDINGS={**P.BINDINGS,A100:(ARCHIVE100,"bc3a1a523387363ce1e3ad78798ba41bfeb4b42e2b3cc032f2314b4aa68f7b0c",12577629),
          MD100:(ARCHIVE100,"873906a25c9cff276e399ca6e3f6fad7a0416cc55a0877e338188a8b57c687a8",4137)}
DRIVE={**P.DRIVE,A100:"1zLe_OJxEbKL1YEcGXAH4uLIHta7OcMx8",MD100:"1OVfViBcHxlwGs4XQL5GDH7JkedzPEpFa"}
PROFILE,SETUP,CANARY,CHECKPOINT="ACT101_SCOPE.sb","ACT101_PREFLIGHT.json","ACT101_CANARY.json","ACT101_COMPUTED.json"
CODE,RSI,BOOKS,WINDOWS,GUARDS=P.CODE,P.RSI,P.BOOKS,P.WINDOWS,P.GUARDS
H20=20


def sandbox():
    base=CODE.shadow(P.sandbox,OUT=OUT,HERE=HERE,BINDINGS=BINDINGS)()
    quoted=" ".join("(subpath "+json.dumps(str(p),ensure_ascii=False)+")" for p in (HERE,P.HERE))
    return base+"\n(allow file-read-data "+quoted+")\n"


def scope():
    return CODE.shadow(P.scope,OUT=OUT,DISPATCH=DISPATCH,DISPATCH_SHA=DISPATCH_SHA,
                       METHOD=METHOD,METHOD_SHA=METHOD_SHA,BINDINGS=BINDINGS,GUARDS=GUARDS)()


def admit(contract):
    state,entries,candidates,mapping,refs,anchors,probes,sealed=CODE.shadow(
        P.admit,OUT=OUT,SETUP=SETUP,PROFILE=PROFILE,sandbox=sandbox,HERE=HERE)(contract)
    signed100=json.loads((OUT/A100).read_bytes())
    for name,digest in signed100["source_code"]["code_sha256"].items():
        L.require(file_sha(P.HERE/name)==digest,"signed ACT100 source altered: "+name)
    L.require(signed100["gates"]["G0"]=="PASS" and {k:signed100[k] for k in GUARDS}==GUARDS
              and signed100["qa"]["source"]==anchors[-1]["qa"]["source"]
              and signed100["source_code"]["ACT084_frozen_signal_tape_sha256"]==sealed
              and signed100["qa"]["protected_v1_before"]==signed100["qa"]["protected_v1_after"],
              "signed ACT100 provenance/guards mismatch")
    source,_=CODE.act092.module_refs()
    probes["ACT101_source_write_denied"]=source.sandbox_check("file-write-data",HERE)==1
    L.require(all(probes.values()),"ACT101 sandbox denial probes failed")
    return state,entries,candidates,mapping,refs,(*anchors,signed100),probes,sealed


def zip_bytes(raw):
    out=BytesIO()
    with gzip.GzipFile(fileobj=out,mode="wb",filename="",mtime=0,compresslevel=9) as f:
        f.write(raw)
    return out.getvalue()


def fixtures():
    from report101 import FAMILIES
    from ledger101 import capacities
    day=list(range(20200101,20200130))
    n=len(day)
    regs=np.array([3,2,3]+[5]*(n-3))
    b=np.zeros(n)
    names=[f"T{k}" for k in range(9)]
    px={}; facts={}; mapping={}
    for i,c in enumerate(names):
        close=np.linspace(10.,11.,n)
        good=np.ones(n,dtype=bool)
        px[c]=dict(open=np.full(n,10.),close=close,good=good,buy=good.copy(),
                   sell=good.copy(),one_price_up=np.zeros(n,dtype=bool))
        facts[c]={"one_direction":np.zeros(n,dtype=bool)}
        mapping[c]=str(i//2)
    facts[names[7]]["one_direction"][2]=True
    pool=[[(d,c,1,float(i)) for i,c in enumerate(codes)] for d,codes in
          enumerate([names[:6],names[5:],names[5:]]+[[]]*(n-3))]
    for arm,caps in zip(ARMS,([10,10,10],[10,0,10],[5,5,5],[5,0,5]),strict=True):
        L.require(capacities(arm,regs)[:3].tolist()==caps,"native-fee cap interpretation drift")
    for arm in (EX10,EX5):
        book,trace,tap,caps=run(40,day,b,regs,pool,px,mapping,facts,arm)
        held=trace["approvals"][1]
        L.require(held[1]==0 and len(held[2])==(6 if arm==EX10 else 5) and held[3]==[],
                  "K0 suppressed existing carry or permitted new approval")
        rejects=opportunities(40,day,regs,pool,px,mapping,facts,[0.]*n,trace,caps,arm)
        l=rejects["R2_BLOCKED"]
        L.require(len(l)==4 and any(q["status"]=="D1_BOTH_DIRECTION_ONE_PRICE" for q in l)
                  and all(x[0]!=1 for x in book["fills"]),"R2 census or no-new-open failed")
        L.require(bool(rejects["R3R5_CAP5_BLOCKED"])==(arm==EX5),"capacity-only cohort shape failed")
        trades,daily=L.valuations(40,day,regs,px,book,tap,[0.]*n)
        L.require(all(t["R"]!=2 for t in trades),"posture labeled a fill using contemporary R")
        cap=capital(book,daily,day,day[0],.1)
        L.require(abs(cap["AvgCashIdleRatio"]+cap["AvgInvestedRatio"]-1.)<1e-14
                  and daily[1]["R"]["3"]["end_count"]==len(held[2]),"exposure denominator/carry failed")
    expected={"x":[[1,2],False],"y":"q"}
    P.same({"y":"q","x":[(1,2),False]},expected,"serialized key order")
    for bad in ({"x":[[2,1],False],"y":"q"},{"x":[[1,2],0],"y":"q"},{"x":[[1,2],False]}):
        try:
            P.same(bad,expected,"expected negative")
        except ValueError:
            continue
        raise ValueError("signed canonical comparator accepted a semantic mismatch")
    gate_row=dict(MaxDD=.2,Calmar=1.1,account_CAGR=.8*.20,paired_excess=.03,trade_mean_excess=.02,
                  ES05_nominal_trade=-.17,capital={"CAGR_per_marked_capital":.35})
    base=dict(gate_row,Calmar=1.,account_CAGR=.20,paired_excess=.02,trade_mean_excess=.025,
              ES05_nominal_trade=-.18)
    w={"40":{BASE:base,ALL:base,EX10:gate_row,EX5:gate_row}}
    c={"40":{a:{t:dict(value=.699,n=200) for t in FAMILIES} for a in (EX10,EX5)}}
    ws={k:w for k in WINDOWS}
    cs={k:c for k in WINDOWS}
    g=gates(ws,cs)
    L.require(g["G-101A"]["status"]==g["G-101B"]["status"]=="PASS"
              and g["trade_weighted_sensitivity"]["G-101A"]["status"]=="FAIL","A/B exact weighting/equality edge")
    c["40"][EX10][FAMILIES[0]]["value"]=.70
    L.require(gates(ws,cs)["G-101A"]["status"]=="FAIL","A correlation threshold should be strict")
    raw=P.canonical(expected)
    packed=zip_bytes(raw)
    L.require(packed==zip_bytes(raw) and gzip.decompress(packed)==raw,"deterministic gzip failed")
    return ["four numeric status/cap policies", "R2 zero approval plus 5 and 6 carried positions",
            "R2 all-candidate census, opposite-side one-price and cap-only R3/R5 cohort",
            "R-origin marks and invested/idle money identity", "canonical content equality only",
            "gate strictness and metric-weight divergences", "deterministic gzip roundtrip"]


def canary(data):
    state,entries,candidates,_,_,anchors,probes,_=data
    checks=fixtures()
    px,_,acc,source=P.collect(state,entries,candidates,3,examples=True)
    for d,count in enumerate(acc[H20]["paired_counts"]):
        z=[q["close"][d+H20]/q["open"][d+1] for q in px.values()
           if q["buy"][d+1] and q["sell"][d+H20]]
        L.require(len(z)==count and np.isclose(sum(z),acc[H20]["gross"][d],rtol=1e-15,atol=1e-15),
                  "native H20 endpoint fixture changed")
    L.require(source["symbols"]==4 and source["latest_record_date"]<=LAST and
              source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,"native canary bounds failed")
    digest=P.same(anchors[-2]["all_A_endpoint_benchmarks"]["20"],anchors[-1]["baseline_H20"],"099/100 H20 signed")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",checks=[*checks,"native bounded H20 and two signed H20 objects"],
                                    actual_source=source,sandbox=probes,H20_sha256=digest))
    print(f"ACT101 CANARY_PASS checks={len(checks)+1}",flush=True)


def compute(data,workers):
    started=time.monotonic()
    state,entries,candidates,mapping,refs,anchors,probes,sealed=data
    a99,a100=anchors[-2:]
    ok=json.loads((OUT/CANARY).read_bytes())
    L.require(ok["status"]=="CANARY_PASS" and ok["sandbox"]==probes and ok["actual_source"]["symbols"]==4,
              "ACT101 actual native canary not established")
    dates,b=state["dates"],state["breadth"]
    regimes,_=assign_temperature(b)
    L.require(dates==a100["dates"]==a99["dates"] and regimes.tolist()==a100["source_regimes"]
              and {w:dates[dates.index(first):] for w,first in WINDOWS.items()}==a100["window_market_days"],
              "ACT101 signed calendars or status dates changed")
    px,facts,acc,source=P.collect(state,entries,candidates,workers)
    L.require(source==a100["qa"]["source"]==a99["qa"]["source"] and source["actual_prefix_bytes"]==416898976
              and source["symbols"]==4451 and source["latest_record_date"]==LAST
              and source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,"actual source boundary mismatch")
    print("ACT101 protected source receipt "+json.dumps(source,sort_keys=True),flush=True)
    market=RSI.old.prior.benchmark_view(dates,acc[H20],H20)
    digest=P.same(market,a100["baseline_H20"],"ACT100 full H20")
    L.require(P.same(market,a99["all_A_endpoint_benchmarks"]["20"],"ACT099 full H20")==digest,
              "signed H20 comparators differ")
    _,promoted,_=CODE.heat_state(px,facts,mapping,len(dates))
    pool,_,blocked=isolated_plans(facts,px,b,promoted,regimes)
    pool_digest=freeze_digest(pool)
    L.require(pool_digest==a100["qa"]["F3_pool_sha256"]==a99["H1"]["F3_fixed_horizon_controls_pool_sha256"]
              and blocked==a99["H1"]["F3_same_D_one_price_excluded"],"F3 ranked source pool changed")
    windows={w:{} for w in WINDOWS}
    correlations={w:{} for w in WINDOWS}
    sleeves={w:{} for w in WINDOWS}
    contrast={w:{} for w in WINDOWS}
    audits={}; exact={}; attribution={}
    for bp in LEGACY.COSTS:
        k=str(bp)
        bench=market["net_by_cost"][k]
        audit={}; exact[k]={}; attribution[k]={}; audits[k]=audit
        family_nav=a100["signed_F1_F2_daily_NAV"][k]
        P.same(family_nav,a99["signed_F1_F2_daily_NAV"][k],k+"bp static F1/F2 series")
        for w in WINDOWS:
            windows[w][k]={}
            correlations[w][k]={}
            sleeves[w][k]={}
        for arm in ARMS:
            book,t,observed,caps=run(bp,dates,b,regimes,pool,px,mapping,facts,arm)
            paired=account_pairs(book,{"20":market},bp)
            cash=P.OLD.audit_account(book,t,paired,dates)
            origin,by_date=L.valuations(bp,dates,regimes,px,book,observed,bench)
            if arm in (EX10,EX5):
                L.require(all(row["R"]!=2 for row in origin),"EX account contains a prohibited R2 opening")
            r2022=L.attribution(dates,by_date,{n:p for n,p in L.PERIODS.items() if n.startswith("drawdown")})
            attrib=next(iter(r2022.values()))
            attribution[k][arm]=attrib
            if arm in (BASE,ALL):
                signed=a100["account_audits"][k][arm]
                golden=dict(signed_format_cash=cash,origin_trade_ledger=origin,daily_mark_attribution=by_date,
                            cap_brake_audit=L.rejection_audit(bp,dates,regimes,pool,mapping,px,facts,bench,cash,caps==5),
                            max_day_CNY_recon_error=max(abs(v["CNY_residual"]) for v in by_date))
                exact[k][arm]={"ACT100_full_audit_sha256":P.same(golden,signed,k+"bp "+arm+" ACT100 full account"),
                               "ACT100_attribution_sha256":P.same(attrib,
                                  a100["attribution_ranges"][k][arm]["drawdown_20220119_20221031"],
                                  k+"bp "+arm+" ACT100 attribution")}
                if arm==BASE:
                    exact[k][arm]["ACT099_account_sha256"]=P.same(cash,a99["account_traces"][k][F3_20],
                                                                 k+"bp ACT099 full K10")
            counter=opportunities(bp,dates,regimes,pool,px,mapping,facts,bench,cash,caps,arm)
            audit[arm]=dict(cash=cash,cap_by_D=caps.tolist(),origin_trade_ledger=origin,
                            daily_mark_attribution=by_date,opportunities=counter,
                            max_daily_reconcile_CNY=max(abs(v["CNY_residual"]) for v in by_date))
            for w,first in WINDOWS.items():
                i=dates.index(first)
                row=account_summary(book,paired,dates,first)
                row["annual_acquisition_funnel"]=P.OLD.pure_annual_intake(pool,cash,dates,first)
                row["origin_R_metrics"]=L.sliced(origin,dates,first)
                if arm in (BASE,ALL):
                    prev=a100["windows"][w][k][arm]
                    retained=dict(row,
                                  cap_brake_counterfactual=L.sliced(golden["cap_brake_audit"]["cap_brake"],
                                                                  dates,first,rejected=True),
                                  max_observed_close_invested_NAV_fraction=max(
                                      sum(r["end_value"] for r in x["R"].values())/x["NAV_after"] for x in by_date[i:]))
                    exact[k][arm]["ACT100_"+w+"_metrics_sha256"]=P.same(retained,prev,k+"bp "+arm+" "+w+" ACT100 metrics")
                    if arm==BASE:
                        original={key:value for key,value in row.items() if key!="origin_R_metrics"}
                        exact[k][arm]["ACT099_"+w+"_metrics_sha256"]=P.same(original,a99["windows"][w][k][F3_20],
                                                                           k+"bp "+w+" K10 ACT099")
                row["ES05_nominal_trade"]=row["origin_R_metrics"]["window"]["all"]["ES05_nominal_trade"]
                row["capital"]=capital(book,by_date,dates,first,row["account_CAGR"])
                row["annual_accounts"]=annual_flat(book,paired,dates,first)
                row["opportunity_cohorts"]=cohort_summary(counter,dates,first)
                windows[w][k][arm]=row
                correlations[w][k][arm]={c:pearson(book,P.series(values),i) for c,values in family_nav.items()}
                if arm in (EX10,EX5):
                    nav=P.series([LEGACY.INITIAL*(sum(v/LEGACY.INITIAL for v in marks)/3.)
                                  for marks in zip(cash["daily_nav"],*family_nav.values(),strict=True)])
                    sleeves[w][k][arm]=account_window(nav,dates,i,len(dates)-1)
                    if w=="main":
                        audit[arm]["static_equal_thirds_NAV"]=[v[0] for v in nav["daily"]]
            print(f"ACT101 {bp}bp {arm}, fills {len(origin)}",flush=True)
        for w in WINDOWS:
            contrast[w][k]=contrasts(windows[w][k])
        L.require(P.actual_peak(dates, audit[BASE]["cash"]["daily_nav"])==
                  tuple(a100["qa"]["K10_actual_maxDD_pivots"][k]),"signed K10 max drawdown pivot changed")
    z=dict(task="ACT-101",status="COMPUTED_SELF_QA_PASS",**GUARDS,
           source_code=dict(commit=BASE_COMMIT,method_sha256=METHOD_SHA,dispatch_sha256=DISPATCH_SHA,
                            files={p.name:file_sha(p) for p in HERE.glob("*.py")},
                            static_projection_sha256=RSI.old.prior.PROJECTION_SHA,
                            ACT084_frozen_signal_tape_sha256=sealed,state_pins=state["pins"]),
           upstream_pins={n:dict(sha256=h,bytes=size,drive_file_id=DRIVE[n]) for n,(_,h,size) in BINDINGS.items()},
           method=METHOD.read_text(),dates=dates,window_market_days=a100["window_market_days"],regimes=regimes.tolist(),
           baseline_H20=market,signed_F1_F2_daily_NAV=a100["signed_F1_F2_daily_NAV"],
           orthogonality=correlations,static_equal_initial_thirds=sleeves,
           windows=windows,factorial_contrasts=contrast,attribution_2022=attribution,account_audits=audits,
           qa=dict(source=source,H20_EXACT_EQUAL_sha256=digest,exact_replays=exact,F3_pool_sha256=pool_digest,
                   canary_sha256=file_sha(OUT/CANARY),profile_sha256=file_sha(OUT/PROFILE),sandbox_probes=probes,
                   protected_V1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"],
                   original_consolidated_dot_BYTES_read=0,provisional_status_bytes_read=0),
           resources=dict(workers=workers,elapsed_s=time.monotonic()-started,runtime=sys.executable,
                          maximum_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    BOOKS.write_json(OUT/CHECKPOINT,z)
    print("ACT101 exact rebuild and research diagnostics completed",flush=True)


def finish(contract):
    z=json.loads((OUT/CHECKPOINT).read_bytes())
    q=z["qa"]
    q["protected_V1_after"]=RSI.v1(contract)
    q["G0"]={"V1_exact":q["protected_V1_before"]==q["protected_V1_after"],
             "protected_bytes_zero":q["source"]["prohibited_2024_plus_bytes"]==q["source"]["synthetic_bars"]
               ==q["original_consolidated_dot_BYTES_read"]==q["provisional_status_bytes_read"]==0,
             "research_flags":{k:z[k] for k in GUARDS}==GUARDS,
             "guarded_scope":all(q["sandbox_probes"].values()),
             "signed_two_windows_and_costs":set(q["exact_replays"])=={"20","40"}
                  and all(len(x[BASE])==7 and len(x[ALL])==4 for x in q["exact_replays"].values())}
    L.require(all(q["G0"].values()) and z["status"]=="COMPUTED_SELF_QA_PASS","final ACT101 G0 boundary gate failed")
    z["gates"]=dict(G0="PASS",**gates(z["windows"],z["orthogonality"]))
    md=report(z)
    raw=P.canonical(z)
    blob=zip_bytes(raw)
    L.require(len(md.encode("utf-8"))<8000 and len(blob)<=9000000,"ACT101 deliverable size exceeds registered bound")
    L.require(blob==zip_bytes(raw) and gzip.decompress(blob)==raw
              and json.loads(raw)["gates"]==z["gates"],"ACT101 deterministic gzip or gate roundtrip failed")
    with (OUT/(STEM+".json.gz")).open("xb") as f:
        f.write(blob)
    BOOKS.write_new(OUT/(STEM+".md"),md)
    BOOKS.write_json(OUT/"ACT101_WRITER_SELF_QA.json",dict(
        signal="ACT101_WRITER_READY",shape="single bounded prefix pass and full ledger gates",
        gzip_sha256=sha256(blob).hexdigest(),gzip_bytes=len(blob),raw_json_sha256=sha256(raw).hexdigest(),raw_json_bytes=len(raw),
        MD_sha256=sha256(md.encode()).hexdigest(),MD_bytes=len(md.encode()),
        G0="PASS",G_A=z["gates"]["G-101A"]["status"],G_B=z["gates"]["G-101B"]["status"]))
    print("ACT101_WRITER_READY",flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("phase",choices=("preflight","canary","compute","finalize"))
    parser.add_argument("--workers",type=int,default=10)
    args=parser.parse_args()
    contract=scope()
    if args.phase=="preflight":
        first=RSI.v1(contract)
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=first,profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif args.phase=="finalize":
        finish(contract)
    elif args.phase=="canary":
        canary(admit(contract))
    else:
        L.require(1<=args.workers<=14,"bounded job worker limit exceeded")
        compute(admit(contract),args.workers)


if __name__=="__main__":
    main()
