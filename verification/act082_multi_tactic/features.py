"""Physical single-record historical feature lane for ACT082."""
from bisect import bisect_left, bisect_right, insort
from collections import deque
from hashlib import sha256
from struct import Struct
import io
import math
import os

import numpy as np

from inputs import EPS_DATE, FROZEN_DTYPE, ForwardAdjust, Weekly, calendar_maps, emastep, module_refs, relation
from rules import FIELDS, lane_grammar, rank_bucket

WORK = {}
DAY = Struct("<iiiiifII")
NAN = float("nan")
MOVING = (3, 5, 6, 10, 12, 14, 20, 24, 28, 57, 60, 114)


def init(state):
    calendar, ordinals = calendar_maps(state)
    WORK.update(idx=calendar, ordinals=ordinals, actions=state["actions"],
                offset=len(state["calendar"])-len(state["dates"]))
    module_refs()[0].install_guard("compute")


def stream(e):
    inp,_ = module_refs()
    raw_hash, dates_hash = sha256(),sha256()
    feature_rows = []
    b = {name:np.full(e["legal_records"],NAN) for name in FIELDS}
    b.update(new_high20=np.zeros(e["legal_records"],bool), prior25_pit=np.zeros(e["legal_records"],bool))
    w_state = Weekly()
    adjust = ForwardAdjust(WORK["actions"].get(e["code"],[]))
    amount_window = deque(maxlen=20)
    sorted_c = []
    ema1=ema2=None
    k=d=50.
    i=0
    previous_day=0
    path=inp.ROOT/(e["code"]+".day")
    fd=os.open(path,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW)
    with io.FileIO(fd,"rb",closefd=True) as f:
        if inp.identity(os.fstat(f.fileno())) != e["identity"]:
            raise ValueError("historical file changed before looping")
        for pos in range(e["legal_records"]):
            bar=f.read(DAY.size)
            if len(bar)!=DAY.size or f.tell()!=(pos+1)*DAY.size:
                raise ValueError("unbuffered 32-byte cap failed")
            t,o,h,l,c,amount,volume,_=DAY.unpack(bar)
            if not previous_day<t<=EPS_DATE or (pos==0 and t!=e["first_legal_date"]):
                raise ValueError("historical record order/cutoff changed")
            previous_day=t
            raw_hash.update(bar)
            dates_hash.update(bar[:4])
            ix=WORK["idx"].get(t)
            if ix is None or not (l>0 and h>=max(o,c) and min(o,c)>=l):
                continue
            f_adj=adjust.advance(t,c*.01)
            if volume<=0:
                continue
            for field,x in zip(("o","h","l","c"),(o,h,l,c),strict=True):
                b[field][i]=x*.01*f_adj
            b["v"][i]=volume
            cc=b["c"][i]
            wk=w_state.advance(WORK["ordinals"][t],cc)
            if i and b["c"][i-1]>0:
                b["pct"][i]=(cc/b["c"][i-1]-1.)*100
            if i>=4:
                b["vr5"][i]=volume/float(np.mean(b["v"][i-4:i+1]))
            if math.isfinite(cc):
                ema1=emastep(ema1,cc)
                ema2=emastep(ema2,ema1)
                b["w"][i]=ema2
                width=b["h"][i]-b["l"][i]
                b["upper"][i]=(b["h"][i]-max(b["o"][i],cc))/width if width else 0.
                b["body"][i]=abs(cc-b["o"][i])/width if width else 0.
                if i>=8:
                    hi,lo=max(b["h"][i-8:i+1]),min(b["l"][i-8:i+1])
                    if hi>lo:
                        rsv=100.*(cc-lo)/(hi-lo)
                        k=(2.*k+rsv)/3.
                        d=(2.*d+k)/3.
                        b["j"][i]=3.*k-2.*d
                # Historical feature components required for future causal windows
                # are updated here before the next bounded record is read.
                avg={n:np.mean(b["c"][i+1-n:i+1]) for n in MOVING if i+1>=n}
                b["bbi"][i]=sum(avg.get(n,NAN) for n in (3,6,12,24))/4.
                b["y"][i]=sum(avg.get(n,NAN) for n in (14,28,57,114))/4.
                for n in (5,10,20,60):
                    b[f"ma{n}"][i]=avg.get(n,NAN)
                if i>=20:
                    b["new_high20"][i]=cc>max(b["h"][i-20:i])
                insort(sorted_c,cc)
                if i>=750:
                    sorted_c.pop(bisect_left(sorted_c,b["c"][i-750]))
            amount_window.append((ix,amount))
            if (ix>=WORK["offset"] and len(amount_window)==20 and amount_window[0][0]==ix-19
                    and all(math.isfinite(a) and a>0. for _,a in amount_window)
                    and sum(a for _,a in amount_window)>=20*50_000_000):
                if i>=25 and b["pct"][i]>=3.5 and b["vr5"][i]>=1.3:
                    peak=np.maximum.accumulate(b["h"][i-25:i-1])
                    b["prior25_pit"][i]=np.any(1.-b["l"][i-24:i]/peak>=.15)
                p=NAN
                if i>=749 and math.isfinite(cc):
                    lt,le=bisect_left(sorted_c,cc),bisect_right(sorted_c,cc)
                    p=(lt+.5*(le-lt))/750.
                flags=lane_grammar(b,i,wk)
                feature_rows.append((ix-WORK["offset"],rank_bucket(p),relation(b["w"][i],b["y"][i]),wk,flags))
            i+=1
        if (f.tell()!=e["valid_prefix_bytes"] or inp.identity(os.fstat(f.fileno()))!=e["identity"]
                or previous_day!=e["last_legal_date"] or dates_hash.hexdigest()!=e["date_header_sha256"]):
            raise ValueError("admitted historical byte identity changed")
    return np.array(feature_rows,dtype=FROZEN_DTYPE), {
        "code":e["code"],"bytes":e["valid_prefix_bytes"],"raw_sha256":raw_hash.hexdigest(),
        "date_keys_sha256":dates_hash.hexdigest(),"last_observed":previous_day,
    }
