#!/usr/bin/env python3
"""Scan the latest verified canonical close. Requires the ACT083 delivery Git tree.

Run with the V4 PANEL_PYTHON and its established owner checkout. Only the exact
800-session named-column projection reaches this process. With --with-kline,
each confirmed hit also exports its already-loaded latest 60 daily bars. No post-signal
outcomes or historic ACT083 tape, checkpoint or .day files are used.
"""
from argparse import ArgumentParser
from collections import Counter,defaultdict
from datetime import date,datetime,timedelta
from hashlib import sha256
from importlib.util import module_from_spec,spec_from_file_location
from io import BytesIO
from pathlib import Path
from resource import RUSAGE_SELF,getrusage
from zoneinfo import ZoneInfo
from zipfile import ZipFile
import json
import math
import os
import sys
import time

import numpy as np

DEFAULT_OWNER=Path("/Users/lexi/.codex/worktrees/v4-review-qfq-anchor-20261120")
DEFAULT_INTERFACE=Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/workspace/数据/data_layer_interface_current/DATA_LAYER_INTERFACE.py")
REFERENCE_CODES={"000001.SZ","000858.SZ","600000.SH","600519.SH","601318.SH","601398.SH"}
COLUMNS=["trade_date","ts_code","exchange","market_type","name","open","high","low","close","volume","amount",
         "BBI","zge_white_line","zge_yellow_line","J","ma5","ma10","ma20","ma60"]
LOCAL=ZoneInfo("Asia/Shanghai")
OUT="ACT083_DAILY_RADAR_SAMPLE_SCAN.json"
CODES="ACT083_DAILY_RADAR_TDX_CODES.txt"
KLINE_OUT="ACT083B_DAILY_RADAR_WITH_KLINE.json"
KLINE_ROWS=60
KLINE_MAX_BYTES=2_000_000
KLINE_FIELDS=("date","open","high","low","close","volume","W","Y","J")
KLINE_ARRAYS=("o","h","l","c","v","w","y","j")
NAME_INPUT_ROOT=Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/research_panel_daily/receipts/a_sync_authority/official_daily")
GUARDS=dict(RESEARCH_ONLY=True,S_FIT=0,B_FIT=0,PRODUCTION_ALLOWED=False,buy_gate_updated=False,orders_sent=False)


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def number(x):
    return float(x) if math.isfinite(x) else None


def text_date(n):
    return date.fromisoformat(str(int(n)))


def save(path,obj):
    with path.open("x",encoding="utf-8") as f:
        json.dump(obj,f,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2)
        f.write("\n")


def kline_tail(days, features, target):
    """Project and validate the final 60 already-admitted per-stock observations."""
    tail = list(map(int, days[-KLINE_ROWS:]))
    if len(tail) != KLINE_ROWS or tail[-1] != target or any(a >= b for a, b in zip(tail, tail[1:])):
        raise ValueError("Golden hit lacks 60 unique ordered daily K-line dates ending at the target close")
    if any(len(features[key]) != len(days) for key in KLINE_ARRAYS):
        raise ValueError("K-line price and indicator arrays are not aligned to the daily date index")
    values = np.column_stack([np.asarray(features[key][-KLINE_ROWS:], dtype=float) for key in KLINE_ARRAYS])
    o, high, low, c, volume, w, y, _ = values.T
    if (not np.isfinite(values).all() or np.any(low <= 0) or np.any(volume <= 0)
            or np.any(w <= 0) or np.any(y <= 0)
            or not ((low <= np.minimum(o, c)) & (high >= np.maximum(o, c))).all()):
        raise ValueError("Golden hit K-line contains missing or inconsistent OHLCV or indicator data")
    return [dict(zip(KLINE_FIELDS, (day, *row.tolist()), strict=True)) for day, row in zip(tail, values, strict=True)]


