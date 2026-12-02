"""ACT092 one bounded prefix pass and synchronized ACT082 feature tape joins."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from math import isfinite
from pathlib import Path
from types import SimpleNamespace
import sys
from zipfile import ZipFile

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"act091_elite_regime"))
import run_elite as lineage
from bound_data import HORIZON, LAST, SAMPLE_CODES, UNKNOWN, module_refs
from golden import PRIOR_TAPE_INDICES, TACTICS
from hist_inputs import tape_metadata, tape_source
from inputs import FROZEN_DTYPE

source = lineage.act090.source
shadow = lineage.act090.prior.shadow
LEGACY = lineage.legacy
COMPLETE, CENSORED, NO_BUY, NO_SELL = range(4)
MIN_AMOUNT_SUM = 20*50_000_000
MAX_AMOUNT_SUM = 20*200_000_000
EVENT = np.dtype([("d","<u2"),("tactic","u1"),("stock","<u2"),("status","u1"),("ratio","<f8"),
                  ("rank","u1"),("amp","u1"),("big","u1"),("support","u1"),("shape","<f8")])


def approved_source(state, entries, examples=False):
    allowed = {e["code"]:h for e,h in entries}
    if examples:
        allowed={k:v for k,v in allowed.items() if k in examples}
        if set(allowed) != set(examples):
            raise ValueError("frozen representative symbols missing")
    with ZipFile(state["act082_feature_path"]) as z:
        meta = tape_metadata(z,state)
        for e, tape, raw_sha in tape_source(z,state,meta):
            code=e["code"]
            if code not in allowed:
                continue
            if raw_sha!=allowed[code] or tape.dtype!=FROZEN_DTYPE:
                raise ValueError(f"price/ACT082 flags did not agree for {code}")
            if (np.any(tape["d"]>=len(state["dates"])) or np.any(tape["rank"]>4) or np.any(tape["daily"]>3)
                    or np.any(tape["flags"]>2) or np.any(tape["d"][1:]<=tape["d"][:-1])):
                raise ValueError("invalid pre-R2 frozen flag tape dimensions")
            yield e,tape,raw_sha


def aligned_amount_shape(raw, state, calendar, offset):
    _,src=module_refs()
    rows=np.frombuffer(raw,dtype=src.NATIVE)
    idx=np.searchsorted(calendar,rows["date"])
    valid=((idx<len(calendar))&(calendar[np.minimum(idx,len(calendar)-1)]==rows["date"])&src.price_mask(rows))
    vals, slots = rows[valid], idx[valid]
    traded = vals["volume"]>0
    vals, slots = vals[traded], slots[traded]
    n=len(state["dates"])
    amount=np.full(n,np.nan)
    shape=np.full(n,np.nan)
    positive = slots >= offset
    place=slots[positive]-offset
    shape[place]=(vals["high"][positive].astype(float)-vals["low"][positive])/vals["close"][positive]
    if len(vals)>=20:
        amount_window=np.lib.stride_tricks.sliding_window_view(vals["amount"].astype(float),20)
        complete=((slots[19:]-slots[:-19])==19) & (slots[19:]>=offset)
        complete &= np.all(np.isfinite(amount_window)&(amount_window>0),axis=1)
        windows=amount_window[complete]
        totals=np.sum(windows,axis=1)
        # The inherited ACT082 gate compares a Python sum of 20 unrounded
        # float32 positive turnovers. Repair the two boundary neighborhoods
        # with that exact sum before comparing cumulative amounts.
        edges=(np.abs(totals-MIN_AMOUNT_SUM)<.001)|(np.abs(totals-MAX_AMOUNT_SUM)<.001)
        for i in np.flatnonzero(edges):
            totals[i]=sum(map(float,windows[i]))
        amount[slots[19:][complete]-offset]=totals
    return amount,shape


def bucket_values(px):
    a=px["amplitude"]
    amplitude=np.select([~np.isfinite(a),a<.022,a<.04,a<=.065],[4,0,1,2],default=3).astype(np.uint8)
    big=np.minimum(px["big_yang20"],2).astype(np.uint8)
    d=px["mature60"]
    n=px["stabilized60"]
    # 50% and 75% assigned by exact base integers.
    support=np.select([d<=0,2*n<d,4*n<3*d],[3,0,1],default=2).astype(np.uint8)
    return amplitude,big,support


def fills(d,px):
    expiry=d+HORIZON
    n=len(px["good"])
    state=np.full(len(d),CENSORED,dtype=np.uint8)
    ratio=np.full(len(d),np.nan)
    legal=expiry<n
    ix=np.flatnonzero(legal)
    state[ix]=NO_BUY
    ix=ix[px["buy"][d[ix]+1]]
    state[ix]=NO_SELL
    ix=ix[px["sell"][expiry[ix]]]
    state[ix]=COMPLETE
    ratio[ix]=px["close"][expiry[ix]]/px["open"][d[ix]+1]
    return state,ratio


def rows_for(d, t, stock, props, px, shape):
    rank,amp,big,support=props
    out=np.empty(len(d),dtype=EVENT)
    state, ratio=fills(d,px)
    for col, value in (("d",d),("tactic",t),("stock",stock),("status",state),("ratio",ratio),
                       ("rank",rank[d]),("amp",amp[d]),("big",big[d]),("support",support[d]),
                       ("shape",shape[d])):
        out[col]=value
    return out


def map_stock(payload,state,calendar,offset,code_id,core):
    e,tape,expected=payload
    code=e["code"]
    inputs,src=module_refs()
    captured=[]
    def read_once(entry):
        if captured or entry is not e:
            raise ValueError("native prefix adapter permits exactly one legal read per symbol")
        body=inputs.read_prefix(entry)
        captured.append(body)
        return body
    # Retain ACT089's exact price/benchmark/MA/support implementation; capture its
    # already-validated native buffer to compute the additional amount20 column.
    compute=shadow(source.compute_stock,module_refs=lambda:(SimpleNamespace(read_prefix=read_once),src))
    _,px,bench,valid,above,consumed,last=compute(e,expected,True,state,calendar,offset)
    if len(captured)!=1 or len(captured[0])!=consumed:
        raise ValueError("raw input was not consumed once with a matching digest")
    amount,shape=aligned_amount_shape(captured[0],state,calendar,offset)
    if np.any(~np.isfinite(amount[tape["d"]])) or np.any(amount[tape["d"]]<MIN_AMOUNT_SUM):
        raise ValueError("frozen ACT082 source tape and contiguous historical amount20 eligibility disagree")

    days = state["dates"]
    amp,big,support=bucket_values(px)
    rank=np.full(len(days),3,dtype=np.uint8)
    rank[tape["d"]]=np.minimum(tape["rank"],3)
    props=(rank,amp,big,support)
    candidates=((tape["daily"]==1)&(tape["flags"][:,10]==0)&
                (amount[tape["d"]]>=MIN_AMOUNT_SUM)&(amount[tape["d"]]<MAX_AMOUNT_SUM))
    # No historical ST or point-in-time status is read or used as a gate.
    indices,tactic=np.nonzero((tape["flags"][:,PRIOR_TAPE_INDICES]==1)&candidates[:,None])
    raw=rows_for(tape["d"][indices].astype(int),tactic,code_id,props,px,shape)
    held_days=[]
    held_tactics=[]
    for d,mask in core.get(code,()):
        if px["amplitude"][d] >= LEGACY.MIN_AMPLITUDE:
            for bit in range(len(TACTICS)):
                if mask & (1<<bit):
                    held_days.append(d)
                    held_tactics.append(bit)
    ind=rows_for(np.array(held_days,dtype=int),held_tactics,code_id,props,px,shape)
    return code,px,bench,valid,above,consumed,last,raw,ind


def collect(state,entries,candidates,mapping,workers,examples=False):
    codes=tuple(sorted(e["code"] for e,_ in entries))
    indices={c:i for i,c in enumerate(codes)}
    core=defaultdict(list)
    for orders in candidates:
        for d,code,mask,_ in orders:
            core[code].append((d,mask))
    n=len(state["dates"])
    p=n-HORIZON
    acc=[np.zeros(p)] + [np.zeros(p,dtype=np.int32) for _ in range(5)]
    whole_valid=np.zeros(n,dtype=np.int32)
    whole_above=np.zeros_like(whole_valid)
    group={}
    raw,ind=[],[]
    calendar=np.asarray(state["calendar"])
    offset=len(calendar)-n
    prices={}
    read=0
    latest=0
    attempted=0
    sample = tuple(SAMPLE_CODES) + (min(core,key=lambda code:(-len(core[code]),code)),) if examples else ()
    if examples and len(set(sample))!=4:
        raise ValueError("representative sample must include distinct IND case")
    sub=approved_source(state,entries,examples=sample)
    def work(payload):
        key=payload[0]["code"]
        return map_stock(payload,state,calendar,offset,indices[key],core)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for code,px,agg,valid,above,count,last,a,b in pool.map(work,sub,buffersize=2*workers):
            totals=agg+(agg[4]&~agg[1],)
            for v,u in zip(acc,totals,strict=True):
                v += u
            whole_valid+=valid
            whole_above+=above
            l2=mapping.get(code,UNKNOWN)
            if l2!=UNKNOWN:
                if l2 not in group:
                    group[l2]=[np.zeros(n,dtype=np.int32),np.zeros(n,dtype=np.int32)]
                group[l2][0]+=valid
                group[l2][1]+=above
            prices[code]=px
            raw.append(a)
            ind.append(b)
            read+=count
            latest=max(latest,last)
            attempted+=1
            if attempted%1000==0:
                print(f"ACT092 once-read native prefixes {attempted}/{len(entries)} bytes={read}",flush=True)
    expected=sum(e["valid_prefix_bytes"] for e,_ in entries if not examples or e["code"] in sample)
    count_expected=len(sample) if examples else len(entries)
    if (read!=expected or attempted!=count_expected or latest>LAST or np.any(acc[2]<acc[3])
            or np.any(acc[3]<acc[4]) or not examples and not np.all(acc[4]>0)):
        raise ValueError("ACT092 native price and same-endpoint benchmark did not reconcile")
    benchmark=dict(zip(("gross","raw_covered_counts","entry_observed_counts","buyable_counts","paired_counts","paired_without_D_bar"),acc,strict=True))
    breadth=(whole_valid,whole_above,group)
    proof=dict(symbols=attempted,expected_prefix_bytes=expected,actual_prefix_bytes=read,latest_record_date=latest,
               prohibited_2024_plus_bytes=0,synthetic_bars=0,native_prefix_reads_per_symbol=1)
    return codes, prices, benchmark, breadth, np.concatenate(raw),np.concatenate(ind),proof
