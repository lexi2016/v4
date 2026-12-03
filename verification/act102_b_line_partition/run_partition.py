#!/usr/bin/env python3
"""ACT102 fail-closed B-line taxonomy, paired outcomes and release evidence."""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act101_f3_r2_head_purity"))
import run_study as PRE
from bound_data import LAST,file_sha
from cohort097 import assign_temperature
from family099 import F3_20,FT_FIP,K5,isolated_plans,raw_signed_pool
from retest099 import freeze_digest
from partition102 import (
    RULE_ID,RULE_VERSION,FLAGS,RAW_COLUMNS,FLAG_MEANINGS,BAR_STATUS,RETURN_STATUS,REASONS,FAMILIES,GROUPS,
    classify,collect,endpoint,flag_tuple,make_partition,no_confirm,require,
)
from metrics102 import B,SEED,WINDOWS,bootstrap,gate_result,head_overlap,numbers,signed_head,summarize
from report102 import report

OUT=HERE.parents[2]/"output"
STEM="ACT102_B_LINE_D_DAY_PARTITION_V1_20261203"
DISPATCH=OUT/"ACT102_DRIVE_DISPATCH.txt"
DISPATCH_SHA="bb40011f74f6792688e66b6cb89854ea1c13b04501b3fd160a3cbc47801ac9ae"
METHOD=HERE/"ACT102_METHOD_FREEZE.md"
METHOD_SHA="95ba4c26acfb1c4e9254e4a91f67e139e4fb8ffed9b1baf792dc945967254f64"
COMMIT="1cb59d1c10beab9ce13403f3b48b254e0bcbc87f"
PROFILE,SETUP,CANARY,CHECKPOINT="ACT102_SCOPE.sb","ACT102_PREFLIGHT.json","ACT102_CANARY.json","ACT102_COMPUTED.json"
A101=PRE.STEM+".json.gz"
ARCHIVE101=Path("/Users/lexi/Desktop/待删除文件夹")/PRE.STEM/"output"
BINDINGS={**PRE.BINDINGS,A101:(ARCHIVE101,"31cc85f7dc254a571c4f149d1979d270d41b5753ad9bb622244cbb717c5e7629",2802414)}
DRIVE={**PRE.DRIVE,A101:"11Bn9UTWyP0D1hWmRcrQqgFX6MT9dhAPb"}
CODE,RSI,BOOKS,GUARDS=PRE.CODE,PRE.RSI,PRE.BOOKS,PRE.GUARDS
ORIGINAL,P=PRE.P.OLD,PRE.P
FAMILY_NAMES=dict(F1=FT_FIP,F2=K5,F3=F3_20)
SEMANTIC_SOURCES=("act083_golden_portfolio/golden.py","act082_multi_tactic/features.py","act082_multi_tactic/rules.py",
                  "act081_is_outcome/qa.py","act093_evo/rules_evo.py","act099_family_pullback/family099.py")


def sandbox():
    base=CODE.shadow(PRE.sandbox,OUT=OUT,HERE=HERE,BINDINGS=BINDINGS)()
    quoted=" ".join("(subpath "+json.dumps(str(p),ensure_ascii=False)+")" for p in (HERE,PRE.HERE))
    return base+"\n(allow file-read-data "+quoted+")\n"


def scope():
    return CODE.shadow(PRE.scope,OUT=OUT,DISPATCH=DISPATCH,DISPATCH_SHA=DISPATCH_SHA,
                       METHOD=METHOD,METHOD_SHA=METHOD_SHA,BINDINGS=BINDINGS,GUARDS=GUARDS)()


def source_pins():
    return {name:file_sha(HERE.parent/name) for name in SEMANTIC_SOURCES}


