"""Freeze every used stock's day-by-day exit features before opening outcome execution."""
from collections import deque
from hashlib import sha256
from struct import Struct
import io
import math
import os

import numpy as np

from acct_inputs import candidate_rows, calendar_maps, module_refs
from stage_a import ForwardAdjust

DAY=Struct("<iiiiifII")
EXITS=np.dtype([("s1","u1"),("yellow_below","u1")])
ST={}
UNKNOWN=2


def init(state):
    cmap,_=calendar_maps(state)
    ST.update(index=cmap,offset=len(state["calendar"])-len(state["dates"]),n=len(state["dates"]),actions=state["actions"])
    module_refs()[0].install_guard("compute")


def stream(arg):
    e,candidates,expected=arg
    code=e["code"]
    projected=candidate_rows(code,candidates)
    if not projected:
        return code,projected,None,0
    core=ST["index"]
    cutoff=ST["offset"]
    facts=np.empty(ST["n"],dtype=EXITS)
    facts["s1"].fill(UNKNOWN)
    facts["yellow_below"].fill(UNKNOWN)
    inp,_=module_refs()
    path=inp.ROOT/(code+".day")
    action=ForwardAdjust(ST["actions"].get(code,[]))
    high60,low60,vol5=deque(maxlen=60),deque(maxlen=60),deque(maxlen=5)
    closes=np.full(e["legal_records"],np.nan)
    n=0
    last=0
    data_sha,date_sha=sha256(),sha256()
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    with io.FileIO(fd,"rb",closefd=True) as source:
        if inp.identity(os.fstat(source.fileno()))!=e["identity"]:
            raise ValueError("native profile identity changed before Stage A")
        for index in range(e["legal_records"]):
            raw=source.read(DAY.size)
            if len(raw)!=DAY.size or source.tell()!=(index+1)*DAY.size:
                raise ValueError("native D feature stream crossed its 32-byte record limit")
            day,o,h,l,c,_,v,_=DAY.unpack(raw)
            if not (last<day<=20231231 and (index!=0 or day==e["first_legal_date"])):
                raise ValueError("native D stream boundary changed")
            last=day
            data_sha.update(raw); date_sha.update(raw[:4])
            p=core.get(day)
            if p is None or not (l>0 and h>=max(o,c) and min(o,c)>=l):
                continue
            factor=action.advance(day,c*.01)
            if v<=0:
                continue
            adj_c=c*.01*factor
            high60.append(h*.01*factor);low60.append(l*.01*factor)
            vol5.append(v)
            closes[n]=adj_c
            n+=1
            if p<cutoff or not math.isfinite(adj_c):
                continue
            pos=p-cutoff
            if n>=114:
                yellow=sum(np.mean(closes[n-k:n]) for k in (14,28,57,114))/4.
                facts["yellow_below"][pos]=int(adj_c<yellow)
            if len(vol5)==5:
                vr5=v/(sum(vol5)/5.)
                bearish=c<o
                if vr5<2.:
                    facts["s1"][pos]=0
                elif bearish:
                    facts["s1"][pos]=1
                elif len(high60)==60:
                    hi,lo=max(high60),min(low60)
                    if hi>lo:
                        adj_o=o*.01*factor
                        adj_h,adj_l=high60[-1],low60[-1]
                        width=adj_h-adj_l
                        upper=(adj_h-max(adj_o,adj_c))/width if width else 0.
                        facts["s1"][pos]=int((adj_c-lo)/(hi-lo)>=.75 and upper>=.45)
        if (source.tell()!=e["valid_prefix_bytes"] or last!=e["last_legal_date"] or date_sha.hexdigest()!=e["date_header_sha256"]
                or data_sha.hexdigest()!=expected or inp.identity(os.fstat(source.fileno()))!=e["identity"]):
            raise ValueError("Stage A native source, byte or key identity mismatch")
    return code,projected,facts,e["valid_prefix_bytes"]
