from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import math
import os
import re
import resource
import shutil
import tempfile
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


HK = ZoneInfo("Asia/Hong_Kong")
ACTIVE_ROOT = Path("/Users/lexi/Desktop/学习/agents调试/_active_runs")
EVIDENCE_SCHEMA = "hk_paper_ledger_observation_evidence.v1"
OUTPUT_SCHEMA = "hk_paper_ledger_backfill.v1"
FORMAL_LEDGER = "COMPLETE_DATED_PAPER_SCAN"
SAMPLE_LEDGER = "OFFLINE_REPLAY_SAMPLE_ONLY"
FORMAL_MODE = "FORMAL"
SAMPLE_MODE = "SAMPLE"
SAMPLE_MARK = "SAMPLE_D1_OBSERVATION"
FORMAL_MARK = "FORMAL_PAPER_OBSERVATION"
PENDING = "PENDING_D1_OPEN"
MAX_INPUT = 8_500_000
SHA256 = re.compile(r"^[0-9a-f]{64}$")
TICKER = re.compile(r"^[0-9]{5}$")
OFFICIAL_HOSTS = frozenset((
    "www.hkex.com.hk","www.hkexnews.hk","www.sse.com.cn","www.szse.cn","www.sfc.hk",
    "www.afrc.org.hk","www.ird.gov.hk","www.gov.hk",
))
SEED_FIELDS = (
    "scan_date","ticker","engine","status_tag","close_D","ret_5d","ret_20d","amt_20d_pctile","amt_ratio",
    "wilder_rsi14","cutler_rsi14","rsi_bucket","sfc_gate","m305_tag","watch_horizon","tp_target_pct",
    "forward_status","wilder_rsi_bucket","cutler_rsi_bucket","name","rank_pctile_lower","rank_pctile_upper",
    "amt_ratio_basis","tp_target_ratio","tp_target_type","us1_thin","us1_thin_label","ledger_status",
)
SEED_NUMBERS = frozenset((
    "close_D","ret_5d","ret_20d","amt_20d_pctile","amt_ratio","wilder_rsi14","cutler_rsi14",
    "tp_target_pct","rank_pctile_lower","rank_pctile_upper","tp_target_ratio",
))
ENGINE = {
    "P2-B":("FROZEN_BASELINE","H20_TP30",20,30),
    "P2-C":("FROZEN_BASELINE","H20_TP30",20,30),
    "US1-Thin-C":("CONDITIONAL_PAPER_CANDIDATE","H5_TP15",5,15),
}
RECORD_FIELDS = SEED_FIELDS + (
    "observation_scope","eligible_for_formal_statistics","observation_asof","official_lanes","d1_date","d1_open",
    "days_elapsed","latest_close_date","latest_close","ret_close_pct","reference_net_ret_close_pct",
    "reference_net_status","mfe_pct","mae_pct","mfe10_hit","mfe15_hit","tp_hit","tp_hit_day","tp_hit_date",
    "tp_limit_price","exit_date","exit_price","exit_raw_ret_pct","exit_reference_net_ret_pct","exit_reference_net_status",
    "horizon_exhausted","observation_status","next_unresolved_date","daily",
)
GUARDS = {
    "STRICT_PIT":True,"RESEARCH_ONLY":True,"FIT":0,"P5.15":"0/0/0/0","V2.1":0,
    "SEALED_OOT_V2_TOUCH":0,"NO_GO":True,"orders":0,"production_allowed":False,
    "buy_gate_updated":False,"orders_sent":False,
}


def require(ok,message):
    if not ok:
        raise ValueError(message)


def canonical_date(value):
    require(isinstance(value,str),"date must be ISO YYYY-MM-DD")
    parsed=dt.date.fromisoformat(value)
    require(parsed.isoformat()==value,"date must be canonical ISO YYYY-MM-DD")
    return parsed


def moment(value):
    require(isinstance(value,str),"timestamp is required")
    parsed=dt.datetime.fromisoformat(value)
    require(parsed.utcoffset() is not None,"timestamp must name a timezone")
    return parsed.astimezone(HK)


def price_decimal(value):
    require(type(value) in (int,float),"price must be numeric")
    result=Decimal(str(value))
    require(result.is_finite() and result>0 and math.isfinite(float(result)),"price is not finite positive")
    return result