def admit(contract):
    require(source_pins()==json.loads((OUT/"ACT102_SEMANTIC_PINS.json").read_bytes()),
            "frozen primitive source evidence changed")
    state,entries,candidates,mapping,refs,anchors,probes,sealed=CODE.shadow(
        PRE.admit,OUT=OUT,SETUP=SETUP,PROFILE=PROFILE,sandbox=sandbox,HERE=HERE)(contract)
    with gzip.open(OUT/A101,"rt",encoding="utf-8") as f:
        a101=json.load(f)
    for name,digest in a101["source_code"]["files"].items():
        require(file_sha(PRE.HERE/name)==digest,"ACT101 signed source slice changed: "+name)
    require(a101["gates"]["G0"]=="PASS" and all(a101["qa"]["G0"].values())
            and {k:a101[k] for k in GUARDS}==GUARDS
            and a101["qa"]["source"]==anchors[-1]["qa"]["source"]
            and a101["source_code"]["ACT084_frozen_signal_tape_sha256"]==sealed
            and a101["qa"]["protected_V1_before"]==a101["qa"]["protected_V1_after"],"signed ACT101 boundary mismatched")
    source,_=CODE.act092.module_refs()
    probes["ACT102_source_write_denied"]=source.sandbox_check("file-write-data",HERE)==1
    require(all(probes.values()),"ACT102 actual physical sandbox claims failed")
    return state,entries,candidates,mapping,refs,(*anchors,a101),probes,sealed


def fixtures():
    for f in FAMILIES:
        # Existing tape order T01/T02/T03/T04, evaluated independently of rank or returns.
        flags=flag_tuple((1,1,0,1),f)
        check=classify(1.,1.01,1.3,42.,3,flags)
        require(check==(0,0),"strong must win over simultaneous pull and use strict bullish body")
        require(classify(1.,1.,1.3,42.,3,flags)==(1,0),"equal C/O is not bullish")
        unknown=list(flags)
        unknown[next(j for j,c in enumerate(RAW_COLUMNS[f]) if c is not None)]=3
        require(classify(1.,1.01,1.3,42.,3,unknown)[0]==2,"applicable flag missing must fail closed")
    for f,expected in (("F1",1),("F2",1),("F3",0)):
        tape=(1,1,0,0)
        require(classify(1.,1.01,1.3,42.,3,flag_tuple(tape,f))==(expected,0),
                "raw T02 must remain non-applicable for B-only families")
    require(classify(1.,1.01,None,42.,3,(0,1,0,0))[0]==2,"VR5 invalid cannot be imputed")
    require(classify(1.,1.01,1.3,42.,3,(0,0,0,0))==(2,1<<10),"residual UNKNOWN identity")
    q={"close":np.array([10.,np.nan,9.,np.nan,10.,10.,10.1]),"good":np.array([1,0,1,0,1,1,1],bool)}
    f={"effective":np.flatnonzero(q["good"])}
    require(no_confirm(0,q,f,10.)==([2,4,5],[9.,10.,10.],1) and no_confirm(4,q,f,10.)[2]==2,
            "effective symbol follow-up close clock or right censor failed")
    q.update(open=q["close"].copy(),buy=q["good"].copy(),sell=q["good"].copy())
    f.update(one_direction=np.array([0,0,0,0,0,1,0],bool))
    require(endpoint(4,2,q,f,both_directions=True)==(4,None)
            and endpoint(4,2,q,f,both_directions=False)==(0,10.1),"F3 one-price or nominal horizon status failed")
    m1=bootstrap([[201901,4,.4,4,0.],[201902,3,.3,3,.15],[201903,2,.1,0,0.]],
                 mode="PAIRED_EQUAL_MONTH",confirm=False)
    require(m1["included_months"]==2 and m1["usable_draws"]==B
            and gate_result(m1,confirm=False)["status"]=="PASS","M1 paired month computation")
    m2=bootstrap([[201901,100,10,2,2],[201902,0,0,10,9],[201903,70,5,0,0]],
                 mode="POOLED_ROW_CLUSTER",confirm=True)
    require(m2["included_months"]==3 and m2["paired_months"]==1 and 0<m2["unusable_draws"]<B
            and gate_result(m2,confirm=True)["status"]=="PASS","M2 unpaired calendar month inclusion")
    reverse=bootstrap([[201901,10,0.,10,1.]],mode="PAIRED_EQUAL_MONTH",confirm=False)
    require(gate_result(reverse,confirm=False)["note"]=="SIGN_REVERSED_OBSERVATION","registered direction was flipped")
    missing=bootstrap([[201901,10,0.,0,0.]],mode="POOLED_ROW_CLUSTER",confirm=True)
    require(gate_result(missing,confirm=True)["note"]=="NO_ESTIMABLE_INTERVAL","empty subtype must stay undefined")
    payload=P.canonical({"R":2,"strict":True})
    blob=PRE.zip_bytes(payload)
    require(blob==PRE.zip_bytes(payload) and gzip.decompress(blob)==payload,"canonical gzip output")
    return ["D-only tri-states and bullish precedence","missing/zero semantics and residual","effective symbol three-closes/censor",
            "F3 distinct nominal one-price","paired natural months","M2 pooled months with either subtype",
            "reverse signed report, impossible cell missing and deterministic gzip"]


