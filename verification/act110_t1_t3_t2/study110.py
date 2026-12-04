"""Locked comparisons, F3 subtype audit and finite-sample OLS identity."""
from collections import Counter, defaultdict

import numpy as np

import source110 as src
import market110 as m
import accounts109r as ac
import metrics109r as st
from run109r import win_ix

FAMILIES=("F1","F2","F3")
BOARDS=("MAIN","GEM","STAR","BJ","A_BOARD_UNRESOLVED")
BH=("H1_differential","H2_true_vs_A","H2_true_minus_weak","H3_T5_vs_A","H3_T10_vs_A")
CONTROL="SIGNED_ACT109R_NOMINAL_D_KEYS"


def as_rows(rows):
    return [(d,c,ret,np.nan if b is None else b) for d,c,ret,b in rows]


def numeric_rows(rows):
    return [(int(d),c,float(ret),st.number(b)) for d,c,ret,b in rows]


def by_board(rows, dates, market):
    buckets={b:[] for b in BOARDS}
    for r in rows:
        buckets[market[r[1]]["board"]].append(r)
    return {b:st.quality(rr,dates) for b,rr in buckets.items()}


def day_means(rows):
    series=defaultdict(list)
    for d,_,r,b in rows:
        if np.isfinite(b):
            series[d].append(r-b)
    return {d:float(np.mean(v)) for d,v in series.items()}


def compare(a,b):
    d1,d2=map(day_means,(a,b))
    days=sorted(d1.keys()&d2.keys())
    paired=st.test(days,[d1[d]-d2[d] for d in days],daily_equal=True)
    es=[st.dist([t[2] for t in seq])["ES05"] for seq in (a,b)]
    return dict(excess_diff=paired,ES05_diff=None if None in es else es[0]-es[1],
                left_only_days=len(d1)-len(days),right_only_days=len(d2)-len(days))


def evaluate_h1(market, dates, b, mapping, orig, windows, bench):
    sections={}
    prices={}
    books={}
    mask=m.rank_liquidity(market)
    for mode in ("original","adaptive"):
        px,facts,core=m.deck(market,mode,mask)
        for q in px.values():
            ac.settlement_indices(q)
        plan=ac.plans(px,facts,core,b,mapping)
        prices[mode]=px
        books[mode]={}
        for bp in (0,40):
            snapshots=ac.account_books(b,px,facts,plan,mapping,dates,bp)
            journals={f:ac.book_tape(snapshots[f][0],px,ac.PP[f],bp) for f in FAMILIES}
            books[mode][bp]=(journals,{f:dict(fills=len(snapshots[f][0]["fills"]),
                    approval_n=len(snapshots[f][1]), engine_sha256=snapshots[f][2]) for f in FAMILIES})
    for w,ix in windows.items():
        sections[w]={}
        for bp in (0,40):
            report={}
            pools={key:[] for key in ("original","adaptive","signed")}
            bj_unique=set()
            uncertainty=Counter()
            for f in FAMILIES:
                h=ac.PP[f]
                values={}
                out={}
                for mode in ("original","adaptive"):
                    raw,flows=st.nominal_rows(books[mode][bp][0][f],prices[mode],bp,ix,h,bench[w,h][0])
                    values[mode]=raw
                    pools[mode].extend(raw)
                    vals=dict(overall=st.quality(raw,dates),boards=by_board(raw,dates,market),flows=flows,
                              tape=numeric_rows(raw),book=books[mode][bp][1][f])
                    out[mode]=vals
                signed=as_rows(orig["paired_tape"][f"{w}_{bp}"][f]["nominal_full"])
                pools["signed"].extend(signed)
                out["signed"]=dict(overall=st.quality(signed,dates),boards=by_board(signed,dates,market))
                oldkeys={(d,c) for d,c,*_ in values["original"]}
                new=[t for t in values["adaptive"] if tuple(t[:2]) not in oldkeys]
                added_bj=[t for t in new if market[t[1]]["board"]=="BJ"]
                short=[t for t in new if market[t[1]]["age"][t[0]]<750]
                short_origins=Counter("LEFT_CENSORED" if market[c]["origin_left_censored"] else "BOARD_ERA_FIRST"
                                      for _,c,*_ in short)
                out["added"]=dict(all=st.quality(new,dates),BJ=st.quality(added_bj,dates),
                                  short=st.quality(short,dates),short_origin=dict(short_origins))
                out["matched_delta"]=compare(values["adaptive"],values["original"])
                out["M405_CLEAN_overlay"]=None if f!="F2" else {
                    mode:st.compare_liquidity(values[mode],{c:r["px"] for c,r in market.items()},dates,{})
                    for mode in ("original","adaptive")}
                for d,c,*_ in values["adaptive"]:
                    r=market[c]
                    if r["board"]=="BJ":
                        bj_unique.add((d,c))
                    uncertainty["NAMP_ST_threshold_overlap"]+=int(r["st_signal_uncertain"][d])
                    uncertainty["D1_ST_limit_overlap"]+=int(r["limited"]["st_order_uncertain"][d+1])
                    uncertainty["exit_ST_limit_overlap"]+=int(r["limited"]["st_order_uncertain"][d+h])
                report[f]=out
            bj_n=sum(report[f]["adaptive"]["boards"]["BJ"]["n"] for f in FAMILIES)
            st_limited={k:int(sum(np.count_nonzero(v[k]) for v in market.values())) for k in ("st_signal_uncertain",)}
            sections[w][str(bp)]=dict(families=report,
                pooled={k:st.quality(p,dates) for k,p in pools.items()},
                pooled_comparison=compare(pools["adaptive"],pools["original"]),
                versus_signed_comparison=compare(pools["adaptive"],pools["signed"]),
                BJ_n=bj_n,BJ_unique_D_symbol=len(bj_unique),selected_ST_proxy_ambiguity=dict(uncertainty),
                positive_signal_windows_ST_proxy_ambiguity=st_limited)
    return sections