def sha_valid(value):
    return isinstance(value,str) and SHA256.fullmatch(value) is not None


def ticker_valid(value):
    return isinstance(value,str) and TICKER.fullmatch(value) is not None


def good_source(value,kind):
    if not isinstance(value,str):
        return False
    if kind=="OHLC" and re.fullmatch(r"V4_READER_HK:[0-9A-Za-z_.:/ -]+",value):
        return True
    url=urlsplit(value)
    return (url.scheme=="https" and url.hostname in OFFICIAL_HOSTS and url.username is None and url.password is None
            and (url.port is None or url.port==443) and bool(url.path))


def path_ok(path):
    require("2024_plus" not in path.absolute().parts,"sealed path is forbidden")
    resolved=path.resolve()
    require("2024_plus" not in resolved.parts,"sealed resolved path is forbidden")
    return resolved


def read_pinned(path,expected_sha):
    location=path_ok(path)
    require(sha_valid(expected_sha),"independent expected SHA-256 is required")
    require(location.is_file() and location.stat().st_size<=MAX_INPUT,"input file is not a bounded local artifact")
    blob=location.read_bytes()
    require(len(blob)<=MAX_INPUT and hashlib.sha256(blob).hexdigest()==expected_sha,"input bytes differ from pinned SHA-256")
    return blob


def decode_ledger(blob,suffix):
    if suffix.lower()==".json":
        data=json.loads(blob)
        require(isinstance(data,list),"ledger JSON must be the original row array")
        return data
    require(suffix.lower()==".csv","ledger input must be JSON or CSV")
    reader=csv.DictReader(io.StringIO(blob.decode("utf-8-sig"),newline=""))
    require(reader.fieldnames is not None and len(reader.fieldnames)==len(SEED_FIELDS)
            and set(reader.fieldnames)==set(SEED_FIELDS),"ledger CSV column schema mismatch")
    entries=[]
    for row in reader:
        require(set(row)==set(SEED_FIELDS) and None not in row.values(),"malformed ledger CSV row")
        parsed={}
        for key in SEED_FIELDS:
            value=row[key]
            if key in SEED_NUMBERS:
                parsed[key]=float(value) if value else None
            elif key=="us1_thin":
                require(value in ("true","false",""),"invalid CSV boolean US1-Thin label")
                parsed[key]=value=="true" if value else None
            else:
                parsed[key]=value
        entries.append(parsed)
    return entries


def validate_seeds(rows,asof,mode,preview):
    expected=SAMPLE_LEDGER if mode==SAMPLE_MODE else FORMAL_LEDGER
    require(preview==(mode==SAMPLE_MODE),"sample and formal observation scopes cannot be mixed; sample needs --allow-sample-preview")
    keys=set()
    for row in rows:
        require(isinstance(row,dict) and set(row)==set(SEED_FIELDS),"ledger JSON row schema differs from HK-012A")
        scan=canonical_date(row["scan_date"])
        require(scan<=asof,"ledger scan_date lies after requested as-of")
        code,engine=row["ticker"],row["engine"]
        require(ticker_valid(code) and engine in ENGINE,"unknown stock code or paper engine")
        key=scan,code,engine
        require(key not in keys,"duplicate ledger observe key")
        keys.add(key)
        status,horizon,_,target=ENGINE[engine]
        require(row["ledger_status"]==expected,"row provenance differs from pinned evidence mode")
        require(row["forward_status"]==PENDING and row["status_tag"]==status and row["sfc_gate"]=="NO_ACTIVE_MATCH",
                "only original confirmed pending HK-012A records are acceptable")
        require(row["watch_horizon"]==horizon and row["tp_target_pct"]==target
                and math.isclose(row["tp_target_ratio"],target/100,rel_tol=0,abs_tol=1e-12)
                and row["tp_target_type"]=="FIXED_TARGET_PAPER_REFERENCE_ONLY","frozen engine target or expiry changed")
        require(row["us1_thin"] is None or type(row["us1_thin"]) is bool,"US1-Thin label must be boolean or null")
        for field in SEED_NUMBERS:
            value=row[field]
            require(value is None or (type(value) in (int,float) and math.isfinite(value)),
                    "ledger carries nonfinite or nonnumeric fields")
    return sorted(rows,key=lambda row:(row["scan_date"],row["ticker"],row["engine"]))


