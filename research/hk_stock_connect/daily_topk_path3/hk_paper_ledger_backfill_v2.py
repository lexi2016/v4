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



# HK-012C changes the observation layer only. The frozen v1 validation code
# above still defines the original HK-012A paper ledger and quote/PIT contract.
from decimal import ROUND_CEILING


V2_SCHEMA="hk_paper_ledger_backfill_v2.v1"
V1_SOURCE_SHA="7e105c4e6f4b5ee191b806d40a1ffb4bd053df04c62a38537bd0b248a7e5246e"
CALIBRATION="CALIBRATION_CASE_ONLY"
PAPER_V2="FORMAL_PAPER_TRACK"
MVP_ENGINE="DAILY_TOPK_MVP_V1"
MVP_STATUS="EOD_CLOSE_OBSERVATION_ONLY"
ORDINARY="ORDINARY_EQUITY"
TARGETS=(2,5)
HOLD=(2,3,5)
P1=dt.date(2025,8,4)
P2=dt.date(2026,8,3)
TICK_SOURCE="https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2026/ReductionofMinimumSpreadsFAQP2_E.pdf"
BASE_BANDS=(
    ("20",".01"),("50",".02"),("100",".05"),("200",".10"),("500",".20"),("1000",".50"),
    ("2000","1"),("5000","2"),("9995","5"),
)
MVP_FIELDS=(
    "scan_date","ticker","engine","rank","top_3","top_5","alpha_quality_status","instrument_class","ledger_status",
    "forward_status","entry_basis",
)
V2_FIELDS=(
    "scan_date","ticker","engine","rank","top_3","top_5","input_ledger_family","observation_scope",
    "eligible_for_formal_statistics","alpha_quality_status","instrument_class","entry_basis","d1_date","entry_benchmark_HKD",
    "observation_asof","days_observed","forward_status_v2","next_unresolved_date","H1_diagnostic","observations","fixed_close",
    "target_grid",
)


def tick_ceil(raw,valuation_date,instrument_class):
    require(instrument_class==ORDINARY,"spread code 01 needs verified ordinary HKD equity; other instrument tables unavailable")
    require(valuation_date>=P1,"spread table applies from HKEX phase 1 only")
    require(Decimal(".01")<=raw<=Decimal("9995"),"target price is outside frozen ordinary-equity HKEX spread table")
    tail=(("10",".005"),) if valuation_date>=P2 else ((".50",".005"),("10",".01"))
    for bound,spread in ((".25",".001"),*tail,*BASE_BANDS):
        if raw<=Decimal(bound):
            step=Decimal(spread)
            result=(raw/step).to_integral_value(rounding=ROUND_CEILING)*step
            require(result<=Decimal(bound),"rounded price escaped tick band")
            return result
    raise ValueError("no ordinary-equity spread range")


def total_return(entry,close,cash=Decimal("0"),price_basis="RAW_HKD"):
    require(price_basis in ("RAW_HKD","TOTAL_RETURN_ALREADY_ADJUSTED"),"no authenticated total-return price basis")
    require(entry>0 and close>=0 and cash>=0,"invalid price/cash for total return")
    require(price_basis!="TOTAL_RETURN_ALREADY_ADJUSTED" or cash==0,
            "cash dividend cannot be added to an already total-return-adjusted series")
    return (close+cash)/entry-1


def typed_mvp(blob,suffix):
    if suffix.lower()==".json":
        data=json.loads(blob)
        require(isinstance(data,list),"seed ledger must be a JSON row array")
        return data
    require(suffix.lower()==".csv","seed ledger must be original JSON or CSV")
    reader=csv.DictReader(io.StringIO(blob.decode("utf-8-sig"),newline=""))
    require(reader.fieldnames is not None and len(reader.fieldnames)==len(set(reader.fieldnames)),
            "invalid ledger CSV headers")
    if set(reader.fieldnames)!=set(MVP_FIELDS):
        return decode_ledger(blob,suffix)
    result=[]
    for row in reader:
        require(set(row)==set(MVP_FIELDS) and None not in row.values(),"invalid MVP CSV row")
        for key in ("top_3","top_5"):
            require(row[key] in ("true","false"),"MVP CSV selector must be boolean")
            row[key]=row[key]=="true"
        row["rank"]=int(row["rank"])
        result.append(row)
    return result