def daily_identity_names(source, expected_sha, target, codes):
    """Read only the dated official package's market identity members."""
    text = text_date(target).strftime("%Y%m%d")
    source = source.resolve() if source is not None else NAME_INPUT_ROOT / text / "input.json"
    descriptor = source.read_bytes()
    descriptor_sha = sha256(descriptor).hexdigest()
    if expected_sha is not None and descriptor_sha != expected_sha:
        raise ValueError("Official daily name descriptor digest mismatch")
    identity = json.loads(descriptor)
    if (identity.get("schema_version") != "a_sync_official_daily_input.v1"
            or identity.get("source_kind") != "TDX_OFFICIAL_G4DAY"
            or identity.get("target_date") != target):
        raise ValueError("Official daily name descriptor date or kind differs from radar")
    package = Path(identity["package"]["path"])
    packages_dir = source.parent / "packages"
    if (not package.is_absolute() or package.resolve() != package or package.parent != packages_dir
            or not 0 < package.stat().st_size <= 32 * 1024 * 1024):
        raise ValueError("Official daily identity archive is outside its bound cache or size")
    raw = package.read_bytes()
    package_sha = sha256(raw).hexdigest()
    if package_sha != identity["package"]["sha256"]:
        raise ValueError("Official daily identity archive digest mismatch")
    picked = {}
    members = {}
    with ZipFile(BytesIO(raw)) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Official daily identity archive has duplicate members")
        for market in ("SH", "SZ"):
            wanted = {c for c in codes if c.endswith("." + market)}
            if not wanted:
                continue
            fname = market.lower() + text[2:] + ".cod"
            info = archive.getinfo(fname)
            if info.file_size % 150 or not 0 < info.file_size <= 32 * 1024 * 1024:
                raise ValueError("Official daily identity member record width or size invalid")
            body = archive.read(info)
            members[fname] = {"sha256": sha256(body).hexdigest(), "bytes": len(body)}
            for offset in range(0, len(body), 150):
                rec = body[offset:offset+150]
                raw_code = rec[:6].rstrip(b"\0 ")
                if len(raw_code) != 6 or not raw_code.isdigit():
                    continue
                code = raw_code.decode("ascii") + "." + market
                if code not in wanted:
                    continue
                value = rec[40:72].split(b"\0")[0].decode("gbk").strip()
                if code in picked or not value:
                    raise ValueError("Official daily identity has a duplicate or blank hit name")
                picked[code] = value
    if set(picked) != codes:
        raise ValueError("One or more golden hits lack a verified target-date stock short name")
    return picked, {"descriptor_sha256": descriptor_sha, "archive_sha256": package_sha,
                    "target_date": target, "matched_count": len(picked), "opened_members": members}


def assign_short_names(result, source, expected_sha):
    """Use the selector's name or the same target date's pinned official identity."""
    hits = result["all_hits_sorted_for_TDX"]
    missing = {row["code"] for row in hits if not (row["name"] or "").strip()}
    fallback, pin = daily_identity_names(source, expected_sha, result["D"], missing) if missing else ({}, None)
    for row in hits:
        code = row["code"]
        name = fallback[code] if code in fallback else row["name"].strip()
        route = "TDX_OFFICIAL_G4DAY_COD" if code in fallback else "CANONICAL_SELECTOR_AT_TARGET_CLOSE"
        row.update(stock_short_name=name, stock_short_name_asof=result["D"], stock_short_name_source=route)
    result["stock_short_name_lineage"] = {"selector_target_close_count": len(hits)-len(missing),
                                          "official_daily_identity": pin}


def save_outputs(output, result, with_kline):
    if with_kline:
        encoded = (json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
                   + "\n").encode("utf-8")
        if len(encoded) > KLINE_MAX_BYTES:
            raise ValueError("ACT083B single-file export exceeds 2,000,000 bytes")
        with (output / KLINE_OUT).open("xb") as handle:
            handle.write(encoded)
        return
    if (output / OUT).exists() or (output / CODES).exists():
        raise FileExistsError("Choose a fresh run directory; existing close outputs are immutable")
    save(output / OUT, result)
    with (output / CODES).open("x", encoding="ascii") as out:
        for row in result["all_hits_sorted_for_TDX"]:
            out.write(row["tdx_code"] + "\n")