def canary(data):
    state,entries,candidates,_,_,anchors,probes,_=data
    tests=fixtures()
    prices,facts,acc,source=collect(state,entries,candidates,3,examples=True)
    for h in (10,20):
        for d,count in enumerate(acc[h]["paired_counts"]):
            rows=[p["close"][d+h]/p["open"][d+1] for p in prices.values()
                  if p["buy"][d+1] and p["sell"][d+h]]
            require(len(rows)==count and np.isclose(sum(rows),acc[h]["gross"][d],rtol=1e-15,atol=1e-15),
                    "native dual-horizon canary parity failed")
    for q,f in zip(prices.values(),facts.values(),strict=True):
        require(np.array_equal(np.flatnonzero(f["bar_status"]==3),f["effective"])
                and np.array_equal(q["good"],f["bar_status"]==3)
                and np.isfinite(f["J"]).any() and np.isfinite(f["vr5"]).any()
                and np.any(f["tape_flags"]<=1),"native D-only primitive or tape observation failure")
    require(source["symbols"]==4 and source["latest_record_date"]<=LAST
            and source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,"native canary cap failed")
    a97=anchors[4]
    a99,a100,a101=anchors[-3:]
    P.same(a97["all_A_benchmarks"]["10"],a99["all_A_endpoint_benchmarks"]["10"],"097/099 H10 oracle")
    P.same(a100["baseline_H20"],a101["baseline_H20"],"100/101 H20 oracle")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",actual_source=source,sandbox=probes,
                                    checks=[*tests,"4 actual native prefixes, J and VR5, H10/H20 endpoint checks"]))
    print(f"ACT102 CANARY_PASS checks={len(tests)+1}",flush=True)


def prepare_pools(candidates,px,facts,breadth,mapping,regimes,anchors):
    a99,a100,a101=anchors[-3:]
    veto,hot,_=CODE.heat_state(px,facts,mapping,len(breadth))
    original,_,_=CODE.prepared(candidates,px,facts,breadth,veto,hot)
    pools={}
    proof={}
    for f,k in (("F1",FT_FIP),("F2",K5)):
        raw,qualified=raw_signed_pool(k,original,px,facts,breadth,hot)
        p=a99["H2"]["intake_per_base"][k]
        raw_sha=freeze_digest(raw)
        q_sha=freeze_digest(qualified)
        raw_n,q_n=sum(map(len,raw)),sum(map(len,qualified))
        require(raw_sha==p["exact_original_pool_D_rank_sha256"] and raw_n==p["raw_D_count"]
                and q_sha==p["D_observable_admissible_pool_sha256"] and q_n==p["original_D_observable_qualified_count"],
                "signed original family D candidate/rank mismatch "+f)
        pools[f]=raw
        proof[f]=dict(raw_D_count=raw_n,raw_D_sha256=raw_sha,ACT099_exact=True,
                      later_amplitude_qualified_count=q_n,later_amplitude_qualified_sha256=q_sha)
    f3,_,excluded=isolated_plans(facts,px,breadth,hot,regimes)
    digest=freeze_digest(f3)
    n=sum(map(len,f3))
    require(digest==a99["H1"]["F3_fixed_horizon_controls_pool_sha256"]==a100["qa"]["F3_pool_sha256"]
            ==a101["qa"]["F3_pool_sha256"] and n==a99["H1"]["F3_eligible_triggers"]
            and excluded==a99["H1"]["F3_same_D_one_price_excluded"],"signed F3 candidate/rank mismatch")
    pools["F3"]=f3
    proof["F3"]=dict(raw_D_count=n,raw_D_sha256=digest,ACT099_100_101_exact=True,one_price_D_excluded=excluded)
    return pools,proof


