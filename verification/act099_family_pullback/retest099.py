"""Prefix-causal first confirmation queue and explicit per-origin evidence."""
from hashlib import sha256
import json

import numpy as np


def tri_not(x):
    return None if x is None else not x


def tri_or(a,b):
    return True if a is True or b is True else False if a is False and b is False else None


def tri_and(a,b):
    return False if a is False or b is False else True if a is True and b is True else None


def compare(x,y,op):
    return bool(op(x,y)) if np.isfinite(x) and np.isfinite(y) else None


def confirmed(q,f,origin,now):
    if not origin<now<=origin+3:
        raise ValueError("confirmation index is outside original signal observation window")
    if not q["good"][now]:
        return None
    lo,dy,vr=f["low"][now],f["day_ret"][now],f["vr5"][now]
    le=lambda a,b:a<=b
    ge=lambda a,b:a>=b
    lt=lambda a,b:a<b
    pull=tri_or(compare(lo,f["low"][origin],le),compare(lo,f["W"][now],le))
    crash=tri_and(compare(dy,-.04,le),compare(vr,1.5,ge))
    strength=tri_or(compare(q["close"][now],f["Y"][now],ge),compare(vr,1.2,lt))
    return tri_and(tri_and(pull,tri_not(crash)),strength)


def prepare(raw,prices,facts,days):
    n=len(days)
    confirmation=[[] for _ in days]
    signals={}
    observed_first=[0,0,0]
    for d,rows in enumerate(raw):
        for rank,order in enumerate(rows):
            _,c,mask,shape=order
            q,f=prices[c],facts[c]
            trail=[]
            first=None
            for j in range(d+1,min(d+4,n)):
                value=confirmed(q,f,d,j)
                trail.append(value)
                if value is True:
                    first=j
                    observed_first[j-d-1]+=1
                    break
            key=(d,c)
            if key in signals:
                raise ValueError("duplicate original identity")
            strength=(float(q["close"][d+3])>float(q["open"][d+1])
                      if first is None and len(trail)==3 and all(x is False for x in trail)
                      and q["buy"][d+1] and q["good"][d+3] else None)
            signals[key]=dict(first=first,checks=trail,rank=rank,strength=strength)
            if first is not None and first+1<n:
                confirmation[first].append((d,rank,c,mask,shape))
    actual=[]
    admitted_origin={}
    overlap=[]
    for j,batch in enumerate(confirmation):
        seen=set()
        chosen=[]
        dropped=0
        for d,_,c,mask,shape in sorted(batch,key=lambda x:(x[0],x[1],x[2])):
            if c in seen:
                dropped+=1
                continue
            seen.add(c)
            chosen.append((j,c,mask,shape))
            admitted_origin[(j,c)]=d
        actual.append(chosen)
        overlap.append(dropped)
    return actual,admitted_origin,signals,dict(observed_first_by_offset=observed_first,duplicate_confirmations_by_day=overlap)


def freeze_digest(plans):
    return sha256(json.dumps(plans,ensure_ascii=False,sort_keys=False,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def raw_pairs(signals,prices,n):
    """Observation-only baseline comparisons keyed by the immutable original D and code."""
    res={}
    for (d,c),obs in signals.items():
        q=prices[c]
        pair=[]
        for approval in (d,obs["first"]):
            end=approval+11 if approval is not None else n
            if approval is None or approval+1>=n:
                kind="NO_APPROVAL_OR_BOUNDARY"
            elif not q["buy"][approval+1]:
                kind="OPEN_UNEXECUTABLE"
            elif end>=n:
                kind="H10_RIGHT_CENSORED"
            elif not q["sell"][end]:
                kind="TARGET_CLOSE_UNEXECUTABLE"
            else:
                kind="NOMINAL_PAIR"
                pair.append((approval,float(q["close"][end]/q["open"][approval+1])))
                continue
            pair.append((kind,None))
        res[(d,c)]=pair
    return res
