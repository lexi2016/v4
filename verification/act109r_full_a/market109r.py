"""One signed native read per symbol, with rule-aligned daily projections."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from multiprocessing import get_context

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view as windows

from source109r import native, signed
from bound import calendar_maps
from golden import board as golden_board, qualify
from inputs import FROZEN_DTYPE
from rules import lane_grammar, rank_bucket
from stage_a import Weekly, relation

legacy090 = signed.CODE
family099 = signed.collect.__globals__
evo = family099["old"]
legacy = evo.LEGACY
act092 = evo.act092
native093 = family099["native"]
rules095 = family099["act098"].rules095
taxonomy = family099["taxonomy"]
formula094 = taxonomy.historical

THRESHOLD = {"MAIN": .095, "GEM": .195, "STAR": .195, "BJ": .295, "A_BOARD_UNRESOLVED": None}
GOLDEN = act092.PRIOR_TAPE_INDICES
HORIZONS = (10, 10, 20, 2)
FEES = {0: (0., 0.), 40: (.001, .003)}
WINDOWS = {"discovery": (20190102, 20211231), "validation": (20220104, 20231229)}
CTX = {}


def shift(a, h):
    out = np.full(len(a), np.nan)
    out[h:] = a[:-h]
    return out


def init(dates):
    ds = np.asarray(dates, dtype=np.int32)
    _, ordinals = calendar_maps({"calendar": dates})
    CTX.update(dates=ds, ordinals=np.array([ordinals[d] for d in dates]),
               actions=native.actions(), src=native.kernel())


def projected_rows(entry, blob):
    src, ds = CTX["src"], CTX["dates"]
    rows = np.frombuffer(blob, dtype=src.NATIVE)
    rawdates = rows["date"]
    native.require(len(blob) == 32 * entry["admitted_rows"] and
                   native.digest(blob) == entry["subrange_sha256"] and
                   native.digest(rawdates.tobytes()) == entry["admitted_date_key_sha256"],
                   f"bounded native row/digest: {entry['code']}")
    j = np.searchsorted(ds, rawdates)
    native.require(len(rows) > 0 and rawdates[0] == entry["first_admitted_date"]
                   and rawdates[-1] == entry["last_signed_date"] and np.all(np.diff(rawdates) > 0)
                   and j[-1] < len(ds) and np.array_equal(ds[j], rawdates),
                   f"bounded native date/market clock: {entry['code']}")
    use = src.price_mask(rows)
    r, idx = rows[use], j[use]
    factor, actions = src.adjustments(r["date"], r["close"]*.01, CTX["actions"].get(entry["code"], ()))
    close = r["close"]*.01*factor
    ma = src.moving_mean_exact(close, 60)
    breadth = np.zeros(len(ds), np.uint8)
    breadth[idx] = np.where(np.isfinite(ma) & np.isfinite(close), 1 + (close > ma), 0)
    vol = r["volume"] > 0
    return r[vol], idx[vol], factor[vol], breadth, actions


def kdj(o, h, low, c):
    j = np.full(len(c), np.nan)
    if len(c) >= 9:
        k = d = 50.
        hi9, lo9 = windows(h, 9).max(axis=1), windows(low, 9).min(axis=1)
        for i, (hi, lo) in enumerate(zip(hi9, lo9, strict=True), 8):
            if hi > lo and np.isfinite(c[i]):
                rsv = 100. * (c[i] - lo) / (hi - lo)
                k = (2. * k + rsv) / 3.
                d = (2. * d + k) / 3.
                j[i] = 3. * k - 2. * d
    return j


def close_features(r, idx, factor, src):
    o, h, low, c = (r[name]*.01*factor for name in ("open", "high", "low", "close"))
    vol = r["volume"].astype(float)
    avg = lambda a, w: src.moving_mean_exact(a, w)
    means = {n: avg(c,n) for n in (3, 5, 6, 10, 12, 14, 20, 24, 28, 57, 60, 114)}
    ma = {f"ma{n}": means[n] for n in (5, 10, 20, 60)}
    raw_one = r["high"] == r["low"]
    with np.errstate(divide="ignore", invalid="ignore"):
        previous = shift(c,1)
        ret = c/previous - 1.
        width = h-low
        upper = np.divide(h-np.maximum(o,c),width,where=width!=0,out=np.zeros(len(c)))
        body = np.divide(np.abs(c-o),width,where=width!=0,out=np.zeros(len(c)))
        bands = (r["high"].astype(float)-r["low"]) * factor / shift(r["close"].astype(float)*factor,1)
        vr = vol/avg(vol,5)
    white = src.ema10(src.ema10(c))
    yellow = sum(means[n] for n in (14,28,57,114))/4.
    newhigh = np.r_[np.zeros(min(20,len(c)),bool),
                     c[20:] > windows(h,20)[:-1].max(axis=1)] if len(c)>20 else np.zeros(len(c),bool)
    b = dict(o=o,h=h,l=low,c=c,v=vol,pct=ret*100.,vr5=vr,upper=upper,body=body,
             j=kdj(o,h,low,c),w=white,y=yellow,bbi=sum(means[n] for n in (3,6,12,24))/4.,
             new_high20=newhigh,prior25_pit=np.zeros(len(c),bool), **ma)
    amp = avg(bands,60)
    contiguous = (idx[19:] - idx[:-19] == 19) if len(idx)>=20 else np.zeros(0,bool)
    amount = np.full(len(idx),np.nan)
    if len(idx) >= 20:
        a = windows(r["amount"].astype(float),20)
        ok = contiguous & np.all(np.isfinite(a) & (a>0), axis=1)
        sums = a[ok].sum(axis=1)
        edges = (abs(sums-1e9)<.001) | (abs(sums-4e9)<.001)
        for j in np.flatnonzero(edges):
            sums[j] = sum(map(float,a[np.flatnonzero(ok)[j]]))
        amount[19:][ok] = sums
    return b,ret,raw_one,amp,amount


def tactic_tape(b, idx, amount, ordinals):
    weekly = Weekly()
    weekly_flags = np.array([weekly.advance(ordinals[s],c) for s,c in zip(idx,b["c"],strict=True)])
    chosen = np.flatnonzero(amount>=act092.MIN_AMOUNT_SUM)
    tape = np.empty(len(chosen), dtype=FROZEN_DTYPE)
    for j,k in enumerate(chosen):
        if k>=25 and b["pct"][k]>=3.5 and b["vr5"][k]>=1.3:
            peak=np.maximum.accumulate(b["h"][k-25:k-1])
            b["prior25_pit"][k]=np.any(1.-b["l"][k-24:k]/peak>=.15)
        if k>=749:
            seq=b["c"][k-749:k+1]
            ct=b["c"][k]
            p=((seq<ct).sum()+.5*(seq==ct).sum()) / 750 if np.isfinite(seq).all() else np.nan
        else:
            p=np.nan
        week=int(weekly_flags[k])
        tape[j]=(idx[k],rank_bucket(p),relation(b["w"][k],b["y"][k]),week,lane_grammar(b,k,week))
    return tape


def initialize_daily(b, r, idx, ret, raw_one, amp, board):
    n = len(CTX["dates"])
    px = {k: np.full(n,np.nan) for k in ("open","high","low","close","amplitude","amt","ret")}
    for k,key in zip(("open","high","low","close"),("o","h","l","c"),strict=True):
        px[k][idx] = b[key]
    px["amplitude"][idx],px["amt"][idx],px["ret"][idx] = amp,r["amount"],ret
    good=np.isfinite(px["open"]) & np.isfinite(px["close"]) & (px["open"]>0) & (px["close"]>0)
    one=np.zeros(n,bool)
    one[idx]=raw_one
    th=THRESHOLD[board]
    known=np.isfinite(px["ret"]) & (th is not None)
    up=np.zeros(n,bool) if th is None else (px["ret"]>=th-1e-12)
    down=np.zeros(n,bool) if th is None else (px["ret"]<=-th+1e-12)
    unknown=one & ~known
    buy=good & ~(one & (up|down)) & ~unknown
    sell=good & ~(one & down) & ~unknown
    at_ceiling=np.zeros(n,bool)
    at_ceiling[idx]=r["high"]==r["close"]
    px.update(good=good,buy=buy,sell=sell,one_price_up=one & up,
              one_price_down=one & down,one_price_unknown=unknown,
              up_at_close=at_ceiling & up,up_at_close_unknown=at_ceiling & ~known)
    px["one_direction"]=np.zeros(n,bool)
    px["one_direction"][idx]=raw_one & np.r_[False,(b["o"][1:]!=b["c"][:-1])] if len(r) else False
    big, stabilized, mature = native093.source.habits(b["c"],b["o"],b["l"],idx,
                                                       CTX["src"].moving_mean_exact)
    for k, values in zip(("big_yang20","stabilized60","mature60"),(big,stabilized,mature),strict=True):
        px[k]=np.zeros(n,np.int16)
        px[k][idx]=values
    return px


def facts_for(tape,b,rows,idx,px,amt_sum):
    n=len(px["good"])
    bits=np.zeros(n,np.uint16)
    tape_d=tape["d"].astype(int)
    i=np.searchsorted(idx,tape_d)
    passed=(tape["daily"]==1) & (tape["flags"][:,10]==0) & (amt_sum[i]<act092.MAX_AMOUNT_SUM)
    d=tape_d[passed]
    bits[d]=((tape["flags"][passed,:10]==1)*taxonomy.CHAR[:10]).sum(axis=1).astype(np.uint16)
    h,l,c=b["h"],b["l"],b["c"]
    valid_shapes=(rows["high"].astype(float)-rows["low"])/rows["close"]
    shape=np.full(n,np.nan)
    shape[idx]=valid_shapes
    _,cross=native093.rising_cross(b["w"],b["y"],idx)
    with np.errstate(divide="ignore",invalid="ignore"):
        dist=c/b["w"]-1.
    is_t10=cross & (b["w"]>b["y"]) & (abs(dist)<=.03) & (b["vr5"]<=.90)
    band=(px["amplitude"][d]>=.022)&(px["amplitude"][d]<=.065)
    elig=d[band]
    j=np.searchsorted(idx,elig)
    t10=elig[is_t10[j]]
    raw03=elig[(bits[elig] & taxonomy.CHAR[2])!=0]
    bits[t10] |= taxonomy.CHAR[10]
    tr=np.maximum.reduce((h-l,abs(h-shift(c,1)),abs(l-shift(c,1))))
    atr=formula094.prior_window(tr,idx,14,np.mean)
    atr[np.isnan(formula094.prior_window(c,idx,15,np.min))]=np.nan
    # ACT099 F4 separately demands B<.20, which implies the ACT094 B<.554590 clause.
    fb=elig[formula094.failed_mask(c,l,b["v"],atr,idx,np.zeros(len(idx),float))[j]]
    bits[fb] |= taxonomy.CHAR[12]
    current=np.arange(len(idx))
    facts={k:np.full(n,np.nan) for k in ("id20","stock_R20","white_distance")}
    facts["id20"][idx]=rules095.path_id(c,idx)
    facts["stock_R20"][idx]=formula094.relative_close(c,idx,current,20)
    facts["white_distance"][idx]=dist
    facts.update(bits=bits,shape=shape,one_direction=px["one_direction"],
                 T10=tuple(zip(t10.tolist(),shape[t10].tolist(),strict=True)),
                 raw_T03=tuple(zip(raw03.tolist(),shape[raw03].tolist(),strict=True)))
    return facts


def adjusted_shape(b,idx,n):
    shape=np.full(n,np.nan)
    c=b["c"]
    shape[idx]=np.divide(b["h"]-b["l"],c,out=np.full(len(c),np.nan),where=np.isfinite(c)&(c>0))
    return shape


def golden_rows(code,tape,b,idx,amt_sum,shape):
    # ACT084 MODE_A_CORE explicitly vetoes base STAR candidates. Detached ACT093
    # T10/T03 and ACT099 F3/F4 never call this function.
    if golden_board(code)=="STAR":
        return []
    j=np.searchsorted(idx,tape["d"])
    ok=(tape["daily"]==1)&(tape["flags"][:,10]==0)&(tape["rank"]<=2)&(amt_sum[j]<act092.MAX_AMOUNT_SUM)
    result=[]
    for row,k in zip(tape[ok],j[ok],strict=True):
        d=int(row["d"])
        pair=[]
        for market_rank in (0,1):
            passed,mask,_=qualify(row["flags"],int(row["daily"]),market_rank,int(row["rank"]))
            if passed!=1:
                mask=0
            elif not b["j"][k]<=85:
                mask &= ~(1<<4)
            pair.append(mask)
        if any(pair):
            result.append((d,code,pair[0],pair[1],float(shape[d])))
    return result


def symbol(e):
    code,board=e["code"],e["board"]
    blob=native.numeric(e)
    rows,idx,factor,breadth,actions=projected_rows(e,blob)
    b,ret,one,amp,sums=close_features(rows,idx,factor,CTX["src"])
    tape=tactic_tape(b,idx,sums,CTX["ordinals"])
    px=initialize_daily(b,rows,idx,ret,one,amp,board)
    facts=facts_for(tape,b,rows,idx,px,sums)
    return code,px,facts,golden_rows(code,tape,b,idx,sums,adjusted_shape(b,idx,len(CTX["dates"]))),breadth,dict(actions),len(blob),len(tape)


def collect(rows,dates,daily,old,workers):
    a,b={},{ }
    full=np.zeros((2,len(dates)),np.int32)
    old_states=full.copy()
    count=used=tapes=0
    pool=get_context("spawn")
    actions=Counter()
    core=[]
    with ProcessPoolExecutor(max_workers=workers,mp_context=pool,initializer=init,initargs=(dates,)) as executor:
        for c,px,facts,orders,state,adjust,byte,tape_n in executor.map(symbol,rows,chunksize=6,buffersize=2*workers):
            a[c],b[c]=px,facts
            core.extend(orders)
            count+=1
            used+=byte
            tapes+=tape_n
            actions.update(adjust)
            pair=np.array((state>0,state==2),dtype=np.int32)
            full+=pair
            if c in old:
                old_states+=pair
            if count%500==0:
                print(f"ACT109R physically verified {count}/{len(rows)} ranges; {used} bytes",flush=True)
    expected=np.array([[x["breadth"]["known"],x["breadth"]["above"]] for x in daily],np.int32).T
    native.require(np.array_equal(full,expected),"bounded ACT106 full-A temperature tally not reproduced")
    native.require(len(a)==count==5256 and used==164254016,"native read total")
    return a,b,core,full,old_states,dict(symbols=count,bytes=used,rows=used//32,tape_rows=tapes,
                                       action_events=dict(actions),prohibited_2024_plus_bytes=0,
                                       market_data_20261203_bytes_read=0,native_write_count=0)
