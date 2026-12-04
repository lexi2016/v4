"""Exact 4-byte date probes, verified 32-byte body ranges and native GBBQ."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import ast
import hashlib
import io
import json
import os
import struct
from pathlib import Path

import numpy as np

import source112 as src
N=src.native
TODAY={20261203,20261204}
I=struct.Struct("<I")
RAW_GBBQ_SHA="92bee627d84a8a8f900e5fb9b911188d346c11eb4e672dbce94e1ae7a670a5a0"


def source_identity(fd,entry):
    N.require(N.identity(os.fstat(fd))==entry["identity"],"native identity drift: "+entry["code"])


def exact_open(entry):
    file=N.NATIVE/entry["relative_path"]
    N.require(file.parent==N.NATIVE and file.name==entry["code"]+".day" and file.resolve()==file,
              "native path alias")
    fd=os.open(file,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        source_identity(fd,entry)
    except BaseException:
        os.close(fd)
        raise
    return fd


def scan_one(e,cutoff):
    """Date-field bytes only; fail before any OHLCV if a legal range is irregular."""
    count=e["full_container_rows"]
    lo=e["start_row_inclusive"]
    old_end=e["end_row_exclusive"]
    N.require(0<=lo<old_end<=count and e["identity"][2]==32*count and cutoff>=src.WARM,
              "invalid source slice")
    stats=Counter()
    digest=hashlib.sha256()
    hist=hashlib.sha256()
    mem={}
    dates=[]
    fd=exact_open(e)
    try:
        def date_head(row,kind):
            N.require(0<=row<count,"date probe outside source identity")
            if row not in mem:
                raw=os.pread(fd,4,32*row)
                N.require(len(raw)==4,"short date header")
                day=I.unpack(raw)[0]
                mem[row]=raw,day
                stats[kind+"_date_headers"]+=1
                if day>src.CUT:
                    stats["forbidden_period_header_only"]+=1
                if day in TODAY:
                    stats["today_date_header_only"]+=1
            return mem[row]
        if cutoff==src.WARM:
            stop=old_end
            next_date=None
        else:
            left,right=old_end,count
            while left<right:
                mid=(left+right)//2
                if date_head(mid,"binary")[1]<=cutoff:
                    left=mid+1
                else:
                    right=mid
            stop=left
            next_date=date_head(stop,"boundary")[1] if stop<count else None
            N.require(next_date is None or next_date>cutoff,"native 2025/2026 boundary")
        previous=0
        for ix in range(lo,stop):
            raw,day=date_head(ix,"admitted")
            N.require(previous<day<=cutoff,"non-monotone/forbidden date in proposed legal body")
            if ix<old_end:
                hist.update(raw)
            else:
                N.require(day>=src.START,"OOS header before start")
            digest.update(raw)
            previous=day
            dates.append(day)
        N.require((dates[0],dates[old_end-lo-1],hist.hexdigest())==
                   (e["first_admitted_date"],e["last_signed_date"],e["admitted_date_key_sha256"]),
                   "signed warmup date proof drift")
        source_identity(fd,e)
    finally:
        os.close(fd)
    return dict(code=e["code"],board=e["board"],identity=e["identity"],relative_path=e["relative_path"],
        start=lo,stop=stop,warm_stop=old_end,first=dates[0],last=dates[-1],
        first_excluded_header=next_date,records=len(dates),legal_date_sha256=digest.hexdigest(),
        warmup_body_sha256=e["subrange_sha256"],header_tally=dict(stats)),dates


def index(e,warm,workers):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        all_rows=list(pool.map(lambda x:scan_one(x,src.CUT),e))
    bdays=Counter()
    all_names={}
    for row,days in all_rows:
        for day in days:
            if day>src.WARM:
                all_names.setdefault(day,Counter())[row["board"]]+=1
        bdays.update(row["header_tally"])
    clock=sorted(all_names)
    if clock:
        N.require(clock[0]==src.START and clock[-1]==src.CUT,"native OOS calendar missing required endpoints")
    years=Counter(d//10000 for d in clock)
    N.require(years=={2024:242,2025:243},"mainland OOS session-count mismatch")
    N.require(all(date.fromisoformat(str(day)).weekday()<5 and all_names[day]["MAIN"]>0 and
                  all_names[day]["GEM"]>0 and all_names[day]["STAR"]>0 and
                  all_names[day]["BJ"]>0 for day in clock),"isolated/spurious native market date")
    return dict(task="ACT-112R1",date_source="same-generation native headers with market agreement",
                date_index=warm+clock,entries=[row for row,_ in all_rows],evaluation_day_counts=dict(years),
                header_only_by_method=dict(bdays),native_ohlcv_body_bytes=0,
                oos_numeric_ohlcv_reads=0,
                oos_date_header_board_counts={d:dict(all_names[d]) for d in clock})


def bounded_body(row,k,*,cutoff,nonce):
    """Physical proof is complete before issuing the quote-body syscall."""
    lo,hi=row["start"],row["stop"]
    N.require(lo<hi and row["last"]<=cutoff and 32*hi<=row["identity"][2],
              "unproven OHLCV range")
    if hi>row["warm_stop"]:
        N.require(nonce and src.NONCE.is_file() and
            (hi==row["identity"][2]//32 or row["first_excluded_header"]>cutoff),
            "formal token/after-cutoff proof absent")
    fd=exact_open(row)
    try:
        body=N.exact(fd,32*(hi-lo),32*lo)
        source_identity(fd,row)
    finally:
        os.close(fd)
    old=32*(row["warm_stop"]-lo)
    N.require(src.sha(body[:old])==row["warmup_body_sha256"],"signed warmup OHLCV drift")
    typed=np.frombuffer(body,dtype=k.NATIVE)
    key=typed["date"]
    N.require((int(key[0]),int(key[-1]),len(key))==(row["first"],row["last"],hi-lo) and
              src.sha(key.tobytes())==row["legal_date_sha256"] and (np.diff(key)>0).all(),
              "body/date authority mismatch")
    return typed,len(body)


def bounded_gbbq(code,gbbq,cutoff,receipt):
    """Use the original authenticated byte parser; pin its exact record identity."""
    pin=receipt["GBBQ"]
    N.require(gbbq.name==RAW_GBBQ_SHA+".gbbq" and gbbq.resolve()==gbbq and
              N.identity(gbbq.stat())==pin["identity"],"raw GBBQ identity")
    tree=ast.parse(code)
    decl=[d for d in tree.body if isinstance(d,ast.FunctionDef) and d.name=="gbbq_index"]
    N.require(len(decl)==1,"ACT078 original GBBQ parser not uniquely located")
    ns=dict(__import__("sys").modules["act078_inputs"].__dict__)
    ns["CUT"]=cutoff
    exec(compile(ast.Module(body=decl,type_ignores=[]),"<authenticated ACT078 GBBQ reader>", "exec"),ns)
    out,e=ns["gbbq_index"]()
    N.require(e["source_sha256_from_binding"]==RAW_GBBQ_SHA and e["parser_sha256"]==pin["parser_sha256"]
              and e["identity"]==pin["identity"] and e["source_records"]==pin["source_records"]
              and e["numeric_future_event_decode_records"]==0 and e["sources_using_other_categories"]==0
              and all(v[0]<=cutoff for seq in out.values() for v in seq),
              "GBBQ admitted source/effective-date conditions")
    if cutoff==src.WARM:
        N.require(e["admitted_clear_record_sha256"]==pin["admitted_clear_record_sha256"],
                  "historical GBBQ content differs from authenticated ACT078")
    e["gbbq_post_2025_records_dropped"]=e["counts"].get("post_cutoff_date_only_records",0) if cutoff==src.CUT else None
    e["forbidden_future_numeric_term_bytes_read"]=0
    return out,e