def validated_mvp(rows,asof):
    claimed=set()
    for row in rows:
        require(set(row)==set(MVP_FIELDS),"MVP rows must match frozen Top-K v1 ledger fields")
        code,scan,rank=row["ticker"],canonical_date(row["scan_date"]),row["rank"]
        require(ticker_valid(code) and scan<=asof and type(rank) is int and 1<=rank<=5,
                "invalid ticker, scan date, or rank in MVP row")
        require(row["engine"]==MVP_ENGINE and row["ledger_status"]==MVP_STATUS and row["alpha_quality_status"]=="UNVALIDATED"
                and row["forward_status"]==PENDING and row["entry_basis"]=="ENTRY_BENCHMARK"
                and row["top_5"] is True and row["top_3"] is (rank<=3)
                and row["instrument_class"]==ORDINARY,"only formal pending ordinary-equity MVP rows are eligible")
        key=scan,code
        require(key not in claimed,"duplicate MVP ticker/date seed")
        claimed.add(key)
    return sorted(rows,key=lambda r:(r["scan_date"],r["rank"],r["ticker"]))


def validated_v2(evidence,rows,asof,ledger_sha,mode,now):
    require(mode in (CALIBRATION,PAPER_V2),"unknown backfill v2 mode")
    old_sample=mode==CALIBRATION
    families={"MVP_V1" if row.get("engine")==MVP_ENGINE else "HK012A_DUAL_FLOW" for row in rows}
    require(len(families)<=1,"old dual flow and MVP observations require separate ledger inputs")
    family=next(iter(families),"HK012A_DUAL_FLOW")
    require(not old_sample or family=="HK012A_DUAL_FLOW","dry-run MVP and legacy calibration cases cannot enter prospective labels")
    if family=="HK012A_DUAL_FLOW":
        seeds,sessions,quotes=validate_evidence(evidence,rows,asof,ledger_sha,old_sample,now)
        return seeds,sessions,quotes,family
    require(evidence["schema"]==EVIDENCE_SCHEMA and evidence["mode"]==FORMAL_MODE
            and canonical_date(evidence["asof"])==asof and evidence["ledger_sha256"]==ledger_sha and sha_valid(ledger_sha),
            "MVP official evidence does not bind exact as-of and ledger")
    snapshot=moment(evidence["observed_at"])
    require(snapshot<=now and snapshot.date()>=asof,"MVP snapshot is future or stale")
    seeds=validated_mvp(rows,asof)
    earliest=min(canonical_date(r["scan_date"]) for r in seeds)
    calendars=verified_calendars(evidence["calendars"],earliest,asof)
    sessions=dates_for_seeds(seeds,evidence["ticker_lanes"],calendars)
    if any(asof in dates for dates in calendars.values()):
        require(snapshot.date()>asof or snapshot.time()>=dt.time(16,10),"MVP requested Connect session not yet closed")
    first_D={}
    for row in seeds:
        code,d=row["ticker"],canonical_date(row["scan_date"])
        first_D[code]=min(first_D.get(code,d),d)
    require(isinstance(evidence["quotes"],list),"MVP OHLC evidence must be ordered")
    quotes={}
    last={}
    for item in evidence["quotes"]:
        code,d,record=verify_quote(item,snapshot,asof,sessions)
        require(d>first_D[code] and (code not in last or d>last[code]),"MVP quotes include D, duplicates or out-of-order date")
        quotes[code,d]=record
        last[code]=d
    return seeds,sessions,quotes,family


def product_class(seed,family,mode,override,evidence):
    if mode==CALIBRATION:
        require(override in (None,ORDINARY),"unsupported requested calibration spread class")
        return override
    require(override is None,"formal instrument class must come from evidence or the verified MVP ledger")
    if family=="MVP_V1":
        return seed["instrument_class"]
    row=evidence.get("instrument_class_proofs",{}).get(seed["ticker"],{})
    if good_source(row.get("source"),"PRODUCT") and sha_valid(row.get("sha256")):
        return row.get("instrument_class")
    return None


