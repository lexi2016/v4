"""Candidate lineage inventory. Physically reads only four-byte native date words."""
import concurrent.futures
from collections import Counter, defaultdict
from datetime import datetime
from gzip import decompress
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from struct import Struct
from zoneinfo import ZoneInfo

USER = Path("/Users/lexi")
OWNER = USER/"Library/Application Support/com.lexi.v35.local/state/workspace/数据/runtime/cache/data_layer_daily_formula_increment_update_v1"
OLD = OWNER/"native_archive_members/a56c962378a5d3dd86a90186cc830ee6c8fd968557ce6eddeb310d203c5ff3c0"
CAS = OWNER/"native_daily_history"
ACT106 = USER/"Desktop/待删除文件夹/ACT106_FULL_A_BJ_ST_HKC_HIST_UNIVERSE_AUDIT_20261203/output/ACT106_FULL_A_BJ_ST_HKC_HIST_UNIVERSE_AUDIT_20261203.json.gz"
ACT106_SHA = "19376e02159f44cb031c6bc3cbd770db56f41d79dd0106669845526bc41dbbfe"
FILE = re.compile(r"([0-9]{6}\.(?:SH|SZ|BJ))\.([a-f0-9]{64})\.day")
DAY = Struct("<I")
RUN = Path(__file__).resolve().parents[3]
OUT = RUN/"output/ACT116_NATIVE_DATES_CANDIDATE.json"
START = 20250102
CUT = 20261203
SPLIT = 20261019


def disk_identity(stamp):
    return [stamp.st_dev,stamp.st_ino,stamp.st_size,stamp.st_mtime_ns]


def probe(path, identity, floor):
    assert path.resolve()==path and path.name.endswith(".day")
    current = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    count=identity[2]//32
    stats=Counter()
    recovery={}
    newest_dates=[]
    old=[]
    def word(r):
        if r not in recovery:
            assert 0<=r<count
            value=os.pread(current,4,32*r)
            assert len(value)==4
            record,=DAY.unpack(value)
            stats["dates_total"]+=1
            if record>CUT:
                stats["post_cutoff_date_words"]+=1
            recovery[r]=record
        return recovery[r]
    try:
        assert count>0 and count*32==identity[2] and disk_identity(os.fstat(current))==identity
        first,last=word(0),word(count-1)
        lo,hi=0,count
        while lo<hi:
            m=(lo+hi)//2
            if word(m)<floor:
                lo=m+1
            else:
                hi=m
        first_pos=lo
        check_last=0
        valid_d=sha256()
        last_admitted_slot=first_pos
        for r in range(first_pos,count):
            date=word(r)
            if date>CUT:
                break
            assert floor<=date and date>check_last
            check_last=date
            valid_d.update(DAY.pack(date))
            last_admitted_slot=r+1
            (old if date<=SPLIT else newest_dates).append(date)
        assert disk_identity(os.fstat(current))==identity
    finally:
        os.close(current)
    return dict(path=str(path), identity=identity, full_first=first,full_last=last,
                first_index=first_pos,cutoff_end_exclusive=last_admitted_slot,
                date_words=stats["dates_total"],post_cutoff_date_words=stats["post_cutoff_date_words"],
                supported_date_words_sha256=valid_d.hexdigest(),old=old,latest=newest_dates)


def mapping(symbols):
    times={20261202,20261203,20261204}
    found={d:defaultdict(list) for d in times}
    zone=ZoneInfo("Asia/Shanghai")
    with os.scandir(CAS) as it:
        for candidate in it:
            m=FILE.fullmatch(candidate.name)
            if not m or m[1] not in symbols or not candidate.is_file(follow_symlinks=False):
                continue
            st=candidate.stat(follow_symlinks=False)
            tag=int(datetime.fromtimestamp(st.st_mtime,zone).strftime("%Y%m%d"))
            if tag in times:
                p=Path(candidate.path)
                receipt=p.with_name(p.name.removesuffix(".day")+".receipt.json")
                rs=None if not receipt.is_file() else disk_identity(receipt.stat())
                found[tag][m[1]].append((p,disk_identity(st),str(receipt),rs))
    return found


