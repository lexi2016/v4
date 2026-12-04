"""Same-source ACT109R feature calculation over one extended admitted window."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

import numpy as np

import bounded112 as bounded
import source112 as src
import market109r as frozen
from bound import calendar_maps

CTX={}


def init(days,events,code,gbbq,config,day_paths,cutoff,nonce,guard):
    if guard:
        src.audit_install(config,day_paths,writes=())
    _,k,g=src.parser()
    src.native.require(g==gbbq,"worker GBBQ source drift")
    raw=np.asarray(days,dtype=np.int32)
    _,opt=calendar_maps({"calendar":days})
    CTX.update(dates=raw,k=k,ordinals=np.array([opt[d] for d in days]),
               events=events,cutoff=cutoff,nonce=nonce)
    k.CUT=cutoff
    frozen.CTX.clear()
    frozen.CTX.update(dates=raw,ordinals=CTX["ordinals"],actions=events,src=k)


def calculate(e):
    source,byte=bounded.bounded_body(e,CTX["k"],cutoff=CTX["cutoff"],nonce=CTX["nonce"])
    code,board=e["code"],e["board"]
    k=CTX["k"]
    raw_dates=source["date"]
    ds=CTX["dates"]
    positions=np.searchsorted(ds,raw_dates)
    src.native.require(positions[-1]<len(ds) and np.array_equal(ds[positions],raw_dates),
                       "admitted source dates absent from pinned calendar")
    valid=k.price_mask(source)
    table,idx=source[valid],positions[valid]
    factors,events=k.adjustments(table["date"],table["close"]*.01,CTX["events"].get(code,()))
    close=table["close"]*.01*factors
    sma=k.moving_mean_exact(close,60)
    breadth=np.zeros(len(ds),np.uint8)
    breadth[idx]=np.where(np.isfinite(sma)&np.isfinite(close),1+(close>sma),0)
    keep=table["volume"]>0
    rows,x,adjust=table[keep],idx[keep],factors[keep]
    if not len(x):
        raise ValueError("signed roster instrument has no observed trade prefix: "+code)
    feats,ret,one,amp,amt=frozen.close_features(rows,x,adjust,k)
    tape=frozen.tactic_tape(feats,x,amt,CTX["ordinals"])
    px=frozen.initialize_daily(feats,rows,x,ret,one,amp,board)
    facts=frozen.facts_for(tape,feats,rows,x,px,amt)
    orders=frozen.golden_rows(code,tape,feats,x,amt,frozen.adjusted_shape(feats,x,len(ds)))
    extra=np.zeros((3,len(ds)))
    extra[0,x]=rows["open"]*.01
    extra[1,x]=one
    extra[2,x]=rows["volume"]
    return code,px,facts,orders,breadth,dict(events),byte,extra,str(e["board"])


def collection(rows,days,daily,events,gbbq,code,allowed,paths,workers,*,sample):
    bcount=np.zeros((2,len(days)),dtype=np.int32)
    observed={b:np.zeros(len(days),dtype=np.int32) for b in src.prior.BOARD_COUNTS}
    prices,facts,extra,core={},{},{},[]
    action=Counter()
    size=0
    def commit(z):
        nonlocal size
        c,px,f,order,b,a,n,x,board=z
        size+=n
        action.update(a)
        bcount[:]+=np.vstack((b>0,b==2))
        observed[board][:]+=px["good"]
        prices[c],facts[c],extra[c]=px,f,x
        core.extend(order)
    cutoff=src.WARM if sample else src.CUT
    if sample:
        init(days,events,code,gbbq,allowed,paths,cutoff,False,False)
        for row in rows:
            commit(calculate(row))
    else:
        with ProcessPoolExecutor(max_workers=workers,mp_context=get_context("spawn"),
                     initializer=init,initargs=(days,events,code,gbbq,allowed,paths,cutoff,True,True)) as pool:
            for row in pool.map(calculate,rows,chunksize=6,buffersize=2*workers):
                commit(row)
        prefix=np.array([[x["breadth"]["known"],x["breadth"]["above"]] for x in daily]).T
        src.native.require(np.array_equal(prefix,bcount[:,:len(daily)]) and len(prices)==5256 and
                           size==32*sum(r["records"] for r in rows),"warmup parity/byte ledger drift")
    breadth=np.divide(bcount[1],bcount[0],out=np.full(len(days),np.nan),where=bcount[0]>0)
    bytes_warm=32*sum(r["warm_stop"]-r["start"] for r in rows)
    return prices,facts,extra,core,breadth,bcount,dict(symbols=len(prices),numeric_bytes=size,
        warm_ohlcv_bytes=bytes_warm,oos_ohlcv_bytes=size-bytes_warm,daily_good_by_board=observed,
        action_events=dict(action),gbbq_causal_records_used=action.get("effective_category1_actions_applied",0),
        prohibited_2026_plus_ohlcv_bytes_read=0,today_20261203_20261204_bytes_read=0,
        qfq_adjustment_input_bytes_read=0,synthetic_bars=0)
