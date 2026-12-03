#!/usr/bin/env python3
"""ACT103 signed identity, fixed-budget attribution and 1000 matched placebo paths."""
import argparse
from hashlib import sha256
import gzip
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act102_b_line_partition"))
import run_partition as OLD
from account103 import NAMES,VARIANTS,KEEP,NON,MISSING,PATHS,SEED,Tap,context,daily_ret,funnel,mask_original,paths_ready
from account103 import placebo_bank,placebo_draw,simulate,status
from bound_data import LAST,file_sha
from cohort097 import assign_temperature
from family099 import FT_FIP, K5, LEGACY, raw_signed_pool
from partition102 import require
from stats103 import ORDER,WINDOWS,bootstrap,cash_metrics,get_gates,taxonomy
from retest099 import freeze_digest
from report103 import report

OUT=HERE.parents[2]/"output"
STEM="ACT103_FROZEN_FLAG_COVERAGE_SUBSET_20261203"
DISPATCH=OUT/"ACT103_DRIVE_DISPATCH.txt"
DISPATCH_SHA="fc42a4a0c93f88eecc469bee48be8edfad9ba6ee8f5840038bf64ca53155690e"
METHOD=HERE/"ACT103_METHOD_FREEZE.md"
METHOD_SHA="c48638a652fdb70825de357fe3fb9ac85467aab5dbd2bd291f2ebab6dfca35d3"
COMMIT="4b0f9ce52ef58a1f28da82e663521aa153e804cd"
PROFILE,SETUP,CANARY,IDENTITY,CHECKPOINT="ACT103_SCOPE.sb","ACT103_PREFLIGHT.json","ACT103_CANARY.json","ACT103_G1.json","ACT103_COMPUTED.json"
A102=OLD.STEM+".json.gz"
ARCH102=Path("/Users/lexi/Desktop/待删除文件夹")/OLD.STEM/"output"
BINDINGS={**OLD.BINDINGS,A102:(ARCH102,"3430bb012256209a7edb6a08134de7909109cb430b73319c7d231213f61d375c",5966444)}
DRIVE={**OLD.DRIVE,A102:"1poxiWIQEQch7z7JtyMPSq6v3KmuXbrTY"}
CODE,RSI,BOOKS,GUARDS=OLD.CODE,OLD.RSI,OLD.BOOKS,OLD.GUARDS
PRE,P=OLD.PRE,OLD.P
CYCLE=P.OLD.prior
collect=CODE.shadow(P.OLD.collect,HORIZONS=(10,))
ANCHOR_COUNTS={"F1":(37470,10421,19),"F2":(38465,9875,16)}


def sandbox():
    base=CODE.shadow(OLD.sandbox,OUT=OUT,HERE=HERE,BINDINGS=BINDINGS)()
    paths=" ".join("(subpath "+json.dumps(str(p),ensure_ascii=False)+")" for p in (HERE,OLD.HERE))
    return base+"\n(allow file-read-data "+paths+")\n"


def scope():
    return CODE.shadow(OLD.scope,OUT=OUT,DISPATCH=DISPATCH,DISPATCH_SHA=DISPATCH_SHA, METHOD=METHOD,
                       METHOD_SHA=METHOD_SHA,BINDINGS=BINDINGS,GUARDS=GUARDS)()


def admit(contract):
    binder=CODE.shadow(PRE.admit,OUT=OUT,SETUP=SETUP,PROFILE=PROFILE,sandbox=sandbox,HERE=HERE)
    state,entries,candidates,mapping,refs,anchors,probes,sealed=binder(contract)
    with gzip.open(OUT/A102,"rt",encoding="utf-8") as f:
        a102=json.load(f)
    require(a102["gates"]["G0"]=="PASS" and all(a102["qa"]["G0_conditions"].values())
            and {k:a102[k] for k in GUARDS}==GUARDS and a102["qa"]["formal_source"]==anchors[-1]["qa"]["source"]
            and a102["code"]["sealed_tape_sha256"]==sealed,"signed ACT102 identity/guard mismatch")
    for n,h in a102["code"]["files_sha256"].items():
        require(file_sha(OLD.HERE/n)==h,"ACT102 frozen reader changed "+n)
    for n,h in a102["code"]["signed_semantic_sources_sha256"].items():
        require(file_sha(HERE.parent/n)==h,"immutable flag source changed "+n)
    source,_=CODE.act092.module_refs()
    probes["ACT103_source_write_denied"]=source.sandbox_check("file-write-data",HERE)==1
    require(all(probes.values()),"ACT103 actual scope closure failed")
    return state,entries,candidates,mapping,refs,(*anchors,a102),probes,sealed