def main():
    raw=ACT106.read_bytes()
    assert sha256(raw).hexdigest()==ACT106_SHA
    authority=json.loads(decompress(raw))["act107_source_candidate"]
    assert authority["price_native_root"]==str(OLD)
    roster=authority["price_sources"]
    symbols={r["code"] for r in roster}
    assert len(roster)==len(symbols)==5256
    cas=mapping(symbols)
    def process(item):
        s=item["code"]
        signed=probe(OLD/(s+".day"),item["identity"],START)
        choices=cas[CUT].get(s,[])
        row=dict(code=s,board=item["board"],old_probe=signed,dec3_variants=len(choices),raw_cas=None)
        if len(choices)==1:
            p,ident,receipt,rs=choices[0]
            new=probe(p,ident,START)
            old_days=signed["old"]
            recent_cmp=new["old"]
            lo=new["full_first"]
            left={x for x in old_days if x>=lo}
            overlap_delta=sorted(left.symmetric_difference(recent_cmp))
            new.update(receipt_path=receipt,receipt_identity=rs,symmetric_overlap_date_delta=overlap_delta)
            row["raw_cas"]=new
        return row
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        rows=list(pool.map(process,roster))
    old_clock=set()
    full_clock=set()
    summary={}
    extra=Counter()
    old_last=Counter()
    fresh_last=Counter()
    nwords=0
    for r in rows:
        old=r["old_probe"]
        nwords+=old["date_words"]
        old_clock.update(old["old"])
        old_last[old["full_last"]]+=1
        new=r["raw_cas"]
        if r["dec3_variants"]>1:
            extra["duplicated_dec3_symbol"]+=1
        if new is None:
            extra["missing_unique_dec3_symbol"]+=1
            continue
        nwords+=new["date_words"]
        full_clock.update(new["latest"])
        fresh_last[new["full_last"]]+=1
        if not new["latest"]:
            extra["missing_post_split_date"]+=1
        if new["symmetric_overlap_date_delta"]:
            extra["overlap_date_drift_symbols"]+=1
        if new["receipt_identity"] is None:
            extra["unbound_receipt_paths"]+=1
    for tag,group in cas.items():
        summary[tag]=dict(symbols=len(group),file_count=sum(map(len,group.values())),
                          singleton_symbols=sum(len(v)==1 for v in group.values()))
    for item in rows:
        for field_name in ("old_probe","raw_cas"):
            record=item[field_name]
            if record is not None:
                for field in ("old","latest"):
                    d=record.pop(field)
                    record[field+"_span"]=[d[0],d[-1],len(d)] if d else None
    data=dict(task="ACT-116",phase="NO_NUMERIC_DATE_WORDS_ONLY",filenames_by_stamp=summary,names=len(rows),
              original_gen=OLD.name,ACT106_file_sha256=ACT106_SHA,
              old_last_date_counts=dict(old_last),candidate_last_date_counts=dict(fresh_last),
              old_clock=sorted(old_clock),new_tail_clock=sorted(full_clock),witness=extra,entries=rows,
              date_probe_bytes=4*nwords,physical_ohlcv_payload_bytes=0,physical_gbbq_payload_bytes=0,
              candidate_provenance="CANDIDATE_ONLY_PENDING_OWNER_RECEIPT_SCHEMA_AND_ROOT_ADMISSION",
              no_numeric_outcomes=True)
    with OUT.open("x",encoding="utf8") as f:
        json.dump(data,f,sort_keys=True,separators=(",",":"))
        f.write("\n")
    slim={x:v for x,v in data.items() if x not in ("entries","old_clock","new_tail_clock","old_last_date_counts","candidate_last_date_counts")}
    slim.update(old_last_latest=max(old_last),candidate_last_latest=max(fresh_last,default=None),
                calendar_old=[min(old_clock),max(old_clock),len(old_clock)],
                calendar_tail=[min(full_clock,default=None),max(full_clock,default=None),len(full_clock)])
    print(json.dumps(slim,sort_keys=True,separators=(",",":")),flush=True)

if __name__=="__main__":
    main()