def dependencies(repo):
    ver=repo/"verification"
    older=ver/"act082_multi_tactic"
    own=ver/"act083_golden_portfolio"
    expected=json.loads((own/"RADAR_REUSE_PINS.json").read_bytes())
    for parent,path in (("predecessor",older),("current",own)):
        if any(sha(path/n)!=d for n,d in expected[parent].items()):
            raise ValueError("Pinned ACT083 radar dependency mismatch. Use the delivered repository checkout.")
    sys.path.insert(0,str(older))
    sys.path.insert(0,str(own))
    from run_today import close_read
    from today import features
    from rules import lane_grammar
    from golden import names,qualify,sort_key
    return close_read,features,lane_grammar,names,qualify,sort_key


def meta(interface,expected):
    spec=spec_from_file_location("act083_current_canonical_interface",interface)
    iface=module_from_spec(spec)
    spec.loader.exec_module(iface)
    m=iface.get_panel_meta(include_dates=False)
    a=Path(m["path"]); manifest=Path(m["manifest_path"]); q=json.loads(manifest.read_bytes())
    b=m["market_basis"]["A"]
    d=int(q["asof_date"])
    generation=q["generation_id"]
    component_sha=sha(a); manifest_sha=sha(manifest)
    if (a!=Path(q["candidates"]["selector"]) or component_sha!=q["candidate_sha256"]["selector"]
            or int(b["asof_date"])!=d or m["generation_id"]!=generation or not set(COLUMNS)<=set(m["column_names"])
            or (b["price_basis"],b["volume_basis"],b["amount_basis"])!=("QFQ_ASOF","QFQ_EVENT_VOLUME","RAW_TURNOVER")):
        raise ValueError("Canonical latest close date/generation/profile invalid")
    now=datetime.now(LOCAL)
    if text_date(d)>now.date() or (text_date(d)==now.date() and (now.hour,now.minute)<(15,30)):
        raise ValueError("Current anchor refers to a close that is not yet admitted by time")
    actual={"date":d,"generation":generation,"manifest":manifest_sha,"anchor":component_sha}
    if any(v is not None and actual[k]!=v for k,v in expected.items()):
        raise ValueError("Latest canonical close did not match optional execution pins")
    return a,actual,b


def weekly_map(sessions,d):
    upper=text_date(d)
    lower=text_date(sessions[0])
    map={}
    active=set()
    for n in sessions:
        x=text_date(n)
        monday=x-timedelta(days=x.weekday())
        fri=monday+timedelta(days=4)
        if monday>=lower and fri<=upper:
            map[n]=fri.isoformat()
            active.add(fri)
    if len(active)<120:
        raise ValueError("Daily key frame lacks 120 closed market weeks")
    return map,len(active)


def weekly_facts(days,closes,groups):
    points={}
    for d,c in zip(days,closes,strict=True):
        if d in groups:
            points[groups[d]]=c
    seq=np.asarray(list(points.values()),float)
    if len(seq)<114 or not np.isfinite(seq).all():
        return len(seq),None,None,0
    e1=e2=seq[0]
    for k in seq[1:]:
        e1=(1-2./11.)*e1+(2./11.)*k
        e2=(1-2./11.)*e2+(2./11.)*e1
    y=sum(np.mean(seq[-win:]) for win in (14,28,57,114))/4.
    return len(seq),float(e2),float(y),1 if e2>y else 2 if e2==y else 3