def lock_membership(a102,f,raw,fee):
    layout=a102["event_audit"]
    day=a102["trade_dates"]
    events=layout["events"]
    names=layout["tickers"]
    signed=layout["occurrence"][f]
    labels=[[] for _ in day]
    returns={}
    audits=[]
    all_rows=[(d,r,c,m) for d,rs in enumerate(raw) for r,(_,c,m,_) in enumerate(rs,1)]
    require(len(signed)==len(all_rows),"ACT102/103 original pool candidate count mismatch")
    nh,keep,nonbull,component_missing=0,0,0,0
    for (ei,rank,mask,old_subtype,_),(d,r,c,m) in zip(signed,all_rows,strict=True):
        event=events[ei]
        require(event[0]==d and names[event[1]]==c and rank==r and mask==m,
                "ACT102/103 exact ranked original member mismatch")
        x,y=event[8][0],event[8][3]
        current=status((x,y))
        labels[d].append(current)
        keep+=int(current==KEEP)
        component_missing+=int(x>=2 or y>=2)
        nonbull+=int(y==1 and old_subtype==2 and event[3] is not None and event[4] is not None and event[4]<=event[3])
        if event[13]==0:
            net=float(LEGACY.net_ratio(event[14]/event[12],LEGACY.COSTS[fee]))
            bench=a102["benchmarks_exact"]["10"]["net_by_cost"][str(fee)][d]
            require(np.isfinite(net) and np.isfinite(bench),"signed maturity lacks finite pair")
            returns[d,c]=net-bench
            nh+=1
        audits.append([d,r,c,x,y,current,event[13]])
    require((len(all_rows),keep,nonbull)==ANCHOR_COUNTS[f],"raw/KEEP/nonbull-B2 frozen anchor changed "+f)
    require(sum(map(len,labels))==len(all_rows),"flag-alignment total failed")
    missing=sum(x==MISSING for arr in labels for x in arr)
    return labels,returns,audits,dict(original_count=len(all_rows),keep_count=keep,nonKEEP_count=len(all_rows)-keep-missing,
                                      MISSING_count=missing,any_flag_missing_count=component_missing,nominal_pairs=nh,
                                      old_unknown_nonbull_B2_count=nonbull,membership_sha256=freeze_digest(audits))


def prepare(state,px,facts,mapping,candidates):
    b=state["breadth"]
    veto,hot,_=CODE.heat_state(px,facts,mapping,len(b))
    originals,_,_=CODE.prepared(candidates,px,facts,b,veto,hot)
    raw={}; qualified={}
    for f in NAMES:
        raw[f],qualified[f]=raw_signed_pool(VARIANTS[f],originals,px,facts,b,hot)
    return originals,hot,raw,qualified