def dated_cash(evidence,code,entry,exit_day):
    # At D1 open no prior-owner cash distributions accrue to the benchmark.
    if entry==exit_day:
        return Decimal(0),"NO_POST_ENTRY_ACTION_INTERVAL"
    p=evidence.get("corporate_actions",{}).get(code)
    if not p:
        return None,"CORPORATE_ACTION_COVERAGE_UNAVAILABLE"
    try:
        require(p["status"]=="VERIFIED_COMPLETE" and p["price_basis"]=="RAW_HKD"
                and good_source(p["source"],"ACTION") and sha_valid(p["source_sha256"]),
                "unauthenticated company action coverage")
        require(canonical_date(p["covered_from"])<=entry<=exit_day<=canonical_date(p["covered_through"]),
                "company action coverage does not span entry through mark")
        values=[]
        seen=set()
        for row in p["records"]:
            effective=canonical_date(row["ex_date"])
            if not entry<effective<=exit_day:
                continue
            key=row["event_id"]
            require(key not in seen and row["type"]=="CASH_DIVIDEND" and row["currency"]=="HKD"
                    and row.get("selected_equivalent") is True,"duplicate or non-cash corporate action needs verified normalization")
            seen.add(key)
            amount=Decimal(str(row["cash_per_share"]))
            require(amount.is_finite() and amount>=0,"invalid cash amount")
            values.append(amount)
        return sum(values,Decimal(0)),"VERIFIED_RAW_PRICE_PLUS_ONCE_CASH"
    except (ValueError,KeyError,TypeError,AttributeError,InvalidOperation,OverflowError):
        return None,"ACTION_RATIO_CASH_OR_PROVENANCE_UNAVAILABLE"


def adjusted_result(evidence,code,entry,exit_date,base,price,segments):
    cash,action_status=dated_cash(evidence,code,entry,exit_date)
    if cash is None:
        return None,None,"CANNOT_CONFIRM",action_status
    tr=total_return(base,price,cash)
    buy=next((b for start,stop,b,_ in segments if start<=entry and (stop is None or entry<stop)),None)
    sell=next((s for start,stop,_,s in segments if start<=exit_date and (stop is None or exit_date<stop)),None)
    if buy is None or sell is None:
        return float(tr*100),None,"CANNOT_CONFIRM",action_status
    fee_return=float(((price*(1-sell)+cash)/(base*(1+buy))-1)*100)
    return float(tr*100),fee_return,"REFERENCE_PROPORTIONAL_HKD",action_status


def outcome(y,day,mark,base,evidence,segments):
    if mark is None:
        return {"price_HKD":None,"ret_raw_pct":None,"total_return_pct":None,"reference_net_ret_pct":None,
                "reference_net_status":"CANNOT_CONFIRM","corporate_action_status":"MARK_UNAVAILABLE"}
    tr,net,net_status,act=adjusted_result(evidence,y["ticker"],y["entry_day"],day,base,mark,segments)
    return {"price_HKD":float(mark),"ret_raw_pct":pct(mark,base),"total_return_pct":tr,
            "reference_net_ret_pct":net,"reference_net_status":net_status,"corporate_action_status":act}


def observation_label(d,quote,index):
    prices=quote["prices"]
    scope={"date":d.isoformat(),"days_elapsed":index,"quote_status":quote["status"],"source":quote["source"],
           "source_sha256":quote["source_sha256"],"observed_at":quote["observed_at"]}
    return scope | dict(zip(("open_HKD","high_HKD","low_HKD","close_HKD"),
                            [float(x) for x in prices] if prices else [None]*4,strict=True))


def next_path(seed,sessions,quotes,asof,mode):
    ticker=seed["ticker"]
    start=canonical_date(seed["scan_date"])
    candidates=[d for d in sessions if start<d<=asof][:1 if mode==CALIBRATION else 5]
    path=[]
    gap=None
    state=PENDING
    for d in candidates:
        record=quotes.get((ticker,d))
        if record is None:
            gap=d
            break
        path.append((d,record))
        if len(path)==1 and record["prices"] is None:
            state="SKIPPED_D1_SUSPENDED"
            break
        state=f"OBSERVED_D{len(path)}"
    return candidates,path,gap,state