def evaluate(frame,sessions,d,deps,*,with_kline=False):
    _,feature_fn,rule_fn,names,qualify,sort_key=deps
    frame["trade_date"]=frame["trade_date"].astype(int)
    if not (frame.trade_date.isin(sessions).all() and frame.exchange.isin(["SH","SZ"]).all()
            and (frame.market_type=="A_SHARE").all() and not frame.duplicated(["ts_code","trade_date"]).any()):
        raise ValueError("Returned market rows exceed close date/symbol mask")
    close=frame[frame["trade_date"]==d]
    idx=set(close.ts_code)
    observed=np.isfinite(close["close"])&(close["close"]>0)&np.isfinite(close["ma60"])&(close["ma60"]>0)
    nobs=int(observed.sum())
    nabove=int(np.count_nonzero(observed&(close["close"]>close["ma60"])))
    if nobs==0:
        raise ValueError("Close breadth not computable")
    breadth=nabove/nobs
    market=0 if breadth<.349120 else 1 if breadth<.554590 else 2
    wmap,wmarket=weekly_map(sessions,d)
    base=Counter()
    coverage=Counter()
    branch=Counter()
    out=[]
    for code,group in frame.groupby("ts_code",sort=False):
        if code not in idx:
            continue
        group=group.sort_values("trade_date")
        px=group[["open","high","low","close"]].to_numpy(dtype=float)
        vol=group["volume"].to_numpy(dtype=float)
        valid=(np.isfinite(px).all(axis=1)&(px[:,2]>0)&(px[:,2]<=np.minimum(px[:,0],px[:,3]))
               &(px[:,1]>=np.maximum(px[:,0],px[:,3]))&np.isfinite(vol)&(vol>0))
        group=group[valid]
        days=group.trade_date.tolist()
        amount=group.amount.to_numpy(dtype=float)[-20:]
        if days[-20:]!=sessions[-20:] or not np.all(np.isfinite(amount)&(amount>0)):
            base["UNKNOWN_20_SESSION_LIQUIDITY"]+=1
            continue
        liq=float(np.mean(amount))
        if liq<50_000_000.:
            base["BELOW_50M"]+=1
            continue
        base["BASE50"]+=1
        features=feature_fn(group)
        c,h,l=features["c"],features["h"],features["l"]
        i=len(c)-1
        n,w,y,wk=weekly_facts(days,c,wmap)
        coverage["CLOSED_WEEK_114_READY" if wk else "CLOSED_WEEK_114_UNKNOWN"]+=1
        rank=None
        stock=3
        if len(c)>=750:
            x=c[-750:]
            rank=float((np.count_nonzero(x<c[i])+.5*np.count_nonzero(x==c[i]))/750.)
            stock=int(rank>=1/3)+int(rank>=2/3)
        coverage["RANK_750_READY" if rank is not None else "RANK_750_UNKNOWN"]+=1
        if rank is not None and wk:
            coverage["JOINT_WEEK_AND_RANK_MATURE"]+=1
        features["new_high20"]=np.zeros(len(c),bool)
        if len(c)>=21:
            hi=np.lib.stride_tricks.sliding_window_view(h,20)
            features["new_high20"][20:]=c[20:]>np.max(hi[:-1],axis=1)
        flags=rule_fn(features,i,wk)
        coverage["T06_FULLY_EVALUABLE" if flags[5]!=2 else "T06_UNKNOWN"]+=1
        coverage["T06_RAW_HIT"]+=flags[5]==1
        coverage["T06_FULLY_EVALUABLE_IN_JOINT_MATURE"]+=flags[5]!=2 and rank is not None and bool(wk)
        dw,dy=features["w"],features["y"]
        wy=(1 if dw[i]>dy[i] else 2 if dw[i]==dy[i] else 3) if np.isfinite([dw[i],dy[i]]).all() else 0
        val,mask,reason=qualify(flags,wy,market,stock)
        branch[reason]+=1
        if val!=1:
            continue
        tags=names(mask)
        slope=(dw[i]/dy[i]-1.)-(dw[i-1]/dy[i-1]-1.)
        vr=features["vr5"][i]
        tight=(h[i]-l[i])/c[i]
        name=group.name.iloc[-1]
        vals=dict(code=code,tdx_code=code[:6],name=name if isinstance(name,str) else None,
                  primary_tactic=tags[0],all_confirmed_tactics=tags,D=d,breadth=breadth,
                  market_bucket=["LOW","MID","HIGH"][market],stock_bucket=["LOW","MID","HIGH"][stock],
                  individual_750_midrank=rank,observed_daily_rows=len(c),observed_closed_weeks=n,amount20=liq,
                  daily_wy_relation="GT",weekly_wy_relation=["UNKNOWN","GT","EQ","LT"][wk],
                  daily_W=number(dw[i]),daily_Y=number(dy[i]),daily_J=number(features["j"][i]),
                  weekly_W=w,weekly_Y=y,VR5=number(vr),shape_width_over_close=number(tight),daily_wy_slope=number(slope),
                  V01_confirmed_CLEAR=True,R4_reference_L_D_QFQ_ASOF=number(l[i]))
        if with_kline:
            vals["recent_60_daily_OHLCV_W_Y_J"] = kline_tail(days, features, d)
        out.append((vals,sort_key(liq,slope,vr,tight,code),int(np.log2(mask & -mask))))
    if sum(base.values())!=len(idx) or sum(branch.values())!=base["BASE50"]:
        raise ValueError("Latest scanner BASE or R1/R2/R3 denominator did not close")
    if coverage["T06_FULLY_EVALUABLE"]+coverage["T06_UNKNOWN"]!=base["BASE50"]:
        raise ValueError("Latest T06 coverage failed")
    if coverage["RANK_750_READY"]+coverage["RANK_750_UNKNOWN"]!=base["BASE50"]:
        raise ValueError("Latest 750 horizon denominator failed")
    sorted_for_tdx=[row for row,_,_ in sorted(out,key=lambda t:(t[2],*t[1]))]
    if len(sorted_for_tdx)!=len({x["tdx_code"] for x in sorted_for_tdx}):
        raise ValueError("Duplicate 6-digit radar output")
    counts=Counter(x["primary_tactic"] for x in sorted_for_tdx)
    counts_full=Counter(tag for x in sorted_for_tdx for tag in x["all_confirmed_tactics"])
    coverage["T06_FINAL_GOLDEN_HIT"]=counts_full["T06_B3_TREND_RELAY"]
    return dict(D=d,status="ACTUAL_LATEST_CLOSE_RADAR",full_market_symbols=len(idx),
        BASE_50M_classification=dict(base),coverage=dict(coverage),R1_R2_R3_dispositions=dict(branch),
        mature_features_warning="New/suspended names without exact 750 traded bars or 114 formed weekly bars remain UNKNOWN. Weekly smoothing warms up within the 800-session admitted window.",
        market_breadth={"above_ma60":nabove,"denominator":nobs,"fraction":breadth,"bucket":["LOW","MID","HIGH"][market]},
        complete_market_weeks=wmarket,all_golden_hit_count=len(sorted_for_tdx),hits_by_primary_tactic=dict(counts),
        hits_by_any_tactic=dict(counts_full),all_hits_sorted_for_TDX=sorted_for_tdx,
        top10_daily=[row["code"] for row,_,_ in sorted(out,key=lambda t:t[1])[:10]],
        intraday_stop_reference="L[D] in verified current QFQ-as-of-D price basis.",outcome_calculations=0,
        guards=GUARDS)