def verified_calendars(raw,start,asof):
    require(isinstance(raw,dict) and set(raw)<= {"SH","SZ"} and raw,"official Connect calendar evidence missing")
    maps={}
    for lane,entry in raw.items():
        require(good_source(entry["source"],"CALENDAR") and sha_valid(entry["sha256"]) and entry["complete"] is True,
                f"{lane} official calendar source or completeness cannot be verified")
        lower,upper=canonical_date(entry["covered_from"]),canonical_date(entry["covered_through"])
        require(lower<=start<=asof<=upper,"official calendar evidence does not span D through as-of")
        require(isinstance(entry["sessions"],list),"official session dates array missing")
        days=[canonical_date(item) for item in entry["sessions"]]
        require(days==sorted(set(days)) and all(lower<=day<=upper and day.weekday()<5 for day in days),
                "official calendar dates unordered, duplicate, or outside authenticated range")
        maps[lane]=frozenset(day for day in days if day<=asof)
    return maps


def dates_for_seeds(seeds,lane_map,calendars):
    require(isinstance(lane_map,dict),"ticker-to-official Connect lane mapping missing")
    tickers={row["ticker"] for row in seeds}
    require(set(lane_map)==tickers,"ticker-to-lane evidence must bind exactly the input ledger ticker set")
    sessions={}
    for ticker,lanes in lane_map.items():
        require(isinstance(lanes,list) and lanes and len(set(lanes))==len(lanes)
                and set(lanes)<=calendars.keys(),"ticker has no verified Connect lane")
        sessions[ticker]=sorted(set().union(*(calendars[lane] for lane in lanes)))
    for row in seeds:
        require(canonical_date(row["scan_date"]) in sessions[row["ticker"]],"scan D is not an official Connect session for ticker")
    return sessions


def verify_quote(item,snapshot,asof,sessions):
    ticker,date=item["ticker"],canonical_date(item["date"])
    require(ticker in sessions and date in sessions[ticker] and date<=asof,"quote escaped authorized ticker/official session/as-of")
    require(good_source(item["source"],"OHLC") and sha_valid(item["source_sha256"]),"quote source/SHA not authoritative")
    published=moment(item["observed_at"])
    require(published<=snapshot and (published.date()>date or (published.date()==date and published.time()>=dt.time(16,10))),
            "quote is not a verified closed-session observation")
    state=item["status"]
    require(state in ("TRADED","SUSPENDED"),"quote is neither verified traded OHLC nor confirmed suspension")
    raw=[item.get(key) for key in ("open","high","low","close")]
    if state=="SUSPENDED":
        require(all(value is None for value in raw),"suspension must not carry a fabricated quote")
        prices=None
    else:
        op,high,low,close=map(price_decimal,raw)
        require(low<=min(op,close)<=max(op,close)<=high,"daily OHLC ordering invalid")
        prices=(op,high,low,close)
    return ticker,date,{"prices":prices,"source":item["source"],"source_sha256":item["source_sha256"],
                         "observed_at":item["observed_at"],"status":state}


def validate_evidence(evidence,rows,asof,ledger_sha,preview,now):
    require(isinstance(evidence,dict) and evidence["schema"]==EVIDENCE_SCHEMA,"observation evidence schema differs")
    require(canonical_date(evidence["asof"])==asof and evidence["ledger_sha256"]==ledger_sha and sha_valid(ledger_sha),
            "evidence does not bind exact ledger/as-of")
    mode=evidence["mode"]
    require(mode in (FORMAL_MODE,SAMPLE_MODE),"unknown observation evidence provenance")
    require(now.utcoffset() is not None,"trusted timezone-aware current time required")
    snapshot=moment(evidence["observed_at"])
    require(snapshot<=now and asof<=snapshot.date(),"observation snapshot is future or stale for requested date")
    seeds=validate_seeds(rows,asof,mode,preview)
    earliest=min((canonical_date(row["scan_date"]) for row in seeds),default=asof)
    calendars=verified_calendars(evidence["calendars"],earliest,asof)
    sessions=dates_for_seeds(seeds,evidence["ticker_lanes"],calendars)
    if any(asof in days for days in calendars.values()):
        require(snapshot.date()>asof or snapshot.time()>=dt.time(16,10),"requested Connect session not yet closed")
    dates_by_ticker={}
    for row in seeds:
        date=canonical_date(row["scan_date"])
        code=row["ticker"]
        dates_by_ticker[code]=min(date,dates_by_ticker.get(code,date))
    quotes={}
    last={}
    require(isinstance(evidence["quotes"],list),"OHLC evidence must be an ordered list")
    for item in evidence["quotes"]:
        ticker,date,entry=verify_quote(item,snapshot,asof,sessions)
        require(date>dates_by_ticker[ticker],"OHLC evidence includes an original decision day or earlier")
        require(ticker not in last or last[ticker]<date,"duplicate or out-of-order OHLC input")
        last[ticker]=date
        quotes[ticker,date]=entry
    return seeds,sessions,quotes