def evaluate_h2(market,dates,orig):
    report={}
    for w in ("discovery","validation"):
        report[w]={}
        for bp in (0,40):
            signed=as_rows(orig["paired_tape"][f"{w}_{bp}"]["F3"]["nominal_full"])
            lanes={k:[] for k in ("F3_TRUE_UPTREND","F3_WEAK_CHOP","UNKNOWN")}
            tape=[]
            labels=("UNKNOWN","F3_WEAK_CHOP","F3_TRUE_UPTREND")
            for d,c,pnl,b in signed:
                q=market[c]
                label=int(q["trend"][d])
                lanes[labels[label]].append((d,c,pnl,b))
                tape.append([d,c,pnl,st.number(b),labels[label],int(q["trend_days"][d]) if label else None])
            assert sum(map(len,lanes.values()))==len(signed)
            report[w][str(bp)]=dict(source=CONTROL,tape=tape,
                groups={k:dict(overall=st.quality(v,dates),boards=by_board(v,dates,market)) for k,v in lanes.items()},
                paired=compare(lanes["F3_TRUE_UPTREND"],lanes["F3_WEAK_CHOP"]))
    return report


def plus_tape(values, dates):
    # Compact audit aid: D/eligible/witness counts without per-stock payload.
    return [[int(d),*map(int,arr)] for d,arr in zip(dates,values.T,strict=True)]


def risk_timeline(market, breadth, dates):
    den=np.zeros(len(dates),np.int32)
    down=den.copy()
    stress=den.copy()
    market_sum=np.zeros(len(dates))
    for r in market.values():
        rr=r["ret"]
        known=np.isfinite(rr)
        count=known&r["low_sealed"]
        l=r["limit"]
        certain=count&np.isfinite(l)&(rr<=-l+.005+1e-12)
        possible=count&(rr<=-.045+1e-12)
        den+=known
        down+=certain
        stress+=possible
        market_sum+=np.where(known,rr,0.)
    risk=ac.divide(den,down)
    high=ac.divide(den,stress)
    r=np.divide(market_sum,den,out=np.full(len(den),np.nan),where=den>0)
    bears=np.isfinite(breadth)&(breadth<.3491)
    usable=bears&np.isfinite(risk)&(risk<.05)
    return r,usable,dict(columns=["date","valid_returns","down_board_proxy","down_ST_scenario","eligible_bear_day"],
                       daily=plus_tape(np.stack((den,down,stress,usable)),dates),
                       bear_days=int(bears.sum()),blocked_bear_days=int((bears&(risk>=.05)).sum()),
                       ST_risk02_unresolved_days=int((bears&(risk<.05)&(high>=.05)).sum()),
                       blocked_all_dates_by_proxy=int((risk>=.05).sum()))