def compute(data,workers):
    start=time.monotonic()
    state,entries,candidates,mapping,_,anchors,probes,sealed=data
    pre=json.loads((OUT/CANARY).read_bytes())
    require(pre["status"]=="CANARY_PASS" and pre["sandbox"]==probes,"formal canary proof missing")
    a97=anchors[4]
    a99,a100,a101=anchors[-3:]
    dates,b=state["dates"],state["breadth"]
    require(dates==a99["dates"]==a100["dates"]==a101["dates"]
            and {w:dates[dates.index(first):] for w,first in WINDOWS.items()}==a101["window_market_days"],
            "ACT102 date window changes a signed input")
    regimes,_=assign_temperature(b)
    require(regimes.tolist()==a101["regimes"] and regimes.tolist()==a100["source_regimes"],"frozen regime tags changed")
    px,facts,acc,source=collect(state,entries,candidates,workers)
    require(source==a99["qa"]["source"]==a100["qa"]["source"]==a101["qa"]["source"]
            and source["actual_prefix_bytes"]==416898976 and source["symbols"]==4451 and source["latest_record_date"]==LAST
            and source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,"formal bounded source mismatch")
    print("ACT102 protected source receipt "+json.dumps(source,sort_keys=True),flush=True)
    bm={h:RSI.old.prior.benchmark_view(dates,acc[h],h) for h in (10,20)}
    h10=P.same(bm[10],a99["all_A_endpoint_benchmarks"]["10"],"ACT099 H10")
    require(P.same(bm[10],a97["all_A_benchmarks"]["10"],"ACT097 H10")==h10,"signed H10 unreachable")
    h20=P.same(bm[20],a99["all_A_endpoint_benchmarks"]["20"],"ACT099 H20")
    require(P.same(bm[20],a100["baseline_H20"],"ACT100 H20")==h20
            and P.same(bm[20],a101["baseline_H20"],"ACT101 H20")==h20,"signed H20 unreachable")
    pools,pool_checks=prepare_pools(candidates,px,facts,b,mapping,regimes,anchors)
    print("ACT102 exact raw candidate counts "+str({k:v["raw_D_count"] for k,v in pool_checks.items()}),flush=True)
    layout=make_partition(pools,px,facts,dates,regimes)
    pool_unique={k:len({r[0] for r in records})==len(records) and
                  len(records)==pool_checks[k]["raw_D_count"] and all(
                      0<=r[3]<3 and bool(r[4])==(r[3]==2) for r in records)
                 for k,records in layout["occurrence"].items()}
    require(all(pool_unique.values()),"all-candidate partition failed complete/disjoint identity")
    tabs={w:{} for w in WINDOWS}
    head={w:{} for w in WINDOWS}
    for bp in (20,40):
        k=str(bp)
        for w in WINDOWS:
            tabs[w][k]={}
        signature=signed_head(a101,bp)
        for family in FAMILIES:
            h=20 if family=="F3" else 10
            eq=numbers(layout["occurrence"][family],layout,dates,family,bp,bm[h]["net_by_cost"][k])
            for w,first in WINDOWS.items():
                tabs[w][k][family]=summarize(eq,dates,first)
                if family=="F3":
                    head[w][k]=head_overlap(eq,layout,dates,first,signature)
            print(f"ACT102 {bp}bp {family} two-window diagnostic complete",flush=True)
    cfg={f:dict(frozen_candidate_name=FAMILY_NAMES[f],flags=dict(zip(FLAGS,RAW_COLUMNS[f],strict=True)),
                flag_order=list(FLAGS),not_applicable_boolean=False,
                signed_tape_slot_names={"0":"T01_B1_RAW","1":"T02_B1_PERFECT_STRICT","3":"T04_B2_CONFIRM"},
                pool_source="ACT099 raw_D prior to later amplitude guard" if f in ("F1","F2") else "ACT099 F3-20 original ranked isolated pool")
         for f in FAMILIES}
    z=dict(task="ACT-102",status="COMPUTED_SELF_QA_PASS",rule_id=RULE_ID,version=RULE_VERSION,**GUARDS,
           methodology=METHOD.read_text(),schema_mapping=cfg,
           code=dict(commit=COMMIT,dispatch_sha256=DISPATCH_SHA,method_sha256=METHOD_SHA,
                     files_sha256={v.name:file_sha(v) for v in HERE.glob("*.py")},
                     signed_semantic_sources_sha256=source_pins(),
                     static_L2_sha256=RSI.old.prior.PROJECTION_SHA,source_pins=state["pins"],sealed_tape_sha256=sealed),
           inputs={name:dict(sha256=h,bytes=n,file_id=DRIVE[name]) for name,(_,h,n) in BINDINGS.items()},
           trade_dates=dates,market_windows=a101["window_market_days"],pool_identity_proof=pool_checks,
           benchmarks_exact=bm,metrics=tabs,F3_K5_head_overlap=head,event_audit=layout,
           audit_codes=dict(state=GROUPS,flag=FLAG_MEANINGS,unknown_reason_bits=REASONS,raw_D_bar=BAR_STATUS,
                            endpoint_status=RETURN_STATUS,no_confirm_status=("FALSE","TRUE","RIGHT_CENSORED","D_CLOSE_UNAVAILABLE")),
           qa=dict(formal_source=source,raw_disjoint_complete=pool_unique,sandbox=probes,
                   canary_sha256=file_sha(OUT/CANARY),sandbox_profile_sha256=file_sha(OUT/PROFILE),
                   H10_exact_sha256=h10,H20_exact_sha256=h20,original_consolidated_dot_BYTES_read=0,
                   provisional_status_bytes_read=0,
                   protected_V1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"]),
           resources=dict(workers=workers,runtime=sys.executable,wall_seconds=time.monotonic()-start,
                          max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    BOOKS.write_json(OUT/CHECKPOINT,z)


def finish(contract):
    z=json.loads((OUT/CHECKPOINT).read_bytes())
    q=z["qa"]
    q["protected_V1_after"]=RSI.v1(contract)
    tests=dict(protected_V1_exact=q["protected_V1_before"]==q["protected_V1_after"],
                guarded=all(q["sandbox"].values()) and {k:z[k] for k in GUARDS}==GUARDS,
                read_hard_zero=q["formal_source"]["prohibited_2024_plus_bytes"]==q["formal_source"]["synthetic_bars"]
                 ==q["original_consolidated_dot_BYTES_read"]==q["provisional_status_bytes_read"]==0,
                exhaustive_exclusive=all(q["raw_disjoint_complete"].values()),
                exact_endpoints_and_pools=bool(q["H10_exact_sha256"] and q["H20_exact_sha256"])
                 and all(v["raw_D_count"]==z["metrics"]["main"]["40"][f]["total"] for f,v in z["pool_identity_proof"].items()))
    require(all(tests.values()) and z["status"]=="COMPUTED_SELF_QA_PASS","final research guard G0 failed")
    q["G0_conditions"]=tests
    q["package_contract"]=dict(gzip=True,max_gzip_bytes=9000000,max_MD_bytes_exclusive=8000,
                                canonical_sorted_json=True,gzip_mtime=0)
    stat={f:{m:{w:z["metrics"][w]["40"][f][m]["evaluation"]["status"] for w in WINDOWS} for m in ("M1","M2")}
          for f in FAMILIES}
    for f in FAMILIES:
        for m in ("M1","M2"):
            stat[f][m]["both_windows"]="PASS" if all(x=="PASS" for x in stat[f][m].values()) else "FAIL"
    z["gates"]=dict(G0="PASS",family=stat,nested_windows=True,registered_seed=SEED,bootstrap_samples=B)
    md=report(z).encode("utf-8")
    payload=P.canonical(z)
    blob=PRE.zip_bytes(payload)
    require(len(md)<8000 and len(blob)<=9000000,"compressed or MD output exceeds required bound")
    require(blob==PRE.zip_bytes(payload) and gzip.decompress(blob)==payload
            and json.loads(payload)["gates"]==z["gates"],"deterministic gzip/JSON gate roundtrip failed")
    with (OUT/(STEM+".json.gz")).open("xb") as f:
        f.write(blob)
    BOOKS.write_new(OUT/(STEM+".md"),md.decode("utf-8"))
    BOOKS.write_json(OUT/"ACT102_WRITER_SELF_QA.json",dict(
        signal="ACT102_WRITER_READY",gzip_bytes=len(blob),gzip_sha256=sha256(blob).hexdigest(),
        raw_JSON_bytes=len(payload),raw_JSON_sha256=sha256(payload).hexdigest(),MD_bytes=len(md),MD_sha256=sha256(md).hexdigest(),
        G0="PASS",gates=stat))
    print("ACT102_WRITER_READY",flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("phase",choices=("preflight","canary","compute","finalize"))
    parser.add_argument("--workers",type=int,default=10)
    args=parser.parse_args()
    contract=scope()
    if args.phase=="preflight":
        before=RSI.v1(contract)
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=before,profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif args.phase=="canary":
        canary(admit(contract))
    elif args.phase=="compute":
        require(1<=args.workers<=14,"bounded concurrency exceeded")
        compute(admit(contract),args.workers)
    else:
        finish(contract)


if __name__=="__main__":
    main()