def checked_fees(raw):
    if raw is None:
        return (),"NO_AUTHORIZED_DATED_FEE_SCHEDULE"
    try:
        excluded=raw["excluded_nonproportional"]
        require(raw["currency"]=="HKD" and raw["convention"]=="PROPORTIONAL_SOUTHBOUND_REFERENCE"
                and isinstance(excluded,list) and all(isinstance(x,str) and x for x in excluded),
                "unrecognized fee convention")
        require(isinstance(raw["segments"],list) and raw["segments"],"fee segments missing")
        output=[]
        for item in raw["segments"]:
            start=canonical_date(item["effective_from"])
            stop=canonical_date(item["effective_to"]) if item.get("effective_to") else None
            require(stop is None or start<stop,"bad fee effective interval")
            require(good_source(item["source"],"FEE") and sha_valid(item["source_sha256"]),"fee provenance unknown")
            values=(item["buy_rate"],item["sell_rate"])
            require(all(type(x) in (float,int) and math.isfinite(x) and 0<=x<1 for x in values),"invalid proportional rate")
            output.append((start,stop,*(Decimal(str(x)) for x in values)))
        output.sort(key=lambda row:row[0])
        require(all(a[1] is not None and a[1]<=b[0] for a,b in zip(output,output[1:])),"ambiguous overlapping fee segments")
        return tuple(output),"AUTHORIZED_PROPORTIONAL_REFERENCE"
    except (ValueError,KeyError,TypeError,AttributeError,InvalidOperation,OverflowError):
        return (),"FEE_SCHEDULE_INVALID_OR_UNAUTHORIZED"


def pct(value,opening):
    return float((value/opening-1)*100)


def reference_return(entry,exit_,open_,mark,segments):
    if not segments:
        return None,"CANNOT_CONFIRM"
    buy=next((b for start,stop,b,_ in segments if start<=entry and (stop is None or entry<stop)),None)
    sell=next((s for start,stop,_,s in segments if start<=exit_ and (stop is None or exit_<stop)),None)
    if buy is None or sell is None:
        return None,"CANNOT_CONFIRM"
    return pct(mark*(1-sell),open_*(1+buy)),"REFERENCE_PROPORTIONAL_HKD"