def grid_for(row,path,base,evidence,segments):
    h1=None
    fixed={}
    grid=[]
    entry=row["entry_day"]
    if base is not None:
        d1=path[0][1]["prices"]
        h1={"kind":"H1_DIAGNOSTIC_ONLY","mfe_pct":pct(d1[1],base),"mae_pct":pct(d1[2],base),
            "open_to_close_pct":pct(d1[3],base),
            **outcome(row,entry,d1[3],base,evidence,segments)}
    for h in HOLD:
        mature=base is not None and len(path)>=h
        until=path[:h]
        d,point=until[-1] if mature else (None,None)
        closing=point["prices"][3] if mature and point["prices"] is not None else None
        fixed[str(h)]={"status":"MATURE" if closing is not None else "MATURE_SUSPENDED_CLOSE_UNAVAILABLE" if mature else "IMMATURE",
                       "session_date":d.isoformat() if d else None,
                       **outcome(row,d,closing,base,evidence,segments)}
        for theta in TARGETS:
            target=None
            if base is not None:
                try:
                    target=tick_ceil(base*(1+Decimal(theta)/100),entry,row["instrument_class"])
                except ValueError:
                    pass
            touches=[(i,date) for i,(date,q) in enumerate(until,1)
                     if target is not None and q["prices"] is not None and q["prices"][1]>=target]
            first=touches[0] if mature and touches else None
            touched=bool(first) if mature and target is not None else None
            if first is not None:
                model_day,model_mark=first[1],target
            else:
                model_day,model_mark=d,closing if mature and target is not None else None
            quote_supported={"status":"UNVERIFIED","actual_fill":None,"return_pct":None}
            label={
                "h":h,"theta_pct":theta,"primary_observation_cell":h==5 and theta==5,
                "tick_source":TICK_SOURCE,"entry_basis":"ENTRY_BENCHMARK",
                "target_price_HKD":float(target) if target is not None else None,
                "maturity_status":"MATURE" if mature else "IMMATURE",
                "TOUCH_ONLY":{"touch":touched,"first_touch_day":first[0] if first else None,
                              "first_touch_date":first[1].isoformat() if first else None,
                              "observed_so_far":bool(touches) if target is not None else None},
                "MODEL_ASSUMED":{"status":"ASSUMED_TARGET_TOUCH_LIMIT" if first else "ASSUMED_FIXED_CLOSE" if model_mark else "NA",
                                 "modeled_exit_date":model_day.isoformat() if model_mark is not None else None,
                                 "actual_fill":None,**outcome(row,model_day,model_mark,base,evidence,segments)},
                "QUOTE_SUPPORTED":quote_supported,
            }
            grid.append(label)
    return h1,fixed,grid


def backfill_v2(evidence,rows,asof,ledger_sha,mode,now,override=None):
    seeds,sessions,quotes,family=validated_v2(evidence,rows,asof,ledger_sha,mode,now)
    segments,fee_status=checked_fees(evidence.get("fees"))
    out=[]
    for seed in seeds:
        ticker=seed["ticker"]
        supported=product_class(seed,family,mode,override,evidence)
        candidate,path,gap,state=next_path(seed,sessions[ticker],quotes,asof,mode)
        entry=path[0][0] if path else None
        base=path[0][1]["prices"][0] if path and path[0][1]["prices"] is not None else None
        raw={"ticker":ticker,"entry_day":entry,"instrument_class":supported}
        h1,fixed,grid=grid_for(raw,path,base,evidence,segments)
        result={
            "scan_date":seed["scan_date"],"ticker":ticker,"engine":seed["engine"],"rank":seed.get("rank"),
            "top_3":seed.get("top_3"),"top_5":seed.get("top_5"),"input_ledger_family":family,
            "observation_scope":mode,"eligible_for_formal_statistics":mode==PAPER_V2,
            "alpha_quality_status":"UNVALIDATED","instrument_class":supported,"entry_basis":"ENTRY_BENCHMARK",
            "d1_date":candidate[0].isoformat() if candidate else None,"entry_benchmark_HKD":float(base) if base is not None else None,
            "observation_asof":asof.isoformat(),"days_observed":len(path),"forward_status_v2":state,
            "next_unresolved_date":gap.isoformat() if gap else None,"H1_diagnostic":h1,
            "observations":[observation_label(d,q,i) for i,(d,q) in enumerate(path,1)],
            "fixed_close":fixed,"target_grid":grid,
        }
        require(tuple(result)==V2_FIELDS,"v2 observation schema drift")
        out.append(result)
    return out,fee_status,family