def ols(rr, rm, days):
    if not len(days):
        return np.array([],int),np.array([]),np.array([]),0,0.
    days=days[days>=19]
    stock=m.base.windows(rr,20)[days-19]
    market=m.base.windows(rm,20)[days-19]
    valid=np.isfinite(stock)&np.isfinite(market)
    n=valid.sum(axis=1)
    enough=n>=15
    sel=valid[enough]
    y=np.where(sel,stock[enough],0.)
    x=np.where(sel,market[enough],0.)
    k=n[enough]
    yc=np.where(sel,y-y.sum(axis=1)[:,None]/k[:,None],0.)
    xc=np.where(sel,x-x.sum(axis=1)[:,None]/k[:,None],0.)
    cov=(xc*yc).sum(axis=1)
    var=(xc*xc).sum(axis=1)
    estimable=var>0.
    beta=cov[estimable]/var[estimable]
    resid=yc[estimable]-beta[:,None]*xc[estimable]
    residual_sum=resid.sum(axis=1)
    error=float(np.max(np.abs(residual_sum))) if len(residual_sum) else 0.
    scale=np.sum(abs(yc[estimable])+abs(beta[:,None]*xc[estimable]),axis=1)
    src.native.require(np.all(np.abs(residual_sum)<=64*np.finfo(float).eps*np.maximum(1.,scale)),
                       "OLS intercept residual sum exceeds numerical cancellation tolerance")
    return days[enough][estimable],beta,residual_sum,int((~enough).sum()),error


def h3_pool(market,b,dates):
    rm,usable,risk=risk_timeline(market,b,dates)
    screen=np.zeros((6,len(dates)),np.int32)
    betas=defaultdict(list)
    r5s=defaultdict(list)
    cohorts={}
    sup=0.
    for c,r in market.items():
        floor=1e7 if r["board"]=="BJ" else 3e7
        bear=np.flatnonzero(r["bear"] & (r["median_amt"]>=floor) & usable)
        cohorts[c]=bear
        screen[0,bear]+=1
        ds,beta,raw,_,err=ols(r["ret"],rm,bear)
        sup=max(sup,err)
        screen[1,ds]+=1
        screen[2,ds]+=(raw>0)
        screen[3,ds]+=(raw<0)
        seq=r["px"]["close"]
        d5=seq[ds]/seq[ds-5]-1.
        d5_ok=np.isfinite(d5)&(d5>=-.05-1e-12)&(d5<=.05+1e-12)
        for d,v,five in zip(ds,beta,d5_ok,strict=True):
            betas[int(d)].append(v)
            r5s[int(d)].append(five)
    median={}
    for d,x in betas.items():
        v=np.array(x)
        mid=np.median(v)
        half=v<=mid
        screen[4,d]=int(half.sum())
        screen[5,d]=int((half&np.asarray(r5s[d])).sum())
        median[d]=float(mid)
    risk["eligible_beta_and_resid_sha256"]=src.native.digest(src.native.json_bytes(plus_tape(screen,dates)))
    risk["rolling_counts"]=dict(columns=["date","C0_screen_n","estimable_OLS","raw_roundoff_positive",
            "raw_roundoff_negative","beta_at_or_below_median","beta_and_r5_pass"],
            daily=plus_tape(screen,dates),beta_median=[st.number(median.get(d,np.nan)) for d in range(len(dates))],
            max_abs_float_residual_sum=sup,mathematical_strict_pos_n=0,
            proof="intercept normal equation: sum(y-alpha-beta*x)=0 on the estimation rows",
            tolerance="64*float64 epsilon*max(1,sum(|y-centered|+|beta*x-centered|)), signed zero exactly")
    return cohorts,risk