def main(args):
    started=time.monotonic()
    begin=datetime.now(LOCAL).isoformat()
    deps=dependencies(args.repo_root.resolve())
    close_read=deps[0]
    sys.path.insert(0,str(args.owner_root.resolve()))
    from ops.research_panel_logical import LogicalFile
    expected={"date":args.expected_close,"generation":args.expected_generation,"manifest":args.expected_manifest_sha,"anchor":args.expected_anchor_sha}
    a,pins,basis=meta(args.interface,expected)
    d=pins["date"]
    anchor=LogicalFile(a)
    # Key query can look back for exchange session identity only. The named market
    # values open later, with a compulsory exact trailing-800 date predicate.
    key_range=int((text_date(d)-timedelta(days=1250)).strftime("%Y%m%d"))
    keys,key_stats=close_read(anchor,["trade_date","ts_code"],key_range,d,REFERENCE_CODES)
    maps=defaultdict(list)
    for trade_date,code in zip(keys["trade_date"].to_pylist(),keys["ts_code"].to_pylist(),strict=True):
        maps[code].append(int(trade_date))
    windows={tuple(sorted(v)[-800:]) for k,v in maps.items() if k in REFERENCE_CODES and len(v)>=800}
    if len(windows)!=1 or set(maps)!=REFERENCE_CODES or any(len(v)<800 for v in maps.values()):
        raise ValueError("Mature-market session key references did not agree on exactly 800 sessions")
    sessions=list(windows.pop())
    if len(set(sessions))!=800 or sessions[-1]!=d:
        raise ValueError("Target close absent from the verified session keys")
    window_sha=sha256(",".join(map(str,sessions)).encode()).hexdigest()
    if args.expected_session_sha and window_sha!=args.expected_session_sha:
        raise ValueError("One-shot close date-key digest mismatch")
    id_table,id_stats=close_read(anchor,["trade_date","ts_code","exchange","market_type"],d,d)
    ident=id_table.to_pandas()
    ident=ident[ident.exchange.isin(["SH","SZ"])&(ident.market_type=="A_SHARE")]
    codes=set(ident.ts_code)
    if not codes:
        raise ValueError("No confirmed SH/SZ A-share identities on submitted close")
    print(f"ACT083 close identity {d}: {len(codes)} and {sessions[0]}..{d} exact market filter",flush=True)
    projected,projection=close_read(anchor,COLUMNS,sessions[0],d,codes)
    a2,p2,b2=meta(args.interface,expected)
    if (a,pins,basis)!=(a2,p2,b2):
        raise ValueError("Same selector generation did not hold across projection")
    frame=projected.to_pandas()
    frame=frame[frame.exchange.isin(["SH","SZ"])&(frame.market_type=="A_SHARE")]
    if set(frame[frame.trade_date.astype(int)==d].ts_code)!=codes:
        raise ValueError("Latest-price identity and close key projection differ")
    with_kline = getattr(args, "with_kline", False)
    result=evaluate(frame,sessions,d,deps,with_kline=with_kline)
    if result["outcome_calculations"]!=0:
        raise ValueError("Close radar outcome count nonzero")
    if with_kline:
        assign_short_names(result, args.name_input, args.expected_name_input_sha)
        result.update(export_mode="ACT083B_KLINE", daily_kline_rows_per_hit=KLINE_ROWS,
                      daily_kline_basis=basis["price_basis"])
    resource=getrusage(RUSAGE_SELF)
    result.update(pins={**pins,"session_sha256":window_sha,"interface_sha256":sha(args.interface)},basis=basis,
        operational=dict(analysis_start=begin,finish=datetime.now(LOCAL).isoformat(),wall_seconds=time.monotonic()-started,
          cpu_seconds=resource.ru_utime+resource.ru_stime,peak_RSS_bytes=resource.ru_maxrss,workers=1,
          materialized_market_rows=len(frame),temporary_price_files_written=0,physical_disk_io_bytes=None),
        window=dict(first_market_date=sessions[0],last_market_date=d,exchange_sessions=800,key_only_first_allowed=key_range,
             returned_market_values_outside_date_window=0,storage_physical_outside_window_bytes="CANNOT_CONFIRM_MIXED_ROWGROUP_PAGE_DECODING"),
        projection=dict(key_only=key_stats,identity_at_D=id_stats,price_bound=projection),
        close_time_policy="Asia/Shanghai latest verified complete date. Current calendar day requires 15:30 or later.")
    save_outputs(args.output.resolve(), result, with_kline)
    print(json.dumps({k:result[k] for k in ("D","status","full_market_symbols","BASE_50M_classification","coverage","all_golden_hit_count",
                                          "market_breadth","complete_market_weeks")},ensure_ascii=False),flush=True)


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    where=Path(__file__).resolve()
    default_repo=where.parents[2] if len(where.parents)>=3 and where.parent.parent.name=="verification" else None
    parser.add_argument("--repo-root",type=Path,default=default_repo,required=(default_repo is None))
    parser.add_argument("--owner-root",type=Path,default=DEFAULT_OWNER)
    parser.add_argument("--interface",type=Path,default=DEFAULT_INTERFACE)
    parser.add_argument("--output",type=Path,required=True,help="existing dedicated output directory, no overwrite")
    parser.add_argument("--with-kline",action="store_true",
                        help="export only the ACT083B JSON including 60 daily OHLCV and W/Y/J rows per hit")
    parser.add_argument("--name-input",type=Path,
                        help="optional cached official daily identity descriptor for the verified radar date")
    parser.add_argument("--expected-name-input-sha",help="optional SHA-256 pin for the cached name descriptor")
    parser.add_argument("--expected-close",type=int)
    parser.add_argument("--expected-generation")
    parser.add_argument("--expected-manifest-sha")
    parser.add_argument("--expected-anchor-sha")
    parser.add_argument("--expected-session-sha")
    main(parser.parse_args())