def single_observation(seed,sessions,quotes,segments,asof,mode,lanes):
    ticker=seed["ticker"]
    scan=canonical_date(seed["scan_date"])
    _,_,horizon,target=ENGINE[seed["engine"]]
    sample=mode==SAMPLE_MODE
    sessions=[day for day in sessions if scan<day<=asof][:1 if sample else horizon]
    scope=SAMPLE_MARK if sample else FORMAL_MARK
    data={
        "observation_scope":scope,"eligible_for_formal_statistics":not sample,"observation_asof":asof.isoformat(),
        "official_lanes":sorted(lanes),"d1_date":sessions[0].isoformat() if sessions else None,"d1_open":None,
        "days_elapsed":0,"latest_close_date":None,"latest_close":None,"ret_close_pct":None,"reference_net_ret_close_pct":None,
        "reference_net_status":"CANNOT_CONFIRM","mfe_pct":None,"mae_pct":None,"mfe10_hit":None,"mfe15_hit":None,
        "tp_hit":None,"tp_hit_day":None,"tp_hit_date":None,"tp_limit_price":None,"exit_date":None,"exit_price":None,
        "exit_raw_ret_pct":None,"exit_reference_net_ret_pct":None,"exit_reference_net_status":"CANNOT_CONFIRM",
        "horizon_exhausted":False,"observation_status":"PENDING_OFFICIAL_D1","next_unresolved_date":None,"daily":[],
    }
    state=PENDING
    opening=limit=peak=trough=None
    for index,date in enumerate(sessions,1):
        quote=quotes.get((ticker,date))
        if quote is None:
            data.update(observation_status="CANNOT_CONFIRM_OHLC_GAP",next_unresolved_date=date.isoformat())
            break
        today=date.isoformat()
        data["days_elapsed"]=index
        stamp={k:quote[k] for k in ("source","source_sha256","observed_at")}
        point={
            "date":today,"days_elapsed":index,"quote_status":quote["status"],"open":None,"high":None,"low":None,"close":None,
            "ret_close_pct":None,"reference_net_ret_close_pct":None,"reference_net_status":"CANNOT_CONFIRM",
            "mfe_pct":data["mfe_pct"],"mae_pct":data["mae_pct"],"mfe10_hit":data["mfe10_hit"],"mfe15_hit":data["mfe15_hit"],
            "tp_hit_today":None,"forward_status":state,**stamp,
        }
        data["daily"].append(point)
        if quote["prices"] is None:
            if index==1:
                state="SKIPPED_D1_SUSPENDED"
                data["observation_status"]="D1_ENTRY_UNAVAILABLE_CONFIRMED_SUSPENSION"
                point["forward_status"]=state
                break
            if index==horizon:
                data.update(horizon_exhausted=True,observation_status="CANNOT_CONFIRM_EXPIRY_CLOSE_SUSPENDED")
            else:
                data["observation_status"]="CONFIRMED_SUSPENSION_NO_PRICE"
            continue
        op,high,low,close=quote["prices"]
        if index==1:
            opening=op
            limit=opening*(1+Decimal(target)/100)
            peak,trough=high,low
            data.update(d1_open=float(opening),tp_limit_price=float(limit))
        peak,trough=max(peak,high),min(trough,low)
        touched=high>=limit
        mfe,mae=pct(peak,opening),pct(trough,opening)
        hit10=peak>=opening*Decimal("1.10")
        hit15=peak>=opening*Decimal("1.15")
        close_return=pct(close,opening)
        ref_net,ref_status=reference_return(sessions[0],date,opening,close,segments)
        state=f"ACTIVE_D{index}"
        observation="OBSERVED_CLOSED_SESSION"
        if touched or index==horizon:
            exit_mark=limit if touched else close
            state=f"CLOSED_TP{target}" if touched else f"CLOSED_H{horizon}"
            observation="RESOLVED_FIXED_TARGET" if touched else "RESOLVED_HORIZON_CLOSE"
            exit_net,exit_status=reference_return(sessions[0],date,opening,exit_mark,segments)
            data.update(
                tp_hit_day=index if touched else None,tp_hit_date=today if touched else None,
                exit_date=today,exit_price=float(exit_mark),exit_raw_ret_pct=pct(exit_mark,opening),
                exit_reference_net_ret_pct=exit_net,exit_reference_net_status=exit_status,horizon_exhausted=index==horizon,
            )
        data.update(latest_close_date=today,latest_close=float(close),ret_close_pct=close_return,
                    reference_net_ret_close_pct=ref_net,reference_net_status=ref_status,mfe_pct=mfe,mae_pct=mae,
                    mfe10_hit=hit10,mfe15_hit=hit15,tp_hit=touched,observation_status=observation)
        point.update(
            open=float(op),high=float(high),low=float(low),close=float(close),ret_close_pct=close_return,
            reference_net_ret_close_pct=ref_net,reference_net_status=ref_status,mfe_pct=mfe,mae_pct=mae,
            mfe10_hit=hit10,mfe15_hit=hit15,tp_hit_today=touched,forward_status=state,
        )
        if state.startswith("CLOSED_"):
            break
    return {k:(state if k=="forward_status" else seed[k]) for k in SEED_FIELDS}|data


def apply_backfill(evidence,rows,asof,ledger_sha,preview,now):
    seeds,sessions,quotes=validate_evidence(evidence,rows,asof,ledger_sha,preview,now)
    segments,fee_status=checked_fees(evidence.get("fees"))
    mode=evidence["mode"]
    records=[single_observation(
        seed,sessions[seed["ticker"]],quotes,segments,asof,mode,evidence["ticker_lanes"][seed["ticker"]],
    ) for seed in seeds]
    require(all(tuple(row)==RECORD_FIELDS for row in records),"backfill JSON/CSV field schema differs")
    return records,fee_status


