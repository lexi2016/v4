"""Exact signed cash-engine reuse, placebo paths, and fixed-budget contribution."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from inspect import getsource
from math import fsum
from multiprocessing import get_context
from textwrap import dedent

import numpy as np

from extension import patch_source
from family099 import FT, AW, FT_FIP, K5, LEGACY
from partition102 import require
from retest099 import freeze_digest
from rules095 import brake_days, decorate
import rules_evo

SEED, PATHS, H = 20261203, 1000, 10
NAMES=("F1","F2")
VARIANTS={"F1":FT_FIP,"F2":K5}
KEEP, NON, MISSING=1,0,2
RANK_GROUPS=("1-5","6-10","11+")


def status(flags):
    require(all(x in (0,1,2,3) for x in flags),"invalid immutable flag encoding")
    return KEEP if 1 in flags else NON if flags==(0,0) else MISSING


def groups(day_rows,labels):
    require(len(day_rows)==len(labels),"placebo labels lost alignment")
    for end,start in ((5,0),(10,5),(len(day_rows),10)):
        rows=day_rows[start:end]
        if rows:
            q=labels[start:start+len(rows)]
            yield start,rows,sum(v==KEEP for v in q)


def paths_ready(raw,labels,regimes,dates):
    by_day=[]; s=[]
    for d,(rows,flag) in enumerate(zip(raw,labels,strict=True)):
        boxes=list(groups(rows,flag))
        by_day.append(boxes)
        for start,layer,k in boxes:
            name=RANK_GROUPS[min(start//5,2)]
            s.append([dates[d],int(regimes[d]),name,len(layer),k,k in (0,len(layer))])
    return by_day,s


def placebo_draw(by_day,fi,j):
    gen=np.random.PCG64(SEED).jumped(fi*PATHS+j)
    stream=freeze_digest(gen.state)
    rng=np.random.Generator(gen)
    selected=[]; ranks=[]
    for boxes in by_day:
        rr=[]; rank=[]
        for start,rows,k in boxes:
            if k==len(rows):
                choice=range(k)
            elif k:
                choice=sorted(map(int,rng.choice(len(rows),size=k,replace=False)))
            else:
                choice=[]
            require(len(choice)==k,"placebo layer did not retain its K")
            rr.extend(rows[i] for i in choice)
            rank.extend(start+i+1 for i in choice)
        ranks.append(rank)
        selected.append(rr)
    return selected,ranks,stream


def engine(choose,taps=None):
    if taps is None:
        return rules_evo.audited_engine(H,choose)[0]
    src=dedent(getsource(LEGACY.run_book))
    src=patch_source(src,rules_evo.BOOK_RETURN,"return dict(fills=fills, daily=daily, nominal=nominal,")
    src=patch_source(src,"        start_nav = cash +",
                      "        taps.observe(d, positions, opening_nav, target)\n        start_nav = cash +")
    src=patch_source(src,"            closed.append((p.d, d, proceeds / p.basis - 1.0))",
                      "            taps.sale(d, c, p, close, proceeds)\n            closed.append((p.d, d, proceeds / p.basis - 1.0))")
    namespace=dict(LEGACY.run_book.__globals__,HORIZON=H,shortlist=choose,taps=taps)
    exec(compile(src,"<frozen ACT088 H10 with passive budget and lot observer>","exec"),namespace)
    return namespace["run_book"]


def context(f,raw,dates,breadth,px,mapping):
    rank=[{c:i for i,(_,c,mask,_) in enumerate(rows)} for rows in raw]
    active=breadth.copy()
    base=FT if f=="F1" else AW
    v=FT if f=="F1" else K5
    if v==K5:
        active[active>=LEGACY.R2_HIGH_THRESHOLD]=np.nextafter(LEGACY.R2_HIGH_THRESHOLD,0.)
    return dict(base=base,v=v,market=active,prices=px,mapping=mapping,dates=dates,
                rank=rank,brake=brake_days(breadth),raw=raw)


def simulate(ctx,raw,bp,taps=None):
    trace={}
    # Fully frozen raw ranking was computed with the original strategy keys.
    # F1 uses its signed FIP rank ordinals, so never apply FIP a second time.
    key=lambda o:(ctx["rank"][o[0]][o[1]],)
    choose=decorate(key,ctx["mapping"],trace,ctx["v"],ctx["base"],{},ctx["brake"])
    book=engine(choose,taps)("V4.2-IND",bp,ctx["dates"],ctx["market"],raw,ctx["prices"],ctx["mapping"])
    return book,trace


def daily_ret(book,initial=LEGACY.INITIAL):
    nav=np.asarray([r[0] for r in book["daily"]],dtype=float)
    return nav/np.r_[initial,nav[:-1]]-1.


class Tap:
    def __init__(self,n):
        self.rows=[[] for _ in range(n)]
        self.sold={}
        self.opening_NAV=[None]*n
        self.opening_target=[None]*n

    def observe(self,d,positions,opening_nav,target):
        self.rows[d]=[(c,p.d,p.units,p.basis,p.entry,p.mark) for c,p in positions.items()]
        self.opening_NAV[d]=opening_nav
        self.opening_target[d]=target

    def sale(self,d,code,p,close,proceeds):
        require((p.d,code) not in self.sold,"lot settles twice")
        self.sold[p.d,code]=(d,close,proceeds)


def mask_original(bp,dates,px,book,tap,flag_map):
    """Freeze actual lot size and calendar. Only realized/marked contributions are masked."""
    prev=LEGACY.INITIAL
    nav_keep=LEGACY.INITIAL
    nav_other=[0.,0.]
    ledger={}
    days=[]
    for d,positions in enumerate(tap.rows):
        pnl=[[],[],[]]
        counts=[0,0,0]
        marked=[[],[],[]]
        spent=[[],[],[]]
        for c,s,u,basis,entry,mark in positions:
            key=s,c
            flag=flag_map[key]
            require(s<d and flag in (KEEP,NON,MISSING),"masked position outside clock or label scope")
            sold=tap.sold.get(key)
            closing=sold is not None and sold[0]==d
            close=(sold[1] if closing else float(px[c]["close"][d]) if px[c]["good"][d] else mark)
            change=u*(close-mark)
            if s+1==d:
                buy_fee=basis-u*entry
                require(key not in ledger and mark==entry and u*entry<=tap.opening_target[d]+1e-8,
                        "original slot/budget/entry mark not preserved")
                ledger[key]=[dates[s],dates[d],c,flag,u,basis,entry,buy_fee,
                              tap.opening_NAV[d],tap.opening_target[d],None,None,None]
                change-=buy_fee
                spent[flag].append(basis)
            if closing:
                cost=u*close-sold[2]
                change-=cost
                ledger[key][-3:]=[dates[d],sold[2],cost]
            else:
                counts[flag]+=1
                marked[flag].append(u*close)
            pnl[flag].append(change)
        delta=[fsum(a) for a in pnl]
        nav_keep+=delta[KEEP]
        nav_other[0]+=delta[NON]
        nav_other[1]+=delta[MISSING]
        observed=book["daily"][d][0]
        error=fsum(delta)-(observed-prev)
        require(abs(error)<1e-5 and abs(nav_keep+fsum(nav_other)-observed)<1e-5
                and sum(counts)==book["daily"][d][-1],"CNY mask accounting not equal to observed O")
        days.append([dates[d],observed,nav_keep,delta[KEEP],delta[NON],delta[MISSING],error,
                     [counts[KEEP],counts[NON],counts[MISSING]],[fsum(marked[i]) for i in (KEEP,NON,MISSING)],
                     [fsum(spent[i]) for i in (KEEP,NON,MISSING)]])
        prev=observed
    require(set(ledger)=={(s,c) for s,c,_ in book["fills"]},"masked original and actual fill identities differ")
    return dict(daily=days,trade_lots=list(ledger.values()),
                daily_columns=["D","O_NAV","M_NAV","KEEP_PnL","nonKEEP_PnL","MISSING_PnL","PnL_residual",
                               "KEEP_nonKEEP_MISSING_close_slot_counts","KEEP_nonKEEP_MISSING_close_inventory_CNY",
                               "KEEP_nonKEEP_MISSING_actual_open_basis_CNY"],
                lot_columns=["signal_D","actual_E","ticker","flag_code","units","entry_basis_CNY","entry_price","buy_fee_CNY",
                             "original_open_NAV","original_open_target","actual_sale_D","actual_proceeds_CNY","sell_fee_CNY"])


def funnel(raw,ctx,book,first,flag_map=None):
    n=ctx["dates"].index(first)
    n_eligible=0
    n_raw=0
    primary=[0,0,0]
    for d,rows in enumerate(raw[n:],n):
        n_raw+=len(rows)
        n_eligible+=sum(ctx["prices"][c]["amplitude"][d]>=LEGACY.MIN_AMPLITUDE for _,c,_,_ in rows)
        if flag_map is not None:
            for _,c,_,_ in rows:
                primary[flag_map[d,c]]+=1
    this=dict(raw_original_D_candidates=n_raw,original_D_eligible_count=int(n_eligible),
              approvals=sum(book["selected_per_day"][n:]),fills=sum(book["bought_per_d"].get(d,0)
                for d in range(n,len(raw))),nominal_pairs=sum(map(len,book["nominal"][n:])))
    if flag_map is not None:
        this["raw_label_counts"]={"KEEP":primary[KEEP],"nonKEEP":primary[NON],"MISSING":primary[MISSING]}
    require(this["raw_original_D_candidates"]>=this["original_D_eligible_count"]>=this["approvals"]
            >=this["fills"]>=this["nominal_pairs"],"account funnel order failure")
    return this


WORK={}


def process_path(job):
    f,j=job
    ctx,by_day,eligible,anchor=WORK[f]
    rank_rows,picks,stream=placebo_draw(by_day,NAMES.index(f),j)
    counts=[sum(map(len,rank_rows)),sum((d,c) in eligible for rows in rank_rows for d,c,_,_ in rows)]
    returns={}; trace={}
    for bp in (20,40):
        book,_=simulate(ctx,rank_rows,bp)
        rr=daily_ret(book)
        returns[bp]=rr
        main=[sum(book["selected_per_day"]),len(book["fills"]),sum(map(len,book["nominal"]))]
        pft=[sum(book["selected_per_day"][anchor:]),sum(n for d,n in book["bought_per_d"].items() if d>=anchor),
             sum(map(len,book["nominal"][anchor:]))]
        require(counts[0]>=counts[1]>=main[0]>=main[1]>=main[2],"placebo funnel lost defined order")
        trace[bp]=[sha256(np.asarray(rr,dtype="<f8").tobytes()).hexdigest(),main,pft]
    nested=[sum(len(r) for r in rank_rows[anchor:]),
            sum((d,c) in eligible for rows in rank_rows[anchor:] for d,c,_,_ in rows)]
    require(nested[0]>=nested[1]>=trace[20][2][0]>=trace[20][2][1]>=trace[20][2][2]
            and nested[1]>=trace[40][2][0]>=trace[40][2][1]>=trace[40][2][2],"nested placebo funnel failure")
    return [f,j,stream,freeze_digest(picks),counts,nested,trace,returns]


def placebo_bank(ctxs,boxes,cut,workers,paths=PATHS):
    require(not WORK,"placebo context not reusable across independent calls")
    for f,ctx in ctxs.items():
        eligible=frozenset((d,c) for rows in ctx["raw"] for d,c,_,_ in rows
                           if ctx["prices"][c]["amplitude"][d]>=LEGACY.MIN_AMPLITUDE)
        WORK[f]=(ctx,boxes[f],eligible,cut)
    jobs=[(f,j) for j in range(paths) for f in ctxs]
    nav={f:{b:[] for b in (20,40)} for f in ctxs}
    details={f:[] for f in ctxs}
    selected_examples={f:{} for f in ctxs}
    try:
        with ProcessPoolExecutor(max_workers=workers,mp_context=get_context("fork")) as pool:
            for f,j,stream,digest,counts,nested,stats,returns in pool.map(
                    process_path,jobs,chunksize=2,buffersize=workers*3):
                for bp in (20,40):
                    nav[f][bp].append(returns[bp])
                details[f].append([j,stream,digest,counts,nested,stats])
                if j in (0,paths//2,paths-1):
                    selected_examples[f][str(j)]={b:returns[b].tolist() for b in (20,40)}
                if paths==PATHS and j%200==199:
                    print(f"ACT103 {f} recorded {j+1}/{paths} two-fee placebo paths",flush=True)
    finally:
        WORK.clear()
    for f in ctxs:
        require([x[0] for x in details[f]]==list(range(paths)),"placebo population/order lost")
    mean={f:{bp:np.stack(a).mean(axis=0) for bp,a in x.items()} for f,x in nav.items()}
    return mean,details,selected_examples