def h3_controls(market,cohorts,b,dates,windows,bench):
    report={}
    for w,ix in windows.items():
        report[w]={}
        for h in (5,10):
            dt_limit=ix[-1]
            board_data=defaultdict(list)
            for code,days in cohorts.items():
                r=market[code]
                ds=days[(days>=ix[0])&(days+h<=dt_limit)]
                if len(ds):
                    ds=ds[r["limited"]["buy"][ds+1]&r["limited"]["sell"][ds+h]]
                if not len(ds):
                    continue
                gross=r["px"]["close"][ds+h]/r["px"]["open"][ds+1]
                temp=b[ds]<.20
                for label,sel in (("EXTREME_COLD",temp),("LOW_GOLD",~temp)):
                    board_data[label,r["board"]].append((ds[sel],gross[sel]))
            def summary(seq,bp):
                days=np.concatenate([d for d,_ in seq]) if seq else np.array([],int)
                values=np.concatenate([g for _,g in seq]) if seq else np.array([],float)
                v=ac.net(values,bp)
                paired=st.test(days,v-ac.net(bench[w,h][0][days],bp),daily_equal=True)
                return dict(**st.dist(v),paired_excess=paired)
            report[w][str(h)]={}
            null=dict(**st.dist([]),paired_excess=st.test([],[],daily_equal=True))
            for bp in (0,40):
                controls=dict(overall=summary([x for z in board_data.values() for x in z],bp),
                  by_temperature={label:summary([x for board in BOARDS for x in board_data[label,board]],bp)
                      for label in ("EXTREME_COLD","LOW_GOLD")},
                  boards={board:summary([x for label in ("EXTREME_COLD","LOW_GOLD") for x in board_data[label,board]],bp)
                      for board in BOARDS})
                report[w][str(h)][str(bp)]=dict(F5_IDIO_HOLD=null,C0=controls,
                    boards={board:null for board in BOARDS},
                    overlap={k:dict(D=None,D_to_D_minus_4=None,denominator=0) for k in ac.FAMILIES},
                    versus_C0_excess=None,versus_C0_ES05=None)
    return report


def gates(h1,h2,h3):
    a=h1["validation"]["40"]
    d=a["pooled_comparison"]
    g=h2["validation"]["40"]
    true=g["groups"]["F3_TRUE_UPTREND"]["overall"]["paired_excess"]
    w=g["paired"]
    tests=dict(zip(BH,(d["excess_diff"]["p"],true["p"],w["excess_diff"]["p"],None,None),strict=True))
    q={k:v if tests[k] is not None else None for k,v in st.bh(tests).items()}
    g1_proxy=a["BJ_n"]>=20 and d["excess_diff"]["mean"] is not None and d["excess_diff"]["mean"]>=-.0015 and d["ES05_diff"] is not None and d["ES05_diff"]>=-.0015
    h2diff=w["excess_diff"]
    g2=bool(true["mean"] is not None and true["mean"]>0 and h2diff["mean"] is not None and h2diff["mean"]>0 and
        ((q["H2_true_minus_weak"] is not None and q["H2_true_minus_weak"]<.10) or
          (h2diff["t"] is not None and h2diff["t"]>2)) and w["ES05_diff"] is not None and w["ES05_diff"]>=.015)
    return dict(G0="PASS",G1="FAIL",G1_board_proxy="PASS" if g1_proxy else "FAIL",
        G1_exact_ST="CANNOT_CONFIRM_MISSING_DAILY_ST_PIT",G2="PASS" if g2 else "FAIL",
        G3="FAIL",G3_reason="TOMBSTONE_IDENTICALLY_ZERO_FITTED_RESIDUAL_SUM",
        BH_family=tests,BH_q=q,H3_n={h:h3["validation"][str(h)]["40"]["F5_IDIO_HOLD"]["n"] for h in (5,10)})