def output_location(location):
    dest=path_ok(location)
    root=ACTIVE_ROOT.resolve()
    require(dest.is_relative_to(root) and len(dest.relative_to(root).parts)>=2
            and re.fullmatch(r"hk[0-9A-Za-z_.-]+",dest.relative_to(root).parts[0]),
            "output must be a dedicated HK active-run subdirectory")
    return dest


def encode_json(data):
    return json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf-8")


def encode_csv(records):
    handle=io.StringIO(newline="")
    writer=csv.DictWriter(handle,fieldnames=RECORD_FIELDS,lineterminator="\n")
    writer.writeheader()
    for row in records:
        writer.writerow({key:encode_json(value).decode("utf-8") if isinstance(value,(bool,list,dict)) else value
                         for key,value in row.items()})
    return handle.getvalue().encode("utf-8")


def write_bundle(dest,records,report):
    require(not dest.exists() or (dest.is_dir() and not any(dest.iterdir())),"output destination must be empty")
    stem="sample_backfill" if report["observation_scope"]==SAMPLE_MARK else "paper_backfill"
    files={f"{stem}.json":encode_json(records),f"{stem}.csv":encode_csv(records),"backfill_report.json":encode_json(report)}
    dest.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix=f".{dest.name}.stage-",dir=dest.parent))
    try:
        for name,data in files.items():
            with (stage/name).open("xb") as file:
                file.write(data)
        os.replace(stage,dest)
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def main(argv=None):
    parser=argparse.ArgumentParser(description="Read-only-input HK-012B dated paper ledger observation backfill")
    parser.add_argument("--ledger",required=True,type=Path)
    parser.add_argument("--ledger-sha256",required=True)
    parser.add_argument("--evidence",required=True,type=Path)
    parser.add_argument("--evidence-sha256",required=True)
    parser.add_argument("--asof",required=True,type=canonical_date)
    parser.add_argument("--output-dir",required=True,type=Path)
    parser.add_argument("--allow-sample-preview",action="store_true")
    args=parser.parse_args(argv)
    try:
        dest=output_location(args.output_dir)
        ledger_path,evidence_path=path_ok(args.ledger),path_ok(args.evidence)
        require(not ledger_path.is_relative_to(dest) and not evidence_path.is_relative_to(dest),
                "output cannot contain input artifacts")
        raw=decode_ledger(read_pinned(ledger_path,args.ledger_sha256),ledger_path.suffix)
        evidence=json.loads(read_pinned(evidence_path,args.evidence_sha256))
        began=time.perf_counter()
        records,fees=apply_backfill(
            evidence,raw,args.asof,args.ledger_sha256,args.allow_sample_preview,dt.datetime.now(dt.timezone.utc),
        )
        elapsed=time.perf_counter()-began
        sample=args.allow_sample_preview
        report={
            "schema":OUTPUT_SCHEMA,"asof":args.asof.isoformat(),
            "observation_scope":SAMPLE_MARK if sample else FORMAL_MARK,
            "eligible_for_formal_statistics":not sample,"input_ledger_sha256":args.ledger_sha256,
            "input_evidence_sha256":args.evidence_sha256,"evidence_observed_at":evidence["observed_at"],
            "fee_rate_status":fees,
            "fee_reference_notes":"Proportional authorized HKD charges only. No fee rates inferred outside authenticated effective segments.",
            "excursion_notes":"Whole observed daily bars through the terminal or latest verified day. Intraday path ordering unavailable.",
            "official_clock":"As-of bounded union of the ticker's verified official Connect lanes. Confirmed suspensions consume sessions without marks.",
            "row_count":len(records),"guards":GUARDS,
            "pure_compute_seconds":elapsed,"rss_bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        }
        write_bundle(dest,records,report)
    except (ValueError,KeyError,TypeError,IndexError,AttributeError,OSError,InvalidOperation,OverflowError) as exc:
        print(f"PIT_BACKFILL_BLOCKED {exc}")
        return 3
    print(json.dumps({**report,"states":[row["forward_status"] for row in records]},ensure_ascii=False,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
