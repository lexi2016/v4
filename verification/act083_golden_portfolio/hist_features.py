"""D-only profile features for admitted golden events. ACT082 owns tactic flags."""
from bisect import bisect_left,bisect_right,insort
from collections import deque
from hashlib import sha256
from struct import Struct
import io
import math
import os

import numpy as np

from hist_inputs import SIG_DTYPE, module_refs
from bound import calendar_maps
from stage_a import Weekly,ForwardAdjust,emastep,relation
from golden import nominal_daily_limit,qualify

WORK={}
DAY=Struct("<iiiiifII")
NAN=float("nan")


class WeeklyValues(Weekly):
    def __init__(self):
        super().__init__()
        self.closed_w=self.closed_y=NAN

    def close_week(self):
        super().close_week()
        self.closed_w=float(self.ema2) if math.isfinite(self.last) else NAN
        self.closed_y=sum(np.mean(self.closes[-n:]) for n in (14,28,57,114))/4. if len(self.closes)>=114 else NAN


def init(state):
    idx,ordinals=calendar_maps(state)
    WORK.update(idx=idx,ordinals=ordinals,offset=len(state["calendar"])-len(state["dates"]),
                market=state["breadth_bucket"],actions=state["actions"])
    module_refs()[0].install_guard("compute")


def evaluate(payload):
    e,tape,expected=payload
    statuses=np.zeros(len(tape),np.uint8)
    hits={}
    for j,row in enumerate(tape):
        d,daily,rank=map(int,(row["d"],row["daily"],row["rank"]))
        val,mask,_=qualify(row["flags"],daily,int(WORK["market"][d]),rank)
        statuses[j]=val
        if val==1:
            hits[d]=mask,rank,daily,int(row["weekly"])
    if not hits:
        return e["code"],tape["d"],statuses,np.zeros(0,SIG_DTYPE),0
    code=e["code"]
    inp,_=module_refs()
    path=inp.ROOT/(code+".day")
    actions=ForwardAdjust(WORK["actions"].get(code,[]))
    weekly=WeeklyValues()
    prices=[]; prior_vol=deque(maxlen=5); amount_window=deque(maxlen=20)
    highs=deque(maxlen=30); lows=deque(maxlen=30); limitup=deque(maxlen=30)
    order=[]; selected=[]
    w1=w2=None
    k=d0=50.
    physical=sha256(); date_hash=sha256()
    before=0
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    with io.FileIO(fd,"rb",closefd=True) as f:
        if inp.identity(os.fstat(f.fileno()))!=e["identity"]:
            raise ValueError("profile source identity mismatch")
        for pos in range(e["legal_records"]):
            raw=f.read(DAY.size)
            if len(raw)!=DAY.size or f.tell()!=(pos+1)*DAY.size:
                raise ValueError("unbuffered legal Stage A byte cap crossed")
            day,ro,rh,rl,rc,amount,v,_=DAY.unpack(raw)
            if not before<day<=20231231 or (pos==0 and day!=e["first_legal_date"]):
                raise ValueError("profile date/cutoff mismatch")
            before=day
            physical.update(raw); date_hash.update(raw[:4])
            idx=WORK["idx"].get(day)
            if idx is None or not (rl>0 and rh>=max(ro,rc) and min(ro,rc)>=rl):
                continue
            factor=actions.advance(day,rc*.01)
            if v<=0:
                continue
            c,h,l=(x*.01*factor for x in (rc,rh,rl))
            prior=prices[-1] if prices else NAN
            old_w=w2
            w_rel=weekly.advance(WORK["ordinals"][day],c)
            prices.append(c); highs.append(h); lows.append(l)
            limitup.append(bool(prior>0 and math.isfinite(c) and rc==rh and c/prior-1>=nominal_daily_limit(day,code)-.005))
            amount_window.append((idx,amount))
            prior_vol.append(v)
            j=NAN
            if math.isfinite(c):
                w1=emastep(w1,c); w2=emastep(w2,w1)
                insort(order,c)
                if len(prices)>750:
                    order.pop(bisect_left(order,prices[-751]))
                if len(prices)>=9:
                    ub,lb=max(list(highs)[-9:]),min(list(lows)[-9:])
                    if ub>lb:
                        s=100.*(c-lb)/(ub-lb)
                        k=(2.*k+s)/3.; d0=(2.*d0+k)/3.; j=3.*k-2.*d0
            sd=idx-WORK["offset"]
            if sd not in hits:
                continue
            mask,rank,daily,reference_wk=hits[sd]
            y=sum(np.mean(prices[-w:]) for w in (14,28,57,114))/4.
            old_y=sum(np.mean(prices[-w-1:-1]) for w in (14,28,57,114))/4.
            lo,hi=bisect_left(order,c),bisect_right(order,c)
            p=(lo+.5*(hi-lo))/750.
            if not (len(order)==750 and p>=0 and (int(p>=1/3)+int(p>=2/3))==rank and relation(w2,y)==daily==1
                    and w_rel==reference_wk and len(amount_window)==20 and amount_window[0][0]==idx-19
                    and all(math.isfinite(a) and a>0 for _,a in amount_window)):
                raise ValueError(f"{code} locked D feature did not match ACT082")
            liquid=sum(a for _,a in amount_window)/20.
            if liquid<50_000_000:
                raise ValueError("inherited BASE50 candidate failed actual rebinding")
            slope=(w2/y-1.)-(old_w/old_y-1.)
            advance=max(0.,max(a/min(b)-1. for a,b in zip(list(highs)[1:],[list(lows)[:i] for i in range(1,30)],strict=True)))
            selected.append((sd,mask,rank,w_rel,sum(limitup),liquid,slope,v/(sum(prior_vol)/5.),(h-l)/c,
                             p,w2,y,j,weekly.closed_w,weekly.closed_y,advance,l,rl*.01))
        if (f.tell()!=e["valid_prefix_bytes"] or inp.identity(os.fstat(f.fileno()))!=e["identity"]
                or before!=e["last_legal_date"] or date_hash.hexdigest()!=e["date_header_sha256"]
                or physical.hexdigest()!=expected):
            raise ValueError("Stage A report features use different source bytes")
    if len(selected)!=len(hits):
        raise ValueError(f"{code} did not emit every confirmed candidate")
    return code,tape["d"],statuses,np.array(selected,dtype=SIG_DTYPE),e["valid_prefix_bytes"]