def checks():
    require(status((0,0))==NON and status((1,2))==KEEP and status((3,1))==KEEP and status((0,2))==MISSING
            and status((2,3))==MISSING,"TRUE/UNKNOWN precedence")
    day=list(range(20190102,20190186))
    px={}; names=["X","Y","Z"]
    for i,c in enumerate(names):
        n=len(day)
        good=np.ones(n,bool)
        px[c]=dict(open=np.full(n,10.),close=np.linspace(10.+i,11.+i,n),buy=good,sell=good,good=good,
                   amplitude=np.full(n,.04),one_price_up=np.zeros(n,bool))
    mapping={"X":"a","Y":"b","Z":"c"}
    raw=[[(0,c,1,float(i)) for i,c in enumerate(names)]]+[[] for _ in day[1:]]
    flags=[[KEEP,NON,NON]]+[[] for _ in day[1:]]
    ctx=context("F1",raw,day,np.zeros(len(day)),px,mapping)
    t=Tap(len(day))
    book,_=simulate(ctx,raw,40,t)
    mask=mask_original(40,day,px,book,t,{(0,"X"):KEEP,(0,"Y"):NON,(0,"Z"):NON})
    mk,non,mi=mask["daily"][1][-2]
    require(non>mk>0. and mi==0. and mask["daily"][1][7]==[1,2,0],"M marked inventory label-order fixture")
    require(len(mask["trade_lots"])==3 and abs(mask["daily"][11][1]-mask["daily"][11][2])>0.
            and all(abs(x[6])<1e-5 for x in mask["daily"]),"M masked budget or conservation")
    boxes,manifest=paths_ready(raw,flags,np.full(len(day),2),day)
    trial,digest,seed=placebo_draw(boxes,0,2)
    replay,digest_again,seed_again=placebo_draw(boxes,0,2)
    require(trial==replay and digest==digest_again and seed==seed_again and len(trial[0])==1
            and not manifest[0][-1],"raw stratum count/order/RNG fixture")
    p,meta,samples=placebo_bank({"F1":ctx},{"F1":boxes},1,2,paths=3)
    require(len(meta["F1"])==3 and len(samples["F1"])==3 and np.isfinite(p["F1"][40]).all(),"same scoped fork and fee paths failed")
    c=[[None]+[.1]*(len(day)-1),[-.01]*len(day),[.01]*len(day),[.01]*len(day)]
    r=bootstrap(c,day)
    require(r["terms"][ORDER[0]]["passed"] and r["terms"][ORDER[1]]["decisive_reverse"]
            and r["blocks_per_draw"]==2,"common block window, missing mask or reverse edge")
    return ["TRUE priority; missing flag not negative","M original budgets, lot contribution and CNY conservation",
            "raw before-eligibility stratum preserved","bounded two-fee fork and RNG","common date block/mask/reversal"]


def canary(data):
    state,entries,candidates,mapping,_,anchors,probes,_=data
    fixtures=checks()
    # Only the four declared prefixes. Exact parent vs ordinal engine on their shared restricted pool.
    px,facts,acc,r=collect(state,entries,candidates,3,examples=True)
    for d,n in enumerate(acc[10]["paired_counts"]):
        value=[q["close"][d+10]/q["open"][d+1] for q in px.values() if q["buy"][d+1] and q["sell"][d+10]]
        require(len(value)==n and np.isclose(sum(value),acc[10]["gross"][d],rtol=1e-15,atol=1e-15),"canary executable H10")
    small=[[r for r in records if r[1] in px] for records in candidates]
    original,hot,raw,_=prepare(state,px,facts,mapping,small)
    for f in NAMES:
        ctx=context(f,raw[f],state["dates"],state["breadth"],px,mapping)
        for bp in (20,40):
            old,_,_=CYCLE.simulate_fixed(VARIANTS[f],bp,state["dates"],state["breadth"],original,px,facts,mapping,hot)
            fast,_=simulate(ctx,raw[f],bp)
            P.same(fast,old,f"{f}/{bp} representative exact ordinal engine")
    require(r["symbols"]==4 and r["latest_record_date"]<=LAST and r["prohibited_2024_plus_bytes"]==r["synthetic_bars"]==0,
            "canary future protection failed")
    BOOKS.write_json(OUT/CANARY,dict(status="CANARY_PASS",actual_source=r,sandbox=probes,
                                    checks=[*fixtures,"both signed formula kernels on actual four-prefix canary and H10"]))
    print(f"ACT103 CANARY_PASS {len(fixtures)+1}",flush=True)


def proof_trace(trace,dates):
    return [[dates[d],held,list(picked.items())] for d,(held,picked) in trace.items() if held or picked]


