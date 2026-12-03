"""Prepare the sealed ACT109R scope, verify exact canary parity, and compute."""
import argparse
from collections import Counter
import gzip
from hashlib import sha256
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import resource
import time
from types import SimpleNamespace

import numpy as np

import source109r as src
import market109r as m
import accounts109r as ac
import metrics109r as stats
from report109r import render

CANARY_PROFILE=src.OUT/"ACT109R_CANARY_SCOPE.sb"
SYMBOLS=("000001.SZ","300750.SZ","688001.SH","920981.BJ")


def expected():
    conf=src.contract()
    rows,dates,daily,old,mapping=src.universe()
    return conf,rows,dates,daily,old,mapping


def prepare():
    conf,rows,dates,daily,old,mapping=expected()
    canary=[r for r in rows if r["code"] in SYMBOLS]
    src.native.require({r["code"] for r in canary}==set(SYMBOLS),"representative sample missing")
    govern=src.native.v1(conf)
    profile=src.phase_profile(rows,conf)
    cp=src.phase_profile(canary,conf)
    src.native.emit(src.PROFILE,profile)
    src.native.emit(CANARY_PROFILE,cp)
    lock=dict(task="ACT-109R",scope_sha=src.native.digest(src.SCOPE.read_bytes()),source={k:s for k,(s,p) in src.PINS.items()},
              v1=govern,code=src.code_manifest(),profile_sha=src.native.digest(profile),
              canary_profile_sha=src.native.digest(cp),dispatch=conf["dispatch_sha256"],
              native_allowlist=len(rows),profiles="deny network, deny file writes except deliverables, exact native names")
    src.native.emit(src.LOCK,src.native.json_bytes(lock))
    print("ACT109R pre-outcome lock",src.native.digest(src.LOCK.read_bytes()),flush=True)


def verify_lock(conf):
    x=json.loads(src.LOCK.read_bytes())
    src.native.require(x["code"]==src.code_manifest() and x["dispatch"]==conf["dispatch_sha256"]
                       and x["source"]=={k:s for k,(s,p) in src.PINS.items()} and x["v1"]==src.native.v1(conf)
                       and x["scope_sha"]==src.native.digest(src.SCOPE.read_bytes())
                       and x["profile_sha"]==src.native.digest(src.PROFILE.read_bytes()),"frozen code/input/guards drift")
    return x


class MemoryFile(BytesIO):
    def fileno(self):
        return -1


