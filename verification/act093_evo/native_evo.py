"""Single legal native pass with ACT089 prices and closed-day EVO facts."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act092_tactic_matrix"))
import native as act092

source = act092.source
LEGACY = act092.LEGACY
LEGACY_H = 10
HORIZONS = (10,30)
SAMPLE_CODES = act092.SAMPLE_CODES
LAST = act092.LAST
T03 = act092.TACTICS.index("T03_SUPER_B1")
T03_POS = act092.PRIOR_TAPE_INDICES[T03]
WARM = 20


def white_yellow(close,moving_mean,step):
    w=np.full(len(close),np.nan)
    a=b=None
    for i,c in enumerate(close):
        if np.isfinite(c):
            a=step(a,c)
            b=step(b,a)
            w[i]=b
    y=sum(moving_mean(close,k) for k in (14,28,57,114))/4.
    return w,y


def rising_cross(w,y,slots):
    ix=np.flatnonzero(np.isfinite(w)&np.isfinite(y))
    hit=np.zeros(len(slots),dtype=bool)
    if not len(ix):
        return hit,hit.copy()
    a,b=ix[:-1],ix[1:]
    events=b[(w[a]<=y[a])&(w[b]>y[b])]
    hit[events]=True
    exists=np.zeros(len(slots),dtype=bool)
    if len(events):
        closest=np.searchsorted(slots[events],slots,side="right")-1
        know=closest>=0
        exists[know]=(slots[know]-slots[events][closest[know]])<10
    return hit,exists


def eval_facts(e,tape,state,calendar,offset,px,native,maintained):
    close,opening,low,slots,mean=maintained
    _,src=act092.module_refs()
    rows=np.frombuffer(native,dtype=src.NATIVE)
    index=np.searchsorted(calendar,rows["date"])
    model=(index<len(calendar))&(calendar[np.minimum(index,len(calendar)-1)]==rows["date"])&src.price_mask(rows)
    vol_map=model&(rows["volume"]>0)
    if not np.array_equal(index[vol_map],slots):
        raise ValueError("native turnover and stock W/Y clocks do not align")
    volume=rows["volume"][vol_map].astype(float)
    w,y=white_yellow(close,mean,source.emastep)
    _, recent=rising_cross(w,y,slots)
    moving=mean(volume,5)
    with np.errstate(divide="ignore",invalid="ignore"):
        vr5=volume/moving
        offset_to_w=close/w-1.
    current=slots>=offset
    loc=slots[current]-offset
    qsize=len(state["dates"])
    df={k:np.full(qsize,np.nan) for k in ("stock_R20","white_distance","vr5")}
    df["white_distance"][loc]=offset_to_w[current]
    df["vr5"][loc]=vr5[current]
    target=slots[current]-WARM
    prior_ix=np.searchsorted(slots,target)
    can=prior_ix<len(slots)
    can[can] &= slots[prior_ix[can]]==target[can]
    now=np.flatnonzero(current)
    p=prior_ix[can]
    j=now[can]
    known=(np.isfinite(close[j])&np.isfinite(close[p])&(close[j]>0)&(close[p]>0))
    df["stock_R20"][slots[j[known]]-offset]=close[j[known]]/close[p[known]]-1.

    amount,shape=act092.aligned_amount_shape(native,state,calendar,offset)
    dt=tape["d"].astype(int)
    if np.any(~np.isfinite(amount[dt])) or np.any(amount[dt]<act092.MIN_AMOUNT_SUM):
        raise ValueError("EVO aligned native amount no longer reproduces ACT082 tape")
    dfirst=np.zeros(qsize,bool)
    dfirst[loc]=((recent & (w>y) & np.isfinite(offset_to_w) &
                  (np.abs(offset_to_w)<=.03) & np.isfinite(vr5) & (vr5<=.90))[current])
    band=np.isfinite(px["amplitude"][dt])&(px["amplitude"][dt]>=.022)&(px["amplitude"][dt]<=.065)
    qualified=(tape["daily"]==1)&(tape["flags"][:,10]==0)&(amount[dt]<act092.MAX_AMOUNT_SUM)&band
    t10=dt[qualified&dfirst[dt]]
    raw_t03=dt[qualified&(tape["flags"][:,T03_POS]==1)]
    df["T10"]=tuple(zip(t10.tolist(), shape[t10].tolist(), strict=True))
    df["raw_T03"]=tuple(zip(raw_t03.tolist(),shape[raw_t03].tolist(),strict=True))
    if any(not np.isfinite(val) or val<0 for _,val in (*df["T10"],*df["raw_T03"])):
        raise ValueError("admissible source flag missing causal D bar shape")
    df["extra"]={
        "pre_band_stock_days_with_WY_cross_and_volume":int(np.count_nonzero(dfirst)),
        "eligible_T10":len(t10),"raw_eligible_T03":len(raw_t03),
        "stock_known_aligned_20d_returns":int(np.count_nonzero(np.isfinite(df["stock_R20"]))),
    }
    return df


def watch(stock,state,calendar,off):
    e,tape,expected=stock
    inputs,src=act092.module_refs()
    raw=[]
    quote=[]
    def once(p):
        if raw or p is not e:
            raise ValueError("source prefix adapter expected one exact stock read")
        b=inputs.read_prefix(p)
        raw.append(b)
        return b
    def capture(close,opening,low,index,moving_mean):
        if quote:
            raise ValueError("stock feature helper repeated")
        quote.append((close,opening,low,index,moving_mean))
        return source.habits(close,opening,low,index,moving_mean)
    kernel=act092.shadow(source.compute_stock,module_refs=lambda:(SimpleNamespace(read_prefix=once),src),habits=capture)
    code,px,b,_,_,actual,latest=kernel(e,expected,True,state,calendar,off)
    if len(raw)!=1 or len(raw[0])!=actual or len(quote)!=1:
        raise ValueError("stock was not computed inside one attested native read")
    data=eval_facts(e,tape,state,calendar,off,px,raw[0],quote[0])
    big=act092.shadow(source.benchmark_outcomes,HORIZON=30)(px)
    return code,px,(b,big),actual,latest,data


def collect(state,entries,candidates,workers,examples=False):
    n=len(state["dates"])
    cal=np.array(state["calendar"])
    off=len(cal)-n
    px={}
    facts={}
    accum={h:[np.zeros(n-h)] + [np.zeros(n-h,dtype=np.int32) for _ in range(5)]
           for h in HORIZONS}
    seen=latest=read=0
    if examples:
        core=Counter(o[1] for row in candidates for o in row)
        samples=tuple(SAMPLE_CODES)+(min(core,key=lambda c:(-core[c],c)),)
        if len(set(samples))!=4:
            raise ValueError("small canary should include four distinct stock prefixes")
    else:
        samples=()
    data=act092.approved_source(state,entries,examples=samples)

    def submit(r):
        return watch(r,state,cal,off)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for code,stock,bench,actual,last,data in pool.map(submit,data,buffersize=2*workers):
            px[code]=stock
            facts[code]=data
            seen+=1
            read+=actual
            latest=max(latest,last)
            for h,part in zip(HORIZONS,bench,strict=True):
                totals=part+(part[4]&~part[1],)
                for left,right in zip(accum[h],totals,strict=True):
                    left+=right
            if seen%1000==0:
                print(f"ACT093 bounded native prefixes {seen}/{len(entries)} bytes={read}",flush=True)
    expected=sum(e["valid_prefix_bytes"] for e,_ in entries if not examples or e["code"] in samples)
    n_expected=len(samples) if examples else len(entries)
    if seen!=n_expected or len(px)!=seen or latest>LAST or read!=expected:
        raise ValueError("native prefix budget, date or 1-read reconciliation failed")
    benchmark={}
    for h,b in accum.items():
        if np.any(b[2]<b[3]) or np.any(b[3]<b[4]) or not examples and not np.all(b[4]>0):
            raise ValueError("endpoint denominators did not reconcile")
        key=("gross","raw_covered_counts","entry_observed_counts","buyable_counts","paired_counts","paired_without_D_bar")
        benchmark[h]=dict(zip(key,b,strict=True))
    receipt=dict(symbols=seen,expected_prefix_bytes=expected,actual_prefix_bytes=read,latest_record_date=latest,
                 prohibited_2024_plus_bytes=0,native_prefix_reads_per_symbol=1,synthetic_bars=0)
    return px,facts,benchmark,receipt