def encode_json(data):
    return json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf8")


def publish(dest,rows,report):
    require(not dest.exists() or (dest.is_dir() and not any(dest.iterdir())),"v2 immutable output destination must be empty")
    dest.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix=f".{dest.name}.stage-",dir=dest.parent))
    try:
        with (stage/"observations.json").open("xb") as f:
            f.write(encode_json(rows))
        with (stage/"observations.csv").open("x",encoding="utf8",newline="") as f:
            writer=csv.DictWriter(f,V2_FIELDS,lineterminator="\n")
            writer.writeheader()
            writer.writerows({k:encode_json(v).decode() if isinstance(v,(list,dict,bool)) else v for k,v in row.items()}
                             for row in rows)
        with (stage/"backfill_report.json").open("xb") as f:
            f.write(encode_json(report))
        os.replace(stage,dest)
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def main(argv=None):
    parser=argparse.ArgumentParser(description="HK-012C separate paper-label v2, raw touch never means actual fill")
    parser.add_argument("--ledger",required=True,type=Path)
    parser.add_argument("--ledger-sha256",required=True)
    parser.add_argument("--evidence",required=True,type=Path)
    parser.add_argument("--evidence-sha256",required=True)
    parser.add_argument("--asof",required=True,type=canonical_date)
    parser.add_argument("--output-dir",required=True,type=Path)
    parser.add_argument("--mode",required=True,choices=(CALIBRATION,PAPER_V2))
    parser.add_argument("--instrument-class",choices=(ORDINARY,))
    args=parser.parse_args(argv)
    try:
        dest=path_ok(args.output_dir)
        root=ACTIVE_ROOT.resolve()
        require(dest.is_relative_to(root) and len(dest.relative_to(root).parts)>=2,"v2 output must be under a dedicated active HK run")
        require(not path_ok(args.ledger).is_relative_to(dest) and not path_ok(args.evidence).is_relative_to(dest),
                "v2 output cannot contain or overwrite inputs")
        seeds=typed_mvp(read_pinned(args.ledger,args.ledger_sha256),args.ledger.suffix)
        evidence=json.loads(read_pinned(args.evidence,args.evidence_sha256))
        start=time.perf_counter()
        rows,fee,family=backfill_v2(evidence,seeds,args.asof,args.ledger_sha256,args.mode,dt.datetime.now(HK),args.instrument_class)
        report={
            "schema":V2_SCHEMA,"observation_scope":args.mode,"eligible_for_formal_statistics":args.mode==PAPER_V2,
            "asof":args.asof.isoformat(),"input_ledger_family":family,"row_count":len(rows),
            "ledger_sha256":args.ledger_sha256,"evidence_sha256":args.evidence_sha256,
            "script_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),"known_unchanged_v1_sha256":V1_SOURCE_SHA,
            "tick_table_source":TICK_SOURCE,"fee_rate_status":fee,"guardrails":GUARDS,
            "primary_endpoint":"Top-5 H5 fixed-close net and reference-market increment in prospective evidence, unvalidated",
            "pure_compute_seconds":time.perf_counter()-start,"rss_bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        }
        publish(dest,rows,report)
    except (ValueError,KeyError,TypeError,IndexError,AttributeError,OSError,InvalidOperation,OverflowError) as exc:
        print(f"V2_BACKFILL_BLOCKED {exc}")
        return 3
    print(json.dumps({k:report[k] for k in ("observation_scope","row_count","fee_rate_status","pure_compute_seconds","rss_bytes")},
                     ensure_ascii=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
