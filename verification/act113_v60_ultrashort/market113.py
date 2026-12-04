"""ACT109R signed features plus independent ACT113 quote/market paths."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
import numpy as np

import source113 as src
import bounded113 as bounded
import market109r as old
from bound import calendar_maps

CTX={}


def init(dates,events,allowed,names,guard):
    if guard:
        src.past.audit_install(allowed,names,writes=())
    _,k,_=src.past.parser()
    k.CUT=src.CUT
    _,ordinal=calendar_maps({"calendar":dates})
    ds=np.array(dates,dtype=np.int32)
    CTX.update(k=k,dates=ds,ordinals=np.array([ordinal[d] for d in dates]),events=events)
    old.CTX.clear()
    old.CTX.update(src=k,dates=ds,ordinals=CTX["ordinals"],actions=events)


def calculate(e):
    k,ds=CTX["k"],CTX["dates"]
    code,board=e["code"],e["board"]
    raw,nbyte=bounded.body(e,k)
    ix=np.searchsorted(ds,raw["date"])
    src.N.require(ix[-1]<len(ds) and np.array_equal(ds[ix],raw["date"]),"off-calendar admitted row")
    ok=k.price_mask(raw)
    cleaned,i=raw[ok],ix[ok]
    factor,acts=k.adjustments(cleaned["date"],cleaned["close"]*.01,CTX["events"].get(code,()))
    close=cleaned["close"]*.01*factor
    ma=k.moving_mean_exact(close,60)
    breadth=np.zeros(len(ds),np.uint8)
    breadth[i]=np.where(np.isfinite(ma)&np.isfinite(close),1+(close>ma),0)
    trades=cleaned["volume"]>0
    rows,d,r=cleaned[trades],i[trades],factor[trades]
    feat,ret,raw_one,amp,amt=old.close_features(rows,d,r,k)
    px=old.initialize_daily(feat,rows,d,ret,raw_one,amp,board)
    tape=old.tactic_tape(feat,d,amt,CTX["ordinals"])
    facts=old.facts_for(tape,feat,rows,d,px,amt)
    core=old.golden_rows(code,tape,feat,d,amt,old.adjusted_shape(feat,d,len(ds)))
    extra=np.full((3,len(ds)),np.nan)
    extra[0,d]=rows["close"]*.01
    extra[1,d]=r
    extra[2,d]=rows["volume"]
    spans=[32*(e["signed_hi"]-e["signed_lo"]), 32*(e["signed_lo"]-e["lo"]),
           32*(e["hi"]-e["signed_hi"]),nbyte]
    return code,px,facts,core,breadth,acts,extra,spans


def collect(rows,days,events,cfg,paths,workers,sample):
    px,facts,extra,core={},{},{},[]
    Q=np.zeros((2,len(days)),dtype=np.int32)
    actions=Counter()
    totals=np.zeros(4,dtype=np.int64)
    def collect_row(row):
        c,a,b,o,B,acts,x,num=row
        Q[:]+=[B>0,B==2]
        actions.update(acts)
        totals[:]+=num
        px[c],facts[c],extra[c]=a,b,x
        core.extend(o)
    args=(days,events,cfg,paths,not sample)
    if sample:
        init(*args)
        for x in rows:
            collect_row(calculate(x))
    else:
        with ProcessPoolExecutor(max_workers=workers,mp_context=get_context("spawn"),
                                 initializer=init,initargs=args) as pool:
            for row in pool.map(calculate,rows,chunksize=6,buffersize=2*workers):
                collect_row(row)
        src.N.require(len(px)==5256 and totals[0]==164254016 and totals[3]==32*sum(
                      r["hi"]-r["lo"] for r in rows),"physical file/byte total")
    signed,warm,extension,total=map(int,totals)
    assert signed+warm+extension==total
    B=np.divide(Q[1],Q[0],out=np.full(len(days),np.nan),where=Q[0]>0)
    return px,facts,extra,core,B,Q,dict(files=len(px),signed_2019_2023_bytes=signed,
        warmup_2018_bytes=warm,legal_2023_tail_extension_bytes=extension,numeric_bytes=total,
        action_events=dict(actions),prohibited_2024_plus_ohlcv_bytes_read=0,
        today_20261203_20261204_bytes_read=0,qfq_adjustment_input_bytes_read=0,synthetic_bars=0)


BOARDS=("MAIN","GEM","STAR","BJ","A_BOARD_UNRESOLVED")
HORIZONS=(1,2,3,5)


def lag(x,k):
    return np.pad(x[:,:-k],((0,0),(k,0)),constant_values=np.nan)


def rounded_limit(raw,rate):
    return np.floor(raw*(1.+rate)*100.+.5+1e-9)/100.


def execution_limits(dates,board):
    limit=np.full((len(board),len(dates)),np.nan)
    for i,r in enumerate((.10,.20,.20,.30)):
        limit[board==i,:]=r
    y=np.flatnonzero(board==1)
    pre=np.flatnonzero(dates<20200824)
    limit[np.ix_(y,pre)]=.10
    return limit


class Panel:
    def __init__(self,refs,days,px,extra):
        code=np.array(sorted(px))
        self.codes=code
        self.ids={c:i for i,c in enumerate(code)}
        self.dates=np.array(days,dtype=np.int32)
        self.n=len(days)
        self.size=len(code)
        m={x["code"]:BOARDS.index(x["board"]) for x in refs}
        self.board=np.array([m[c] for c in code],dtype=np.int8)
        self.op,self.hi,self.low,self.cl,self.amount=[np.stack([px[c][k] for c in code])
            for k in ("open","high","low","close","amt")]
        raw,adj,vol=[np.stack([extra[c][j] for c in code]) for j in range(3)]
        self.valid=np.isfinite(self.op)&np.isfinite(self.cl)&np.isfinite(self.hi)&np.isfinite(self.low)&(
            self.op>0)&(self.cl>0)&(self.amount>0)&np.isfinite(self.amount)&(vol>0)&np.isfinite(adj)&(adj>0)
        for y in (self.op,self.hi,self.low,self.cl,self.amount):
            y[~self.valid]=np.nan
        idx=np.arange(self.n,dtype=np.int32)
        last=np.maximum.accumulate(np.where(self.valid,idx,-1),axis=1)
        prior=np.pad(last[:,:-1],((0,0),(1,0)),constant_values=-1)
        old_adj_close=self.cl[np.arange(self.size)[:,None],np.maximum(prior,0)]
        ref=np.where(prior>=0,old_adj_close/adj,np.nan)
        rates=execution_limits(self.dates,self.board)
        cap=rounded_limit(ref,rates)
        floor=rounded_limit(ref,-rates)
        self.not_limit=self.valid&np.isfinite(cap)&(raw<cap-1e-8)
        one=(self.op==self.hi)&(self.op==self.low)
        limit_unknown=one&~np.isfinite(cap)
        self.locked_up=one&(raw>=cap-1e-8)
        self.locked_down=one&(raw<=floor+1e-8)
        self.buy=self.valid&~(self.locked_up|limit_unknown)
        self.sell=self.valid&~(self.locked_down|limit_unknown)
        self.unknown_one_limit=limit_unknown
        self.next_sell=np.minimum.accumulate(np.where(self.sell,idx,self.n)[:,::-1],axis=1)[:,::-1]
        first={x["code"]:x["first"] for x in refs}
        observed_index=np.searchsorted(self.dates,[first[c] for c in code])
        self.age=np.maximum(0,idx[None,:]-observed_index[:,None]+1)
        self.ret=self.cl/lag(self.cl,1)-1.