def stages(raw,book,trace,flags,ctx,first):
    i=ctx["dates"].index(first)
    dcts={
        "raw":((d,c) for d,rs in enumerate(raw[i:],i) for _,c,_,_ in rs),
        "D_eligible":((d,c) for d,rs in enumerate(raw[i:],i) for _,c,_,_ in rs
                      if ctx["prices"][c]["amplitude"][d]>=LEGACY.MIN_AMPLITUDE),
        "approved":((d,c) for d,(_,chosen) in trace.items() if d>=i for c in chosen),
        "filled":((d,c) for d,c,_ in book["fills"] if d>=i),
        "mature_pair":((d,c) for d,pairs in enumerate(book["nominal"][i:],i) for c,_ in pairs),
    }
    out={}
    for k,e in dcts.items():
        total=[0,0,0]
        for d,c in e:
            total[flags[d,c]]+=1
        out[k]=dict(KEEP=total[KEEP],nonKEEP=total[NON],MISSING=total[MISSING],all=sum(total))
    require(all(out[a][q]>=out[b][q] for a,b in zip(list(out)[:-1],list(out)[1:])
                for q in ("KEEP","nonKEEP","MISSING","all")),"funnel event attrition not monotone")
    return out


def exact_occurrence_endpoints(a102,f,px):
    lay=a102["event_audit"]
    count=0
    for ei,*_ in lay["occurrence"][f]:
        row=lay["events"][ei]
        d=row[0]
        q=px[lay["tickers"][row[1]]]
        n=len(q["open"])
        if d+1>=n:
            s=1
        elif d+10>=n:
            s=2
        elif not q["buy"][d+1]:
            s=3
        elif not q["sell"][d+10]:
            s=5
        else:
            s=0
        require(s==row[13] and (s!=0 or (q["close"][d+10]==row[14] and q["open"][d+1]==row[12])),
                "ACT102 actual occurrence executable H10 changed")
        count+=1
    return count


