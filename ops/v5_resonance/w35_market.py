"""One-shot A-share projection, including Beijing. No writes to shared modules or caches."""
import csv
from datetime import datetime
import json
import re
from unittest.mock import patch
from global_resonance import BJT, require, stamp
from w35_capture import sig

def normalize(raw, legacy):
    value=str(raw or "").strip().upper()
    if re.fullmatch(r"(?:92\d{4}|[48]\d{5})(?:\.BJ)?",value):
        return value[:6]+".BJ"
    if value.endswith(".BJ") or re.match(r"^(?:92|[48])\d+\.",value):
        return None
    return legacy(raw)

def include_beijing(p):
    old=p.r08.norm_ts_code
    return patch.object(p.r08,"norm_ts_code",lambda raw:normalize(raw,old))

def capture_bj(p, cut, path):
    require(cut<=datetime.now(BJT)<cut.replace(hour=9,minute=30),"not pre-open")
    with include_beijing(p):
        rows,_=p.load_active_watchlist(cut.date())
    bj=[r for r in rows if r["ts_code"].endswith(".BJ")]
    require(all(r["entity_name"] and not r["entity_name"].isnumeric() for r in bj),"BJ identity missing")
    rules,_=p.load_announcement_rules()
    data,stats=p.r08.fetch_cninfo_for_watchlist(bj,rules,cut.date(),cut)
    require(not stats["failed_codes"] and stats["ok_queries"]==len(bj),"BJ official feed failed")
    with path.open("x") as f:
        json.dump(dict(cutoff=cut.isoformat(),at=datetime.now(BJT).isoformat(),stocks=bj,
                       sorted_anns=data,cninfo_stats=stats),f,ensure_ascii=False,indent=2)

def partition(part,codes,cut):
    st=part["cninfo_stats"]
    require(st["ok_queries"]==st["total_watchlist"]==len(codes) and not st["failed_codes"],"query gap")
    require(set(part["sorted_anns"])<=codes,"unbound title")
    merged={}
    for code in sorted(codes):
        news=part["sorted_anns"].get(code,[])
        require(isinstance(news,list) and all(stamp(i["ann_iso_cst"])<=cut for i in news),"late or missing announcement")
        merged[code]=news
    return merged

def prepare_cache(p,cut,raw,source,bj_path,cache,pool):
    """Merge only verified, same-date announcement partitions. No prior-day fallback."""
    audit=json.loads((raw/"pipeline_run_audit.json").read_bytes())
    csvpath=raw/f"V5_RESONANCE_WATCHLIST_{cut:%Y%m%d_%H%M}.csv"
    require(sig(csvpath)==audit["artifacts"]["csv"]["sha256"] and not audit["dry_run"] and
            stamp(audit["cutoff_bjt"])==cut and cut<=stamp(audit["executed_at"])<cut.replace(hour=9,minute=30),
            "raw identity")
    with csvpath.open() as f:
        original=[r["ts_code"] for r in csv.DictReader(f)]
    require(len(original)==len(set(original))==audit["total_watchlist_stocks"],"raw count")
    name=f"cninfo_{cut:%Y%m%d_%H%M%S}.json"
    source_file=source/name
    require(cut.timestamp()<=source_file.stat().st_mtime<=stamp(audit["executed_at"]).timestamp(),"CNINFO generation")
    base=json.loads(source_file.read_bytes())
    bj=json.loads(bj_path.read_bytes())
    require(stamp(bj["cutoff"])==cut and cut<=stamp(bj["at"])<cut.replace(hour=9,minute=30),"BJ cutoff")
    bc={i["ts_code"] for i in bj["stocks"]}
    require(bc=={k for k in pool if k.endswith(".BJ")} and set(original)|bc==set(pool),"uncovered code")
    merged={**partition(base,set(original),cut),**partition(bj,bc,cut)}
    cache.mkdir(exist_ok=True)
    stats=dict(ok_queries=len(pool),total_watchlist=len(pool),failed_codes=[],source="SAME_SLOT_WITH_BJ")
    with (cache/name).open("x") as f:
        json.dump(dict(sorted_anns=merged,cninfo_stats=stats),f,ensure_ascii=False)
    # Share checked keys via the loader, retaining only new keys in this run.
    return source/"n19_cache.jsonl"

async def project(p,cut,shared,cache,dest,pool):
    require(cut<=datetime.now(BJT)<cut.replace(hour=9,minute=30),"not pre-open")
    original=p.load_n19_disk_cache
    def cached(path):
        return {**original(shared),**original(path)}
    with include_beijing(p),patch.object(p.fw17,"CUTOFF_ISO",cut.isoformat()),patch.object(p,"load_n19_disk_cache",cached):
        stocks,_=p.load_active_watchlist(cut.date())
        require({r["ts_code"]:r["entity_name"] for r in stocks}==pool,"pool drift")
        args=p.build_parser().parse_args(["--trade-date",cut.date().isoformat(),"--cutoff",cut.strftime("%H:%M:%S"),
                                         "--out-dir",str(dest),"--cache-dir",str(cache)])
        require(await p.main_async(args)==0,"pipeline failure")
