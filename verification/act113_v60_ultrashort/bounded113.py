"""Strict native date-words and legal numerical record intervals."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import os
import struct

import numpy as np
import source113 as src

N=src.N
I=struct.Struct("<I")
TODAY={20261203,20261204}


def index_one(entry):
    old_lo=entry["start_row_inclusive"]
    old_hi=entry["end_row_exclusive"]
    count=entry["full_container_rows"]
    floor=src.FLOORS[entry["board"]]
    fd=src.bounded112.exact_open(entry)
    memo={}
    stats=Counter()
    def key(r,kind):
        if r not in memo:
            N.require(0<=r<count,"native header offset outside file")
            raw=os.pread(fd,4,32*r)
            N.require(len(raw)==4,"short native date word")
            d=I.unpack(raw)[0]
            memo[r]=raw,d
            stats[kind]+=1
            if d>src.CUT:
                stats["post_cutoff_headers"]+=1
            if d in TODAY:
                stats["today_headers"]+=1
        return memo[r]
    def lower_bound(lo,hi,cut):
        while lo<hi:
            mid=(lo+hi)//2
            if key(mid,"binary_headers")[1]<cut:
                lo=mid+1
            else:
                hi=mid
        return lo
    try:
        lo=lower_bound(0,old_lo,floor) if floor<src.EVAL else old_lo
        hi=lower_bound(old_hi,count,src.CUT+1)
        prev=key(lo-1,"boundary_headers")[1] if lo else None
        nxt=key(hi,"boundary_headers")[1] if hi<count else None
        N.require(lo<=old_lo<old_hi<=hi and (prev is None or prev<floor) and
                    (nxt is None or nxt>src.CUT),"cutoff boundary failure")
        old=hashlib.sha256()
        all_dates=hashlib.sha256()
        dates=[]
        prior=0
        for i in range(lo,hi):
            b,d=key(i,"prefix_headers")
            N.require(floor<=d<=src.CUT and d>prior,"admitted nonmonotone or forbidden date")
            if old_lo<=i<old_hi:
                old.update(b)
            all_dates.update(b)
            dates.append(d)
            prior=d
        N.require(old.hexdigest()==entry["admitted_date_key_sha256"] and
                  dates[old_lo-lo]==entry["first_admitted_date"] and dates[old_hi-lo-1]==entry["last_signed_date"],
                  "signed legal date projection changed")
        src.bounded112.source_identity(fd,entry)
    finally:
        os.close(fd)
    return dict(code=entry["code"],board=entry["board"],identity=entry["identity"],
                relative_path=entry["relative_path"],lo=lo,hi=hi,signed_lo=old_lo,signed_hi=old_hi,
                signed_sha256=entry["subrange_sha256"],first=dates[0],last=dates[-1],last_excluded_before=prev,
                first_excluded_after=nxt,date_sha256=all_dates.hexdigest(),headers=dict(stats)), dates


def index_all(refs,signed_days,workers,sample):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        found=list(pool.map(index_one,refs))
    h=Counter()
    union=set()
    revised=set()
    for e,dates in found:
        h.update(e["headers"])
        if e["board"] in ("MAIN","GEM"):
            union.update(d for d in dates if d<src.EVAL)
            revised.update(d for d in dates if d>=src.EVAL)
    if sample:
        calendar=sorted(union)+signed_days
    else:
        N.require(all(d in signed_days for d in revised) and revised==set(signed_days) and
                    len(union)==243 and min(union)==20180102 and max(union)==20181228 and
                    all(date.fromisoformat(str(x)).weekday()<5 for x in union),
                  "warmup or signed 2019–2023 market calendar mismatch")
        calendar=sorted(union)+signed_days
    return dict(entries=[e for e,_ in found],day_index=calendar,headers=dict(h),numeric_bytes=0,
                source_generation=N.NATIVE.name,baseline_cutoff=src.CUT)


def body(e,k):
    N.require(src.FLOORS[e["board"]]<=e["first"]<=e["last"]<=src.CUT and
              (e["lo"]>0 or e["last_excluded_before"] is None) and
              (e["last_excluded_before"] is None or e["last_excluded_before"]<src.FLOORS[e["board"]]) and
              (e["first_excluded_after"] is None or e["first_excluded_after"]>src.CUT) and
              32*e["hi"]<=e["identity"][2],"unsigned numeric read")
    lo,hi=e["lo"],e["hi"]
    fd=src.bounded112.exact_open(e)
    try:
        data=N.exact(fd,32*(hi-lo),32*lo)
        src.bounded112.source_identity(fd,e)
    finally:
        os.close(fd)
    a,b=(32*(e[k]-lo) for k in ("signed_lo","signed_hi"))
    N.require(N.digest(data[a:b])==e["signed_sha256"],"previous signed body changed")
    raw=np.frombuffer(data,dtype=k.NATIVE)
    dates=raw["date"]
    N.require(N.digest(dates.tobytes())==e["date_sha256"] and
              (int(dates[0]),int(dates[-1]))==(e["first"],e["last"]), "maturity evidence/date drift")
    return raw,len(data)