def compute(data,workers):
    started=time.monotonic()
    state,entries,candidates,mapping,_,anchors,probes,sealed=data
    canary_receipt=json.loads((OUT/CANARY).read_bytes())
    require(canary_receipt["status"]=="CANARY_PASS" and canary_receipt["sandbox"]==probes,"actual sandbox canary missing")
    a95,a96,a97,a98,a99=anchors[2:7]
    a102=anchors[-1]
    dates,breadth=state["dates"],state["breadth"]
    require(dates==a99["dates"]==a102["trade_dates"] and {w:dates[dates.index(start):] for w,start in WINDOWS.items()}
            ==a102["market_windows"],"signed calendar/assessment windows mismatch")
    regimes,_=assign_temperature(breadth)
    px,facts,acc,source=collect(state,entries,candidates,workers)
    require(source==a99["qa"]["source"]==a102["qa"]["formal_source"] and source["symbols"]==4451
            and source["actual_prefix_bytes"]==416898976 and source["latest_record_date"]==LAST
            and source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]==0,"actual protected source receipt mismatch")
    print("ACT103 protected source receipt "+json.dumps(source,sort_keys=True),flush=True)
    market=RSI.old.prior.benchmark_view(dates,acc[10],10)
    h=P.same(market,a99["all_A_endpoint_benchmarks"]["10"],"signed ACT099 H10")
    require(h==P.same(market,a102["benchmarks_exact"]["10"],"signed ACT102 H10")
            ==P.same(market,a97["all_A_benchmarks"]["10"],"signed ACT097 H10"),"H10 anchor mismatch")
    original,hot,raw,qualified=prepare(state,px,facts,mapping,candidates)
    contexts={f:context(f,raw[f],dates,breadth,px,mapping) for f in NAMES}
    proof_pool={}
    audited={}; labels={}; place_boxes={}; place_layers={}; keep_pools={}; flag_maps={}
    for f in NAMES:
        anch=a99["H2"]["intake_per_base"][VARIANTS[f]]
        raw_sha=freeze_digest(raw[f])
        qualified_sha=freeze_digest(qualified[f])
        require(raw_sha==anch["exact_original_pool_D_rank_sha256"]==a102["pool_identity_proof"][f]["raw_D_sha256"]
                and qualified_sha==anch["D_observable_admissible_pool_sha256"] and sum(map(len,qualified[f]))
                ==anch["original_D_observable_qualified_count"],"signed ranked pool or original eligibility changed "+f)
        p,_,audit,g=lock_membership(a102,f,raw[f],40)
        proof_pool[f]=dict(g,raw_D_sha256=raw_sha,eligible_sha256=qualified_sha,
                           nominal_endpoint_actual_exact=exact_occurrence_endpoints(a102,f,px))
        labels[f]=p
        audited[f]=audit
        flag_maps[f]={(d,c):q for d,r,c,x,y,q,s in audit}
        keep_pools[f]=[[row for row,v in zip(rs,fl,strict=True) if v==KEEP] for rs,fl in zip(raw[f],p,strict=True)]
        place_boxes[f],place_layers[f]=paths_ready(raw[f],p,regimes,dates)
    qa={}
    books={w:{} for w in WINDOWS}
    taxonomy_scores={w:{} for w in WINDOWS}
    output_nav={}
    account_evidence={}
    kept_lot_masks={}
    for bp in (20,40):
        k=str(bp)
        bench=market["net_by_cost"][k]
        o,old_audit,old_proof,signed_metrics=CYCLE.baseline_replay(bp,state,px,facts,mapping,original,hot,
                                                                np.asarray(bench),a95,a96)
        qa[k]={}; output_nav[k]={}; account_evidence[k]={}
        for w in WINDOWS:
            books[w][k]={}
            taxonomy_scores[w][k]={}
        for f in NAMES:
            variant=VARIANTS[f]
            for w in WINDOWS:
                P.same(signed_metrics[w][variant],a99["windows"][w][k][variant],f"{f}/{bp}/{w} signed ACT099 O")
                P.same(signed_metrics[w][variant],a98["windows"][w][k][variant],f"{f}/{bp}/{w} signed ACT098 O")
            require(RSI.trace_digest(old_audit[variant])==
                    a98["qa"]["exact_controls"][k][variant]["canonical_full_daily_audit_sha256"],"ACT098 O canonical audit changed")
            ctx=contexts[f]
            tap=Tap(len(dates))
            observed,trace=simulate(ctx,raw[f],bp,tap)
            digest=P.same(observed,o[variant],f"{f}/{bp} ordinal and passive O full kernel")
            P.same([x[0] for x in observed["daily"]],a99["signed_F1_F2_daily_NAV"][k][variant],f"{f}/{bp} daily signed NAV")
            P.same(proof_trace(trace,dates),old_audit[variant]["decision_trace"],f"{f}/{bp} signed original queue")
            a_book,a_trace=simulate(ctx,keep_pools[f],bp)
            chosen={p for p,q in flag_maps[f].items() if q==KEEP}
            require(all(flag_maps[f][d,c]==KEEP for d,c,_ in a_book["fills"]),"A acquired an omitted flag lot")
            mask=mask_original(bp,dates,px,observed,tap,flag_maps[f])
            m_book={"daily":[[x[2]] for x in mask["daily"]],"nominal":observed["nominal"]}
            output_nav[k][f]=dict(O=daily_ret(observed).tolist(),A=daily_ret(a_book).tolist(),M=daily_ret(m_book).tolist())
            qa[k][f]=dict(**old_proof[variant],canonical_complete_O_sha256=digest,ACT095_096_098_099_exact=True)
            account_evidence[k][f]=dict(mask=mask,O_trace=proof_trace(trace,dates),A_trace=proof_trace(a_trace,dates),
                                       A_fills=a_book["fills"],A_return_attempts=a_book["attempts"],
                                       A_O_actual_NAV={"O":[x[0] for x in observed["daily"]],"A":[x[0] for x in a_book["daily"]]},
                                       A_nominal_pairs=a_book["nominal"])
            _,pair_scores,_,_=lock_membership(a102,f,raw[f],bp)
            for w,first in WINDOWS.items():
                fo=stages(raw[f],observed,trace,flag_maps[f],ctx,first)
                fa=stages(keep_pools[f],a_book,a_trace,flag_maps[f],ctx,first)
                require(fo["D_eligible"]["all"]==sum(len(x) for x in qualified[f][dates.index(first):])
                        and fa["raw"]["all"]==fo["raw"]["KEEP"],"signed original eligibility funnel changed")
                books[w][k][f]={"O":dict(cash_metrics(observed,dates,bench,first),
                                        funnel=fo),
                                "A":dict(cash_metrics(a_book,dates,bench,first),
                                        funnel=fa),
                                "M":dict(cash_metrics(m_book,dates,bench,first,selected=chosen),
                                        original_slots_and_budget=fo,
                                        selected_original_fills=fo["filled"]["KEEP"],
                                        selected_original_nominal_pairs=fo["mature_pair"]["KEEP"],
                                        only_contribution_attribution=True)}
                taxonomy_scores[w][k][f]=taxonomy(raw[f],labels[f],pair_scores,dates,regimes,first)
    raw_qa=dict(status="PASS",signed_original_replay=qa,raw_flag_coverage=proof_pool,H10_exact_full_sha256=h,
                formal_native_source=source,sandbox=probes,all_native_occurrence_nominals_match=True)
    BOOKS.write_json(OUT/IDENTITY,raw_qa)
    print("ACT103 G1 PASS; expanding 1000 placebo paths per family",flush=True)
    p_ret,p_paths,p_ex=placebo_bank(contexts,place_boxes,dates.index(WINDOWS["pft"]),workers)
    inferences={w:{} for w in WINDOWS}
    for w,first in WINDOWS.items():
        start=dates.index(first)
        for bp in (20,40):
            k=str(bp)
            cols=[taxonomy_scores[w][k][f]["paired_daily"] for f in NAMES]
            for f in NAMES:
                p=p_ret[f][bp]
                output_nav[k][f]["P"]=p.tolist()
                returns=p.tolist()
                nav=np.cumprod(1.+p)*LEGACY.INITIAL
                mock={"daily":[[x] for x in nav]}
                rows=[m[3] + m[5][bp][1] if w=="main" else m[4] + m[5][bp][2] for m in p_paths[f]]
                pair=np.asarray(rows)
                books[w][k][f]["P"]=dict(cash_metrics(mock,dates,None,first),
                    ensemble_equal_daily_returns=True,
                    path_funnel_summary={n:dict(min=int(np.min(pair[:,i])),mean=float(np.mean(pair[:,i])),max=int(np.max(pair[:,i])))
                        for i,n in enumerate(("raw_original_D","original_D_eligible","approved","filled","mature_pair"))})
                cols.append(np.asarray(output_nav[k][f]["A"][start:])-p[start:])
            inferences[w][k]=bootstrap(cols,dates[start:])
    require(all(len(p_paths[f])==PATHS and len({v[1] for v in p_paths[f]})==PATHS for f in NAMES),
            "placebo not independently complete")
    place_proof={f:dict(columns=["D","R","rank_segment","raw_n","raw_actual_KEEP","no_identification_power"],
                         layers=place_layers[f],total_layers=len(place_layers[f]),
                         NO_IDENTIFICATION_POWER=sum(q[-1] for q in place_layers[f]),
                         no_identification_power_share=sum(q[-1] for q in place_layers[f])/len(place_layers[f]),
                         path_columns=["path_index","start_PCG64_sha256","rank_pick_grid_sha256","main_raw_eligible",
                                       "pft_raw_eligible","two_fees_returns_sha256_and_main_pft_approved_fill_pairs"],
                         path_receipts=p_paths[f],representative_paths=p_ex[f]) for f in NAMES}
    z=dict(task="ACT-103",status="COMPUTED_SELF_QA_PASS",**GUARDS,PBO="UNESTIMABLE",
           selection_bias="hypothesis generated after observing historical results; zero fit does not imply zero research selection",
           method=METHOD.read_text(),nested_windows=True,trade_dates=dates,window_market_days=a102["market_windows"],
           sources=dict(base_commit=COMMIT,dispatch_sha256=DISPATCH_SHA,method_sha256=METHOD_SHA,
                        primitive_tape_sha256=sealed,inputs={n:dict(bytes=size,sha256=h,file_id=DRIVE[n])
                                                           for n,(_,h,size) in BINDINGS.items()},
                        code_sha256={n.name:file_sha(n) for n in HERE.glob("*.py")}),
           governance=dict(sandbox=probes,original_consolidated_dot_BYTES_read=0,provisional_status_bytes_read=0,
                           protected_v1_before=json.loads((OUT/SETUP).read_bytes())["v1_before"],
                           canary_sha256=file_sha(OUT/CANARY),G1_checkpoint_sha256=file_sha(OUT/IDENTITY)),
           G1_identity=raw_qa,benchmark_exact_H10=market,
           candidate_audit=dict(columns=["D_index","original_rank","ticker","B1","B2","coverage_state","nominal_status"],
                                flag_mapping=dict(B1="ACT082/T01_B1_RAW:0",B2="ACT082/T04_B2_CONFIRM:3"),
                                rows=audited,coverage_state_codes={"0":"nonKEEP","1":"KEEP","2":"MISSING"}),
           OMAP_metrics=books,account_evidence=account_evidence,account_daily_returns=output_nav,
           taxonomy=taxonomy_scores,inference=inferences,placebo=place_proof,
           resources=dict(workers=workers,runtime=sys.executable,wall_s=time.monotonic()-started,
                          max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
    BOOKS.write_json(OUT/CHECKPOINT,z)


def finish(contract):
    z=json.loads((OUT/CHECKPOINT).read_bytes())
    gov=z["governance"]
    gov["protected_v1_after"]=RSI.v1(contract)
    source=z["G1_identity"]["formal_native_source"]
    checks=[
        gov["protected_v1_after"]==gov["protected_v1_before"],
        all(gov["sandbox"].values()),
        {k:z[k] for k in GUARDS}==GUARDS,
        source["prohibited_2024_plus_bytes"]==source["synthetic_bars"]
        ==gov["original_consolidated_dot_BYTES_read"]==gov["provisional_status_bytes_read"]==0,
        source["actual_prefix_bytes"]==416898976 and source["symbols"]==4451 and source["latest_record_date"]==LAST,
        gov["G1_checkpoint_sha256"]==file_sha(OUT/IDENTITY),
        all(len(z["placebo"][f]["path_receipts"])==PATHS for f in NAMES),
    ]
    require(all(checks) and z["G1_identity"]["status"]=="PASS" and z["status"]=="COMPUTED_SELF_QA_PASS",
            "ENGINEERING_STOP: final proof identity differs")
    z["gates"]=get_gates(z["OMAP_metrics"],z["taxonomy"],z["inference"])
    md=report(z).encode("utf-8")
    raw=P.canonical(z)
    blob=PRE.zip_bytes(raw)
    require(len(md)<8000 and len(blob)<=9000000,"ACT103 required deliverable sizing failed")
    require(blob==PRE.zip_bytes(raw) and gzip.decompress(blob)==raw
            and json.loads(raw)["gates"]==z["gates"],"deterministic package verification failed")
    with (OUT/(STEM+".json.gz")).open("xb") as fp:
        fp.write(blob)
    BOOKS.write_new(OUT/(STEM+".md"),md.decode("utf-8"))
    BOOKS.write_json(OUT/"ACT103_WRITER_SELF_QA.json",dict(signal="ACT103_WRITER_READY",
        gzip_sha256=sha256(blob).hexdigest(),gzip_bytes=len(blob),MD_sha256=sha256(md).hexdigest(),MD_bytes=len(md),
        raw_JSON_sha256=sha256(raw).hexdigest(),raw_JSON_bytes=len(raw),
        gate_statuses={k:x if isinstance(x,str) else x["status"] for k,x in z["gates"].items()}))
    print("ACT103_WRITER_READY",flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("phase",choices=("preflight","canary","compute","finalize"))
    p.add_argument("--workers",type=int,default=10)
    a=p.parse_args()
    contract=scope()
    if a.phase=="preflight":
        BOOKS.write_new(OUT/PROFILE,sandbox())
        BOOKS.write_json(OUT/SETUP,dict(v1_before=RSI.v1(contract),profile_sha=file_sha(OUT/PROFILE),runtime=sys.executable))
    elif a.phase=="canary":
        canary(admit(contract))
    elif a.phase=="compute":
        require(1<=a.workers<=14,"worker overrun")
        compute(admit(contract),a.workers)
    else:
        finish(contract)


if __name__=="__main__":
    main()