def oracle_tape(entry,blob,dates):
    """Run original feature streamer against the same bounded bytes in memory."""
    from market109r import CTX

    path=src.VER/"act082_multi_tactic/features.py"
    spec=importlib.util.spec_from_file_location("act082_original_canary",path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fake_os=SimpleNamespace(open=lambda *a:-1,fstat=lambda _:None,
                            O_RDONLY=0,O_CLOEXEC=0,O_NOFOLLOW=0)
    mod.os=fake_os
    mod.io=SimpleNamespace(FileIO=lambda *a,**k:MemoryFile(blob))
    fake_src=SimpleNamespace(ROOT=Path("/not-a-market-path"),identity=lambda _:entry["identity"])
    mod.module_refs=lambda:(fake_src,None)
    ords={int(d):int(i) for d,i in zip(CTX["dates"],CTX["ordinals"],strict=True)}
    mod.WORK=dict(idx={d:i for i,d in enumerate(dates)},ordinals=ords,actions=CTX["actions"],offset=0)
    spec=dict(entry,legal_records=entry["admitted_rows"],first_legal_date=entry["first_admitted_date"],
              last_legal_date=entry["last_signed_date"],valid_prefix_bytes=len(blob),
              date_header_sha256=entry["admitted_date_key_sha256"])
    result,audit=mod.stream(spec)
    assert audit["raw_sha256"]==entry["subrange_sha256"]
    return result


def canary():
    guard=src.guard()
    conf,rows,dates,daily,old,mapping=expected()
    freeze=verify_lock(conf)
    m.init(dates)
    report={}
    inventory={}; feature_rows={}; core=[]; boards={}
    for entry in rows:
        c=entry["code"]
        if c not in SYMBOLS:
            continue
        blob=src.native.numeric(entry)
        views,idx,fac,breadth,events=m.projected_rows(entry,blob)
        f,ret,one,amp,sums=m.close_features(views,idx,fac,m.CTX["src"])
        tape=m.tactic_tape(f,idx,sums,m.CTX["ordinals"])
        oldtape=oracle_tape(entry,blob,dates)
        same_shape=tape.dtype==oldtape.dtype and tape.shape==oldtape.shape
        exact=bool(same_shape and np.array_equal(tape,oldtape))
        if not exact:
            per={k:int(np.sum(tape[k]!=oldtape[k])) for k in tape.dtype.names} if same_shape else {}
            raise ValueError(f"separate ACT082 exact-bounded implementation mismatch: {c} {tape.shape} {oldtape.shape} {per}")
        px=m.initialize_daily(f,views,idx,ret,one,amp,entry["board"])
        facts=m.facts_for(tape,f,views,idx,px,sums)
        inventory[c]=px
        feature_rows[c]=facts
        core.extend(m.golden_rows(c,tape,f,idx,sums,m.adjusted_shape(f,idx,len(dates))))
        boards[c]=entry["board"]
        src.native.require(np.all(~px["buy"][px["one_price_up"]|px["one_price_down"]|px["one_price_unknown"]]),
                           "actual canary buy proxy admitted a limit one-price")
        report[c]=dict(board=entry["board"],rows=len(blob)//32,bytes=len(blob),feature_rows=len(tape),
                       ACT082_legacy_exact_on_same_signed_slice=exact,F3_F4_flags=int(np.sum(facts["bits"]!=0)))
    src.native.require(len(report)==4,"four-board canary identity")
    # Boundary controls use no real quotes.
    q=dict(high=np.array([1.,1.15,1.09,1.03,1.03]),close=np.array([1.,1.1,1.05,1.03,1.03]))
    v=np.ones(5,bool)
    fail=np.zeros(5,bool)
    assert stats.first_exit(q,(v,fail),0,1.,4,4,4)==[None,2]
    assert stats.bh(dict(a=.01,b=.04,c=None))==dict(a=.03,b=.06,c=1.)
    assert ac.temperatures(np.array([np.nan,.60,.10,.25,.40,.61,.57])).tolist()==[0,0,1,2,3,0,5]
    b=np.array([x["breadth"]["fraction"] if x["breadth"]["fraction"] is not None else np.nan for x in daily])
    synthetic=("000001.SZ","688001.SH")
    # Forced in-range synthetic D signals and isolated quotes prove all four
    # account paths, including one newly expanded constituent and both buckets.
    d=800
    core=[r for r in core if r[1] not in synthetic or not d-45<=r[0]<=d+30]
    for c,amount in zip(synthetic,(1e8,3e7),strict=True):
        q=inventory[c]
        for key,value in (("open",1.),("close",1.04),("high",1.15),("low",.99),("amplitude",.03)):
            q[key][d:d+25]=value
        q["amt"][d-19:d+25]=amount
        for key in ("buy","sell","good"):
            q[key][d-19:d+25]=True
        for key in ("up_at_close","up_at_close_unknown","one_direction","one_price_up","one_price_down","one_price_unknown"):
            q[key][d-19:d+25]=False
        qf=feature_rows[c]
        qf["one_direction"][d-19:d+25]=False
        qf["stock_R20"][d]=np.nan
        qf["bits"][d-45:d+30]=0
        qf["bits"][d]=int(m.taxonomy.CHAR[0])
        qf["bits"][d+14]=int(m.taxonomy.CHAR[12])
        qf["shape"][d:d+25]=.03
        for k in ("T10","raw_T03"):
            qf[k]=tuple(v for v in qf[k] if not d-45<=v[0]<=d+30)
        qf["T10"]+=((d,.03),)
    core.append((d,synthetic[0],1,1,.03))
    b[d]=.4
    b[d+14]=.15
    local_old=set(inventory)&old
    stats_result,entry_tape,bm,books,diag=evaluation(dates,boards,inventory,feature_rows,core,b,b,mapping,local_old)
    assert all(k in books["40"]["FULL"] and books["40"]["FULL"][k]["fills"]>0 for k in ac.FAMILIES),books["40"]["FULL"]
    validation=stats_result["validation"]["40"]
    tested_exits={k:validation["exits"][k]["E2"]["funnel"] for k in ("F1","F2","F3")}
    assert all(c.get("triggered",0)>0 for c in tested_exits.values()),tested_exits
    assert validation["liquidity"]["F1"]["paired_delta"]["days"]>0
    assert stats_result["validation"]["40"]["families"]["F1"]["harmonized_4451"]["n"]>0
    test_result=dict(windows=stats_result,v1={"before":freeze["v1"]})
    test_result["gates"]=stats.declared_gates(test_result)
    assert len(render(test_result).encode())<8000 and src.native.json_bytes(
        dict(windows=stats_result,tape=entry_tape,books=books,bm=bm,diag=diag))
    src.native.emit(src.CANARY,src.native.json_bytes(dict(status="PASS",report=report,profile=guard,
                                                         lock_profile=freeze["profile_sha"],synthetic_cases=3, frozen_account_end_to_end=True, synthetic_E2_from_same_entry=True)))
    print("ACT109R four-board bounded canary and synthetic thresholds PASS",flush=True)


def win_ix(dates):
    ds=np.asarray(dates)
    return {w:np.flatnonzero((ds>=a)&(ds<=b)) for w,(a,b) in m.WINDOWS.items()}


def quant_old(anc,window,h):
    begin,end=window[0],window[-1]
    data=[(d,"",r,b) for d,n,r,b in anc["rows"] if begin<=d and d+h<=end]
    d=[x[0] for x in data]; returns=[x[2] for x in data]
    return dict(method=anc["method"], nominal=sum(n for d,n,r,b in anc["rows"] if begin<=d and d+h<=end),
                paired_excess=stats.test(d,[r-b for _,_,r,b in data],daily_equal=True),
                ES05_daily=stats.dist(returns)["ES05"])


def qa_books(decks):
    proof={}
    for lane,packs in decks.items():
        proof[lane]={}
        for f,(bk,trace,e) in packs.items():
            proof[lane][f]=dict(engine_sha256=e,shortlist_sha256=bk["shortlist_sha256"],fills=len(bk["fills"]),
                               attempts=bk["attempts"],rejected=bk["rejected"],dispositions=len(trace),
                               largest_cash_identity_error=bk["largest_cash_identity_error"],
                               delayed_total_sessions=bk["delayed_total_sessions"])
    return proof


def subtype(rows,dates):
    z=stats.quality(rows,dates)
    sample=[r[2]-r[3] for r in rows if np.isfinite(r[3])]
    z["trade_mean_excess"]=float(np.mean(sample)) if sample else None
    z["excess_sign"]=("INCONCLUSIVE_NO_SAMPLE" if not len(sample) else
                       "POSITIVE_DESCRIPTIVE" if z["trade_mean_excess"]>0 else
                       "NEGATIVE_DESCRIPTIVE" if z["trade_mean_excess"]<0 else "ZERO_DESCRIPTIVE")
    return z


def common(full,old):
    def daily(rows):
        v={}
        for d,_,r,b in rows:
            v.setdefault(d,[]).append(r-b)
        return {d:float(np.mean(x)) for d,x in v.items()}
    a,b=daily(full),daily(old)
    pairs=sorted(a.keys()&b.keys())
    return dict(**stats.test(pairs,[a[d]-b[d] for d in pairs],daily_equal=True),
                added_signal_days=len(a)-len(pairs),removed_signal_days=len(b)-len(pairs))


def evaluation(dates,boardmap,px,facts,core,b,old_b,l2,old):
    full=ac.plans(px,facts,core,b,l2)
    old_c=ac.filter_plans(full,old)
    old_px={c:px[c] for c in old}
    old_facts={c:facts[c] for c in old}
    old_l2={c:l2[c] for c in old if c in l2}
    independent=ac.plans(old_px,old_facts,[x for x in core if x[1] in old],old_b,old_l2)
    inds=win_ix(dates)
    for q in px.values():
        ac.settlement_indices(q)
    bench=ac.benchmark(px,sorted(px),inds,m.HORIZONS,len(dates))
    bench_old=ac.benchmark(px,sorted(old),inds,m.HORIZONS,len(dates))
    anc=ac.old_signed(dates,inds,src.load(src.PINS["ACT095"]),src.load(src.PINS["ACT099"]))
    x={w:{} for w in inds}; liq={}; exits={}; books_qa={}
    tape={}; bench_tape={}
    for key,cross in (("FULL5256",bench),("OLD4451",bench_old)):
        bench_tape[key]={f"{w}_{h}":[[int(d),int(n[d]),float(a[d])] for d in np.flatnonzero(n)]
                         for (w,h),(a,n) in cross.items()}
    for bp in m.FEES:
        packs={"FULL":ac.account_books(b,px,facts,full,l2,dates,bp),
               "HARMONIZED":ac.account_books(b,old_px,old_facts,old_c,old_l2,dates,bp),
               "INDEPENDENT":ac.account_books(old_b,old_px,old_facts,independent,old_l2,dates,bp)}
        books_qa[str(bp)]=qa_books(packs)
        fills={k:{f:ac.book_tape(v[0],px,ac.PP[f],bp) for f,v in aa.items()} for k,aa in packs.items()}
        for w,ix in inds.items():
            product=dict(families={},liquidity={},exits={})
            x[w][str(bp)]=product
            tt={}
            for f in ac.FAMILIES:
                h=ac.PP[f]
                current,status=stats.nominal_rows(fills["FULL"][f],px,bp,ix,h,bench[w,h][0])
                shrunk,shrunk_status=stats.nominal_rows(fills["HARMONIZED"][f],px,bp,ix,h,bench[w,h][0])
                standalone,standalone_status=stats.nominal_rows(fills["INDEPENDENT"][f],px,bp,ix,h,bench_old[w,h][0])
                cuts={k:subtype([r for r in current if boardmap[r[1]]==k],dates) for k in src.BOARD_COUNTS}
                compact=lambda a:[[int(d),c,r,b] for d,c,r,b in a]
                product["families"][f]=dict(overall=stats.quality(current,dates),boards=cuts,flows=status,
                                           harmonized_4451=stats.quality(shrunk,dates),harmonized_flows=shrunk_status,
                                           standalone_4451=stats.quality(standalone,dates),standalone_flows=standalone_status,
                                           old_signed=quant_old(anc[f],ix,h) if bp==40 else None,
                                           common_days_5256_minus_4451=common(current,shrunk))
                product["liquidity"][f]=stats.compare_liquidity(current,px,dates,liq)
                t={"nominal_full":compact(current),"nominal_same_environment_4451":compact(shrunk),
                   "nominal_standalone_4451":compact(standalone),"M405_code_by_full_trade":[int(liq[c][d]) for d,c,_,_ in current]}
                if f!="F4":
                    z,e=stats.exit_pairs(fills["FULL"][f],px,bp,ix,h,dates,exits)
                    product["exits"][f]=z
                    t["paired_exits"]=e
                tt[f]=t
            tape[f"{w}_{bp}"]=tt
        print(f"ACT109R 5256 / harmonized 4451 / standalone 4451 fee {bp} bp reconciled",flush=True)
    return x,tape,bench_tape,books_qa,dict(full=full[-1],independent_old=independent[-1])


def main_compute(workers):
    clock=time.monotonic()
    guard=src.guard()
    conf,rows,dates,daily,old,l2=expected()
    freeze=verify_lock(conf)
    canary=json.loads(src.CANARY.read_bytes())
    src.native.require(canary["status"]=="PASS" and canary["lock_profile"]==freeze["profile_sha"],"missing exact canary")
    px,facts,core,breadth,old_breadth,reading=m.collect(rows,dates,daily,old,workers)
    b,ob=ac.divide(*breadth),ac.divide(*old_breadth)
    boards={e["code"]:e["board"] for e in rows}
    x,tape,bench,books,diagnostics=evaluation(dates,boards,px,facts,core,b,ob,l2,old)
    annual={}
    for fee in (str(key) for key in m.FEES):
        annual[fee]={}
        for f in ac.FAMILIES:
            summaries={}
            for board in ("ALL",*src.BOARD_COUNTS):
                def view(w,year):
                    row=x[w][fee]["families"][f]
                    q=row["overall"] if board=="ALL" else row["boards"][board]
                    return q["annual"][str(year)]
                roll={str(year):view("discovery" if year<=2021 else "validation",year)
                      for year in range(2019,2024)}
                summaries[board]=dict(years=roll,
                    n_positive=sum(v["excess"] is not None and v["excess"]>0 for v in roll.values()),
                    n_observed=sum(v["excess"] is not None for v in roll.values()))
            annual[fee][f]=summaries
    v1=src.native.v1(conf)
    src.native.require(v1==freeze["v1"],"V1 governing asset drift")
    count_d={k:{"full_known":int(u),"full_above":int(v),"old_known":int(w),"old_above":int(y)}
             for k,u,v,w,y in zip(dates,*breadth,*old_breadth,strict=True)}
    z=dict(task="ACT-109R",status="WRITER_EVIDENCE_READY",pass_signal=src.PASS_SIGNAL,
           universe=5256,board_counts=src.BOARD_COUNTS,ST_filter_applied=False,HISTORICAL_ST_PIT_STATUS=src.ST,
           inventory_row_count=len(boards),board_by_symbol=boards,matched_4451_member_sha256=src.native.digest("\n".join(sorted(old)).encode()),
           rules=ac.ALIASES,source_pins=freeze["source"],method_sha=freeze["code"][src.HERE.name+"/METHOD_FREEZE.md"],
           execution_lock_sha256=src.native.digest(src.LOCK.read_bytes()),physical_read=reading,
           v1=dict(before=freeze["v1"],after=v1),guards=src.GUARDS,canary=canary,formal_sandbox=guard,diagnostics=diagnostics,
           windows=x,annual_2019_2023=annual,date_index=dates,temperature=count_d,book_account_provenance=books,
           paired_tape_columns=dict(nominal=["D_index","ticker","net_family_return","net_all_A_return"],
                                    exit=["D_index","ticker","adjusted_entry_price","base_exit_index","new_exit_index","signal_close_index",
                                          "base_net","new_net","baseline_MFE","alternative_MFE","base_gross","new_gross","open_delay"]),
           benchmark_tape=bench,benchmark_columns=["D_index","eligible_stock_n","mean_gross_exit_over_entry"],
           paired_tape=tape,resources=dict(workers=workers,wall_seconds=time.monotonic()-clock,
                                          max_RSS_B=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                                          max_child_RSS_B=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss))
    z["gates"]=stats.declared_gates(z)
    body=gzip.compress(src.native.json_bytes(z),compresslevel=6,mtime=0)
    note=render(z).encode()
    src.native.require(len(body)<=9_000_000 and len(note)<=8000,"handoff budget")
    src.native.emit(src.OUT/(src.STEM+".json.gz"),body)
    src.native.emit(src.OUT/(src.STEM+".md"),note)
    print(f"ACT109R wrapper exact {len(body)} B + {len(note)} B; {z['gates']}",flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("stage",choices=("prepare","canary","compute"))
    p.add_argument("--workers",type=int,default=10)
    a=p.parse_args()
    if a.stage=="prepare":
        prepare()
    elif a.stage=="canary":
        canary()
    else:
        main_compute(a.workers)


if __name__=="__main__":
    main()
