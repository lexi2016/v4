"""Native admissible segment reads and the inherited causal source features."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from types import SimpleNamespace
import ast
import sys

import numpy as np

import authority117 as src
import market116r as frozen_market
import market113 as prior_panel
from bound import calendar_maps

N=src.N
CTX={}


def require_nonce():
    N.require(src.NONCE.is_file(),"numeric read before exclusive ACT117 nonce")


def gbbq(code):
    require_nonce()
    import json
    receipt=json.loads(N.pinned(src.r2.GB_RECEIPT,src.r2.GB_RECEIPT_SHA))
    path=src.r2.GB_RAW
    N.require(src.r2.identity(path)==src.r2.GB_ID and path.resolve()==path and
              receipt["raw"]=={"path":str(path),"sha256":src.r2.GB_SHA},
              "immutable GBBQ custody")
    t=ast.parse(code)
    f=[x for x in t.body if isinstance(x,ast.FunctionDef) and x.name=="gbbq_index"]
    N.require(len(f)==1,"original encrypted metadata/body decoder")
    env=dict(vars(sys.modules["act078_inputs"]))
    env.update(CUT=src.CUT,GBBQ=path,GBBQ_ID=src.r2.GB_SHA)
    exec(compile(ast.Module(body=f,type_ignores=[]),"<signed GBBQ decoder: <=2025-12-31>","exec"),env)
    events,log=env["gbbq_index"]()
    counts=log["counts"]
    N.require(log["identity"]==src.r2.GB_ID and log["source_records"]==208407 and
              log["parser_sha256"]==receipt["parser"]["sha256"] and log["numeric_future_event_decode_records"]==0 and
              log["sources_using_other_categories"]==0 and
              all(x[0]<=src.CUT for seq in events.values() for x in seq),
              "GBBQ post-cutoff term leak or source drift")
    log.update(cutoff=src.CUT,future_numeric_bytes_read=0,
               metadata_cipher_bytes=4+16*counts["metadata_headers"],capture_receipt_sha256=src.r2.GB_RECEIPT_SHA)
    return events,log


def read_span(sp,k):
    require_nonce()
    p=Path(sp["path"])
    lo,hi=sp["lo"],sp["hi"]
    N.require(0<=lo<hi and 32*hi<=sp["identity"][2] and src.WARM<=sp["first"]<=sp["last"]<=sp["legal_high"]<=src.CUT
      and (sp["before"] is None or sp["before"]<sp["first"]) and
      (sp["after"] is None or sp["after"]>sp["legal_high"]),"native pre-read range exceeds authority")
    fd,stamp=src.r2.checked(p,sp["identity"])
    try:
        data=N.exact(fd,32*(hi-lo),32*lo)
    finally:
        src.r2.checked_close(fd,stamp)
    if "historical_signed_rows" in sp:
        a,b=sp["historical_signed_rows"]
        N.require(N.digest(data[32*(a-lo):32*(b-lo)])==sp["historical_signed_digest"],"signed prefix bytes mismatch")
    owner=sp.get("source_full_sha256")
    full=owner is not None and lo==0 and len(data)==stamp[2]
    if full:
        N.require(N.digest(data)==owner,"full admitted CAS hash changed")
    result=np.frombuffer(data,dtype=k.NATIVE)
    d=result["date"]
    N.require(len(d)==hi-lo and int(d[0])==sp["first"] and int(d[-1])==sp["last"] and
              N.digest(d.tobytes())==sp["date_sha256"] and np.all(np.diff(d)>0),"date word/body cross-check")
    return result,len(data),int(full)


def init(days,events,allowed,paths):
    src.r2.old.past.audit_install(allowed,paths,writes=())
    _,k,_=src.r2.old.past.parser()
    k.CUT=src.CUT
    _,ordinal=calendar_maps({"calendar":days})
    dates=np.array(days,dtype=np.int32)
    ordinals=np.array([ordinal[d] for d in days])
    CTX.update(k=k,dates=dates,ordinals=ordinals,events=events)
    frozen_market.frozen.CTX.clear()
    frozen_market.frozen.CTX.update(src=k,dates=dates,ordinals=ordinals,actions=events)


def compute(row):
    k=CTX["k"]
    code=row["code"]
    e=CTX["events"].get(code,())
    units=[]
    receipt=Counter()
    for bound in row["spans"]:
        x,size,full=read_span(bound,k)
        units.append(x)
        receipt[bound["source"]+"_numeric_bytes"]+=size
        receipt["full_CAS_hashes_verified"]+=full
    raw=np.concatenate(units)
    result=frozen_market.features(row,raw,k,CTX["dates"],CTX["ordinals"],e)
    valid_price=k.price_mask(raw)
    invalid=[int(d) for d in raw["date"][~valid_price] if d>=src.START]
    present=np.searchsorted(CTX["dates"],raw["date"]).astype(np.uint16)
    zero=present[valid_price&(raw["volume"]==0)]
    return (*result[:-1],invalid,present,zero,dict(receipt))


def collect(index,events,allowed,paths,workers):
    px,facts,extra,core={},{},{},[]
    days=index["day_index"]
    counts=np.zeros((2,len(days)),np.int32)
    actions=Counter()
    invalid={}
    observed={}
    zero_turnover={}
    physical=Counter()
    with ProcessPoolExecutor(max_workers=workers,mp_context=get_context("spawn"),
          initializer=init,initargs=(days,events,allowed,paths)) as pool:
        for code,p,f,c,b,a,x,bad,present,zero,receipt in pool.map(compute,index["rows"],chunksize=6,buffersize=2*workers):
            counts[:]+=[b>0,b==2]
            px[code],facts[code],extra[code]=p,f,x
            core.extend(c)
            actions.update(a)
            physical.update(receipt)
            observed[code],zero_turnover[code]=present,zero
            if bad:
                invalid[code]=bad
    N.require(len(px)==5256,"complete fixed roster")
    t=prior_panel.Panel(index["rows"],days,px,extra)
    t.volume=np.stack([extra[c][2] for c in t.codes])
    # Price-limit testing stays in native ticks, independently of adjusted returns.
    raw=np.stack([extra[c][0] for c in t.codes])
    adj=np.stack([extra[c][1] for c in t.codes])
    ix=np.arange(t.n,dtype=np.int32)
    previous=np.pad(np.maximum.accumulate(np.where(t.valid,ix,-1),axis=1)[:,:-1],
                    ((0,0),(1,0)),constant_values=-1)
    prior_price=t.cl[np.arange(t.size)[:,None],np.maximum(previous,0)]
    with np.errstate(invalid="ignore",divide="ignore"):
        ref=np.where(previous>=0,prior_price/adj,np.nan)
    cap=prior_panel.rounded_limit(ref,prior_panel.execution_limits(t.dates,t.board))
    t.lu_touch=t.valid&np.isfinite(cap)&(raw>=cap-.010000001)
    t.lu_close_exact=t.valid&np.isfinite(cap)&(raw>=cap-1.e-8)
    t.limit_known=np.isfinite(cap)
    breadth=np.divide(counts[1],counts[0],out=np.full(len(days),np.nan),where=counts[0]>0)
    return SimpleNamespace(t=t,px=px,facts=facts,core=core,breadth=breadth,breadth_counts=counts,
                           action_counts=dict(actions),physical_read=dict(physical),invalid=invalid,
                           observed=observed,zero_turnover=zero_turnover)


GAP_STATES=("OBSERVED_VALID","UNKNOWN_MISSING_NATIVE_OBSERVATION","NATIVE_INVALID_PRICE",
            "NATIVE_ZERO_VOLUME","NATIVE_PRESENT_NONEXECUTABLE_OTHER")


def coverage(t,observed,zero_turnover,invalid,start,eras):
    """Coverage of the retained historical sources. Interior missing cause is never inferred."""
    era_bounds=[(int(np.searchsorted(t.dates,lo)),int(np.searchsorted(t.dates,hi,side="right")))
                for lo,hi,_ in eras]
    rows=[]
    counts=Counter()
    for j,code in enumerate(t.codes):
        present=observed[code]
        first,last=int(present[0]),int(present[-1])
        good=t.valid[j]
        periods=[]
        for lo,hi in era_bounds:
            found=np.flatnonzero(good[lo:hi])+lo
            periods.append([int(found[0]),int(found[-1]),len(found)] if len(found) else [None,None,0])
        low=max(first,start)
        high=last+1
        records=[]
        if high>low:
            state=np.full(high-low,1,dtype=np.uint8)
            within=present[(present>=low)&(present<high)].astype(int)-low
            state[within]=4
            state[good[low:high]]=0
            zero=zero_turnover[code]
            local_zero=zero[(zero>=low)&(zero<high)].astype(int)-low
            state[local_zero]=3
            bad=np.searchsorted(t.dates,invalid.get(code,[]))
            local_bad=bad[(bad>=low)&(bad<high)]-low
            state[local_bad]=2
            breaks=np.r_[0,np.flatnonzero(np.diff(state)!=0)+1,len(state)]
            for a,b in zip(breaks[:-1],breaks[1:],strict=True):
                v=int(state[a])
                counts[GAP_STATES[v]]+=int(b-a)
                if v:
                    records.append([v,int(a)+low,int(b-1)+low])
        rows.append([first,last,periods,records])
    return dict(row_order="stock_index",date_index="full_native_calendar (zero-based)",
                row_schema=["first_native_record","last_native_record","era_valid","nonvalid_interior_runs"],
                era_order=[name for _,_,name in eras],era_schema=["first_valid","last_valid","valid_count"],
                interval_schema=["status","first_inclusive","last_inclusive"],status_codes=GAP_STATES,
                scope="Interior of documented observed native range within formal sessions only; observed ends are not listing/delisting dates.",
                excluded_temporal_range="Outside observed endpoints, lifecycle is not inferred from missing native observations.",
                counts=dict(counts),rows=rows)
