from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import io
import json
import math
import os
import re
import resource
import shutil
import statistics
import struct
import tempfile
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import hk_topk_binding_r1 as binding


HK = ZoneInfo("Asia/Hong_Kong")
ROOT = Path("/Users/lexi/Desktop/学习/agents调试/_active_runs")
OUTPUT_SCHEMA = "hk_daily_topk_mvp_result.v1"
INPUT_SCHEMA = "hk_daily_topk_mvp_input.v1"
SCORING_VERSION = "daily_topk_mvp_v1"
FORMAL = "EOD_CLOSE"
DRYRUN = "CONTRACT_DRYRUN_BEFORE_T0"
SHA = re.compile(r"^[0-9a-f]{64}$")
TICKER = re.compile(r"^[0-9]{5}$")
ADJUSTED = frozenset(("VERIFIED_NO_ADJUSTMENT", "VERIFIED_TOTAL_RETURN"))
PERMISSIONS = frozenset(("BUY_SELL", "SELL_ONLY", "NOT_LISTED"))
FEATURES = ("LIQREC","CLV","REV3_MKT")
DIAGNOSTICS = ("M3_05_flag","B20","B60","HV20_ew","P2_B","P2_C","US1_Thin_C")
NOT_USED = (
    "sector_pit","beta_neutralization","short_selling","southbound","ccass","overnight_us",
    "regime_prob_weights","spline","RSIRES_in_score","DistributionRisk_in_score",
)
GUARDS = {
    "STRICT_PIT":True,"RESEARCH_ONLY":True,"FIT":0,"P5.15":"0/0/0/0","V2.1":0,
    "SEALED_OOT_V2_TOUCH":0,"NO_GO":True,"orders":0,"production_allowed":False,
    "buy_gate_updated":False,"orders_sent":False,
}
OFFICIAL_HOSTS = frozenset(("www.hkex.com.hk","www.hkexnews.hk","www3.hkexnews.hk","www.sse.com.cn","query.sse.com.cn","www.szse.cn"))


def require(ok,message):
    if not ok:
        raise ValueError(message)


def sha_valid(value):
    return isinstance(value,str) and SHA.fullmatch(value) is not None


def code_valid(value):
    return isinstance(value,str) and TICKER.fullmatch(value) is not None


def number(x):
    return type(x) in (int,float) and math.isfinite(x)


def day(value):
    parsed = dt.date.fromisoformat(value)
    require(parsed.isoformat()==value,"noncanonical session date")
    return parsed


def moment(value):
    x = dt.datetime.fromisoformat(value)
    require(x.utcoffset() is not None,"evidence timestamp has no timezone")
    return x.astimezone(HK)


def cutoff(date):
    return dt.datetime.combine(date,dt.time(16,30),HK)


def eligible_time(record,signal):
    try:
        timing=record["times"]
        published,seen,verified = [moment(timing[k]) for k in ("source_publish_time","first_seen_time","validation_completed_time")]
        signed=moment(timing["available_at"])
        return seen<=verified and signed==max(published,seen,verified) and signed<=signal
    except (KeyError,TypeError,ValueError,AttributeError):
        return False


def valid_source(value):
    if not isinstance(value,str):
        return False
    url=urlsplit(value)
    return url.scheme=="https" and url.hostname in OFFICIAL_HOSTS and url.username is None and url.password is None


def visible(record, date, mode):
    # Dryrun admits the explicit archive for engineering use only. It never manufactures an early publication timestamp.
    return mode==DRYRUN or eligible_time(record,cutoff(date))


def read_pinned(path,pin,max_bytes=35_000_000):
    require("2024_plus" not in path.absolute().parts,"sealed path forbidden")
    loc=path.resolve(strict=True)
    require("2024_plus" not in loc.parts and loc.is_file() and loc.stat().st_size<=max_bytes,
            "sealed or out-of-budget input forbidden")
    blob=loc.read_bytes()
    require(sha_valid(pin) and hashlib.sha256(blob).hexdigest()==pin,"independent pinned input bytes do not match")
    return blob


def read_input(blob):
    if blob.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
            blob=stream.read(50_000_001)
        require(len(blob)<=50_000_000,"daily projected input decompression exceeds bound")
    result=json.loads(blob)
    require(isinstance(result,dict),"expected JSON object for daily ranked projection")
    return result


def quantile(sorted_values,probability):
    frac=(len(sorted_values)-1)*probability
    lo=math.floor(frac)
    hi=math.ceil(frac)
    return sorted_values[lo]+(sorted_values[hi]-sorted_values[lo])*(frac-lo)


def z_mad(values):
    support=sorted(x for x in values.values() if number(x))
    if not support:
        return {}
    lower,upper=quantile(support,.01),quantile(support,.99)
    clipped={code:min(upper,max(lower,x)) for code,x in values.items() if number(x)}
    center=statistics.median(clipped.values())
    mad=statistics.median(abs(x-center) for x in clipped.values())
    if mad==0:
        return dict.fromkeys(clipped,0.0)
    return {code:min(4.0,max(-4.0,(x-center)/(1.4826*mad))) for code,x in clipped.items()}


def ratios_rsi(closes):
    tail=[]
    for price in reversed(closes):
        if not number(price) or price<=0:
            break
        tail.append(price)
    if len(tail)<15:
        return None,None
    tail.reverse()
    moves=[b-a for a,b in zip(tail,tail[1:])]
    gains=[max(x,0.) for x in moves]
    losses=[max(-x,0.) for x in moves]
    gm,lm=math.fsum(gains[:14])/14,math.fsum(losses[:14])/14
    for g,l in zip(gains[14:],losses[14:],strict=True):
        gm,lm=(13*gm+g)/14,(13*lm+l)/14

    def finish(g,l):
        return 100*g/(g+l) if g+l else 50.

    return finish(gm,lm),finish(math.fsum(gains[-14:]),math.fsum(losses[-14:]))


def positive(x):
    return number(x) and x>0


def ohlc_valid(row):
    o,h,l,c=(row.get(k) for k in ("open","high","low","close"))
    return all(positive(x) for x in (o,h,l,c)) and l<=min(o,c)<=max(o,c)<=h


def visible_data(payload,signal,mode):
    calendar=payload["calendar"]
    require(calendar.get("complete") is True and sha_valid(calendar.get("sha256")) and valid_source(calendar.get("source")),
            "official Connect calendar provenance incomplete")
    require(visible(calendar,signal,mode),"official calendar not available at EOD_CLOSE")
    dates=[day(value) for value in payload["sessions"] if day(value)<=signal]
    require(dates==sorted(set(dates)) and dates and dates[-1]==signal and all(date.weekday()<5 for date in dates),
            "ranking date not an ordered verified Connect session")
    sessions={date:i for i,date in enumerate(dates)}
    universe={}
    for date,snapshot in payload["universes"].items():
        parsed=day(date)
        if parsed>signal:
            continue
        require(parsed in sessions,"universe appears on an unverified past session")
        if not (snapshot.get("complete") is True and sha_valid(snapshot.get("sha256")) and visible(snapshot,parsed,mode)):
            continue
        source=snapshot.get("source")
        if not valid_source(source):
            continue
        rows={}
        for row in snapshot["rows"]:
            code=row["ticker"]
            require(code_valid(code) and code not in rows,"duplicate or invalid dated official ticker")
            require(row.get("sh") in PERMISSIONS and row.get("sz") in PERMISSIONS,"unknown lane trade qualification")
            start=day(row["effective_from"])
            end=day(row["effective_to"]) if row.get("effective_to") else None
            require(end is None or start<end,"invalid qualification effective interval")
            if start<=parsed and (end is None or parsed<end):
                if visible(row if "times" in row else snapshot,parsed,mode):
                    rows[code]=row
                else:
                    rows[code]={"ticker":code,"qualification_available":False}
        universe[parsed]=rows
    bars={}
    encountered=set()
    for row in payload["bars"]:
        parsed=day(row["date"])
        if parsed>signal:
            continue
        code=row["ticker"]
        require(parsed in sessions and code_valid(code),"past bar escapes the official session/ticker projection")
        key=(parsed,code)
        require(key not in encountered,"duplicate projected date/ticker bar")
        encountered.add(key)
        if visible(row,signal,mode):
            bars[key]=row
    return dates,universe,bars


def evaluate_rank(payload,signal,mode,asset_lookup=None):
    require(payload["schema"]==INPUT_SCHEMA and day(payload["signal_date"])==signal,"rank input date or schema mismatch")
    require(mode in (FORMAL,DRYRUN),"ranking mode not allowed")
    dates,universe,bars=visible_data(payload,signal,mode)
    lookup={date:i for i,date in enumerate(dates)}

    def prior(date,n):
        index=lookup[date]
        return dates[index-n:index] if index>=n else []

    def bar(date,code,context):
        item=bars.get((date,code))
        return item if item is not None and visible(item,context,mode) else {}

    def dated_return(date,code,context):
        item=bar(date,code,context)
        state=item.get("return_state")
        if state not in ADJUSTED or not sha_valid(item.get("return_source_sha256")):
            return None
        proof=item.get("return_times")
        if mode==FORMAL and (proof is None or not eligible_time({"times":proof},cutoff(context))):
            return None
        if state=="VERIFIED_TOTAL_RETURN":
            value=item.get("adjusted_return")
            return float(value) if number(value) and value>=-1.0 else None
        lag=prior(date,1)
        previous=bar(lag[0],code,context).get("close") if lag else None
        now=item.get("close")
        return now/previous-1 if positive(now) and positive(previous) else None

    def turnover_median(date,code):
        history=prior(date,20)
        values=[bar(old,code,date).get("amount") for old in history]
        return statistics.median(values) if len(values)==20 and all(number(x) and x>=0 for x in values) else None

    def verified_class(date,row):
        return asset_lookup(date,row) if asset_lookup is not None else None

    def eligible_pool(date):
        roster=universe.get(date)
        if roster is None:
            return None,{},{}
        state={}
        medians={}
        for code,row in roster.items():
            if row.get("qualification_available") is False:
                state[code]=([],["OFFICIAL_ROW_NOT_AVAILABLE_BY_CUTOFF"])
                continue
            if "BUY_SELL" not in (row["sh"],row["sz"]):
                state[code]=(["NON_BUYABLE"],[])
                continue
            actual_class=verified_class(date,row)
            if actual_class is not None and actual_class!="ORDINARY_EQUITY":
                state[code]=(["PROVEN_NON_ORDINARY_EQUITY"],[])
                continue
            item=bar(date,code,date)
            failures,unknown=[],[]
            if actual_class is None:
                unknown.append("ORDINARY_EQUITY_PROOF_UNAVAILABLE")
            fields=[("D_CLOSE",item.get("close"),1.),("D_AMOUNT",item.get("amount"),10_000_000.)]
            medians[code]=turnover_median(date,code)
            fields.append(("PRIOR20_MEDIAN_TURNOVER",medians[code],10_000_000.))
            for label,value,floor in fields:
                if not number(value):
                    unknown.append(label+"_UNAVAILABLE")
                elif value<floor:
                    failures.append(label+"_BELOW_FLOOR")
            if row.get("suspended") is True:
                failures.append("CONFIRMED_SUSPENSION")
            elif row.get("suspended") is not False:
                unknown.append("SUSPENSION_STATUS_UNAVAILABLE")
            if not ohlc_valid(item):
                unknown.append("D_OHLC_UNAVAILABLE_OR_INVALID")
            volume=item.get("volume")
            if not number(volume):
                unknown.append("D_VOLUME_UNAVAILABLE")
            elif volume<=0:
                failures.append("D_VOLUME_NOT_POSITIVE")
            if row.get("sfc_gate")=="ACTIVE_VETO":
                failures.append("SFC_ACTIVE_VETO")
            elif row.get("sfc_gate")!="NO_ACTIVE_MATCH":
                unknown.append("SFC_INDEX_MATCH_UNAVAILABLE")
            if row.get("adjustment_status") not in ADJUSTED:
                unknown.append("ADJ_UNCERTAIN")
            elif item.get("return_state")!=row["adjustment_status"] or dated_return(date,code,date) is None:
                unknown.append("ADJ_RETURN_UNAVAILABLE")
            state[code]=(failures,unknown)
        pool=sorted(code for code,(failures,unknown) in state.items() if not failures and not unknown)
        return pool,state,medians

    recent=dates[-3:]
    market={}
    pools={}
    for date in recent:
        members,checks,medians=eligible_pool(date)
        pools[date]=(members,checks,medians)
        unknown=sum(not failures and bool(gaps) for failures,gaps in checks.values())
        returns=[dated_return(date,code,date) for code in members or []]
        same_d=len(returns)>0 and all(value is not None for value in returns)
        ready=members is not None and not unknown and same_d
        market[date]={"status":"VERIFIED_FULL_DATED_U_TRADE" if ready else "CANNOT_CONFIRM",
                      "eligible_N":len(members) if members is not None else None,
                      "unresolved_possible_members":unknown if members is not None else None,
                      "r_ew":math.fsum(returns)/len(returns) if ready else None}
    members,checks,medians=pools[signal]
    members=members or []
    hist_before=prior(signal,20)
    shocks,turn_ratios,clv,rev={},{},{},{}
    metric_gaps={code:[] for code in members}
    for code in members:
        current=bar(signal,code,signal)
        day_r=dated_return(signal,code,signal)
        turnovers=[bar(date,code,signal).get("amount") for date in hist_before]
        historical_returns=[dated_return(date,code,signal) for date in hist_before]
        if len(hist_before)==20 and all(positive(x) for x in turnovers) and all(r is not None for r in historical_returns):
            ll=[math.log(abs(r)/(v/1e6)+1e-12) for r,v in zip(historical_returns,turnovers,strict=True)]
            now=math.log(abs(day_r)/(current["amount"]/1e6)+1e-12)
            shocks[code]=now-statistics.median(ll)
        else:
            metric_gaps[code].append("ILLIQ_PRIOR20_HISTORY_UNAVAILABLE")
        turn_ratios[code]=math.log((current["amount"]+1e-6)/(medians[code]+1e-6))
        h,l,c=(current[k] for k in ("high","low","close"))
        clv[code]=(c-l)/(h-l) if h>l else .5
        returns=[dated_return(date,code,date) for date in recent]
        market_returns=[market[date]["r_ew"] for date in recent]
        if len(recent)==3 and all(x is not None for x in returns+market_returns):
            rev[code]=-math.fsum(a-b for a,b in zip(returns,market_returns,strict=True))
        else:
            metric_gaps[code].append("REV3_DATED_MARKET_OR_OWN_RETURN_UNAVAILABLE")
    z_shock,z_ratio=z_mad(shocks),z_mad(turn_ratios)
    z_liq=z_mad({code:.5*(-z_shock[code])+.5*z_ratio[code] for code in z_shock.keys() & z_ratio.keys()})
    z_clv,z_rev=z_mad(clv),z_mad(rev)
    scores={code:.40*z_liq[code]+.35*z_clv[code]+.25*z_rev[code]
            for code in sorted(z_liq.keys() & z_clv.keys() & z_rev.keys())}
    sorted_codes=sorted(scores,key=lambda code:(-scores[code],-medians[code],code))
    ranks={code:index for index,code in enumerate(sorted_codes,1)}
    kth={k:scores[sorted_codes[k-1]] if len(sorted_codes)>=k else None for k in (3,5)}
    result=[]
    official=universe.get(signal,{})
    is_buyable=lambda code:"BUY_SELL" in (official[code].get("sh"),official[code].get("sz"))
    diagnostic=payload.get("diagnostics",{})
    for code in sorted(official.keys() | {c for date,c in bars if date==signal}):
        fail,gap=checks.get(code,([],["D_OFFICIAL_QUALIFICATION_UNAVAILABLE"]))
        wilder,cutler=ratios_rsi([bar(date,code,signal).get("close") for date in dates])
        raw=diagnostic.get(code,{})
        diag={name:raw.get(name) for name in DIAGNOSTICS} if visible(raw,signal,mode) else dict.fromkeys(DIAGNOSTICS)
        rank=ranks.get(code)
        result.append({
            "ticker":code,"official_buyable":code in official and is_buyable(code),
            "qualification":official.get(code),
            "verified_instrument_class":verified_class(signal,official[code]) if code in official else None,
            "hard_filter_pass":code in members,
            "hard_filter_observed_failures":fail,"hard_filter_unknown_fields":gap,
            "score_field_gaps":metric_gaps.get(code,[]),"D_open":bar(signal,code,signal).get("open"),
            "D_high":bar(signal,code,signal).get("high"),"D_low":bar(signal,code,signal).get("low"),
            "D_close":bar(signal,code,signal).get("close"),"D_turnover_HKD":bar(signal,code,signal).get("amount"),
            "median_turnover_20d_HKD":medians.get(code),"adjusted_return_D":dated_return(signal,code,signal),
            "LIQREC":z_liq.get(code),"CLV":z_clv.get(code),"REV3_MKT":z_rev.get(code),
            "cross_sectional_score":scores.get(code),"score_float64_hex":struct.pack(">d",scores[code]).hex() if rank else None,
            "rank":rank,"top_3":rank is not None and rank<=3,"top_5":rank is not None and rank<=5,
            "kth_score_3":kth[3],"kth_score_5":kth[5],
            "data_quality":"RANKABLE_ARCHIVED_ENGINEERING_ONLY" if rank and mode==DRYRUN else
                           "RANKABLE" if rank else "HARD_FILTER_EXCLUDED" if fail else "CANNOT_CONFIRM",
            "alpha_quality_status":"UNVALIDATED","low_conviction":True,"warmup_status":"WARMUP_PENDING",
            "signal_clock":"EOD_CLOSE_1630_HKT","Wilder_RSI14":wilder,"Cutler_RSI14":cutler,
            "RSIGAP":wilder-cutler if wilder is not None and cutler is not None else None,**diag,
        })
    by_code={r["ticker"]:r for r in result}
    return {
        "schema":OUTPUT_SCHEMA,"scoring_version":SCORING_VERSION,"mode":mode,"signal_date":signal.isoformat(),
        "research_selection_count":0,"selection_count":0,"eligible_for_effect_evaluation":False,"alpha_quality_status":"UNVALIDATED",
        "low_conviction":True,"warmup_status":"WARMUP_PENDING","signal_clock":"EOD_CLOSE_1630_HKT","guards":GUARDS,
        "NOT_USED":list(NOT_USED),"kth_score_3":kth[3],"kth_score_5":kth[5],
        "coverage_funnel":{"N_official_buyable":sum(is_buyable(code) for code in official),
                           "N_hard_filter_pass":len(members),"N_score_fields_complete":len(scores),
                           "N_rankable":len(scores),"N_TopK":min(5,len(scores))},
        "D_universe_status":"DATED_PROOF_AVAILABLE" if signal in universe else "CANNOT_CONFIRM",
        "dated_market_returns":{date.isoformat():row for date,row in market.items()},
        "hard_reason_counts":dict(sorted(Counter(r for failed,unknown in checks.values() for r in failed+unknown).items())),
        "score_reason_counts":dict(sorted(Counter(r for reasons in metric_gaps.values() for r in reasons).items())),
        "rows":result,"Top3":[by_code[c] for c in sorted_codes[:3]],"Top5":[by_code[c] for c in sorted_codes[:5]],
        "asset_class_counts":dict(sorted(Counter(row["verified_instrument_class"] or "UNKNOWN"
                                                 for row in result if row["official_buyable"]).items())),
    }


def bytes_sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file,"sha256").hexdigest()


def projected(row, *omitted):
    return {key:value for key,value in row.items() if key not in ("source_binding", *omitted)}


def bind_formal_projection(bundle,payload,signal):
    calendar=payload["calendar"]
    require(not any(day(value)>signal for value in payload["sessions"]),
            "formal projection includes sessions after D")
    receipt=bundle.bind(calendar,"CALENDAR",{**projected(calendar),"sessions":payload["sessions"]})
    require(calendar["sha256"]==receipt["raw_sha256"],"calendar SHA disagrees with raw evidence")
    for date,snapshot in payload["universes"].items():
        if day(date)<=signal:
            receipt=bundle.bind(snapshot,"UNIVERSE",{**projected(snapshot),"date":date})
            require(snapshot["sha256"]==receipt["raw_sha256"],"universe SHA disagrees with raw evidence")
    for row in payload["bars"]:
        if day(row["date"])>signal:
            continue
        returned = ("return_state","return_source_sha256","return_times","adjusted_return","return_binding")
        bundle.bind(row,"BAR",projected(row,*returned))
        if row.get("return_state") in ADJUSTED:
            return_row = {key:row[key] for key in ("date","ticker","return_state","return_source_sha256")}
            return_row.update({"times":row["return_times"],"adjusted_return":row.get("adjusted_return")})
            receipt = bundle.bind({"source_binding":row["return_binding"]},"RETURN",return_row)
            require(row["return_source_sha256"]==receipt["raw_sha256"],"adjusted return SHA disagrees with raw evidence")
    for code,row in payload.get("diagnostics",{}).items():
        bundle.bind(row,"DIAGNOSTIC",{**projected(row),"ticker":code,"date":signal.isoformat()})


def check_freeze(args,payload,script,contract,bundle=None):
    if args.mode==DRYRUN:
        return None
    require(bundle is not None,"formal ranking requires a separately pinned standalone manifest")
    require(args.freeze_proof and args.freeze_proof_sha256 and args.witness_key,
            "formal ranking requires independent dated freeze witness")
    proof_path=binding.path_inside(bundle.root,args.freeze_proof)
    freeze=read_pinned(proof_path,args.freeze_proof_sha256,500_000)
    pin=os.environ.get(binding.WITNESS_PIN_VAR)
    require(sha_valid(pin),"no approved independent witness key")
    key_path=binding.path_inside(bundle.root,args.witness_key)
    witness=binding.authenticate_witness(freeze,read_pinned(key_path,pin,32),script,contract,bundle.sha256)
    formed,witnessed=moment(witness["formed_at"]),moment(witness["witnessed_at"])
    require(formed<=witnessed and cutoff(args.signal_date)<=dt.datetime.now(HK),
            "invalid witness sequence or formal EOD_CLOSE has not occurred")
    witnessed_t0=day(witness["t0"])
    require(witnessed<cutoff(witnessed_t0),"freeze witness is not pre-cutoff")
    for kind,receipt,_ in bundle.row_cache.values():
        require(eligible_time(receipt,witnessed),f"{kind} evidence unavailable at independent witness instant")
    for authority in bundle.entries.values():
        if authority["role"]=="RAW_ASSET_AUTHORITY":
            require(eligible_time(authority,witnessed),"asset authority unavailable at independent witness instant")
    require(day(payload["calendar"]["covered_from"])<=witnessed.date(),
            "official session calendar does not cover the witness boundary")
    candidates=[day(x) for x in payload["sessions"] if witnessed<cutoff(day(x))<=cutoff(args.signal_date)]
    require(candidates and candidates==sorted(set(candidates)) and witnessed_t0==candidates[0],
            "no independently bound first verified Connect EOD cutoff after witness")
    return witnessed_t0.isoformat()


def safe_output(path):
    dest=path.resolve()
    root=ROOT.resolve()
    require(dest.is_relative_to(root) and len(dest.relative_to(root).parts)>=2 and "2024_plus" not in dest.parts,
            "output must be a dedicated active-run child")
    require(not dest.exists() or (dest.is_dir() and not any(dest.iterdir())),"output destination must be empty")
    return dest


def topk_ledger(report):
    top3,top5=report["Top3"],report["Top5"]
    require(len(top5)==report["coverage_funnel"]["N_TopK"] and top3==top5[:3]
            and len({row["ticker"] for row in top5})==len(top5)
            and all(row["rank"]==index and row["top_3"]==(index<=3) and row["top_5"]
                    and row["verified_instrument_class"]=="ORDINARY_EQUITY" and row["hard_filter_pass"]
                    for index,row in enumerate(top5,1)), "TopK ranking/report/ledger parity violation")
    return [{"scan_date":report["signal_date"],"ticker":row["ticker"],"engine":"DAILY_TOPK_MVP_V1",
             "rank":row["rank"],"top_3":row["top_3"],"top_5":True,"alpha_quality_status":"UNVALIDATED",
             "instrument_class":row["verified_instrument_class"],"ledger_status":"EOD_CLOSE_OBSERVATION_ONLY",
             "forward_status":"PENDING_D1_OPEN","entry_basis":"ENTRY_BENCHMARK"}
            for row in top5]


def write_results(dest,report):
    ledger=topk_ledger(report)
    dest.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix=f".{dest.name}.stage-",dir=dest.parent))
    try:
        with (stage/"ranking.json").open("x",encoding="utf8") as file:
            json.dump(report,file,ensure_ascii=False,separators=(",",":"),allow_nan=False)
        if report["mode"]==FORMAL:
            with (stage/"ledger.json").open("x",encoding="utf8") as file:
                json.dump(ledger,file,ensure_ascii=False,separators=(",",":"),allow_nan=False)
        os.replace(stage,dest)
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def main(argv=None):
    parser=argparse.ArgumentParser(description="Frozen daily Top-K MVP v1, no fit or historic backtest")
    parser.add_argument("--input",type=Path,required=True)
    parser.add_argument("--input-sha256",required=True)
    parser.add_argument("--signal-date",type=day,required=True)
    parser.add_argument("--mode",choices=(DRYRUN,FORMAL),required=True)
    parser.add_argument("--output-dir",type=Path,required=True)
    parser.add_argument("--input-manifest",type=Path)
    parser.add_argument("--input-manifest-sha256")
    parser.add_argument("--bundle-root",type=Path)
    parser.add_argument("--witness-key",type=Path)
    parser.add_argument("--freeze-proof",type=Path)
    parser.add_argument("--freeze-proof-sha256")
    args=parser.parse_args(argv)
    try:
        dest=safe_output(args.output_dir)
        require(not args.input.resolve().is_relative_to(dest),"output cannot contain input evidence")
        bundle=None
        manifest_args=(args.bundle_root,args.input_manifest,args.input_manifest_sha256)
        require(not any(manifest_args) or all(manifest_args),"manifest root, file and independent pin are atomic arguments")
        if all(manifest_args):
            bundle_root=args.bundle_root.resolve(strict=True)
            require(bundle_root.is_relative_to(ROOT) and bundle_root!=ROOT,
                    "evidence bundle must be an isolated active-run child")
            bundle=binding.Bundle(bundle_root,args.input_manifest,args.input_manifest_sha256,args.signal_date,
                                  args.input,args.input_sha256)
        payload=read_input(bundle.read(bundle.input_id,"RANK_INPUT") if bundle else
                           read_pinned(args.input,args.input_sha256))
        require("input_manifest_sha256" not in payload,
                "embedded manifest digest forbidden; standalone manifest binds payload from outside")
        script=bytes_sha(Path(__file__))
        contract_path=Path(__file__).with_name("hk_daily_topk_mvp_v1_contract.json")
        contract=bytes_sha(contract_path)
        contract_document=json.loads(contract_path.read_bytes())
        require(contract_document["r1_binding_script_sha256"]==bytes_sha(Path(binding.__file__)),
                "binding verifier differs from frozen contract")
        if args.mode==FORMAL:
            require(bundle is not None,"formal ranking requires a separately pinned standalone manifest")
            bind_formal_projection(bundle,payload,args.signal_date)
        t0=check_freeze(args,payload,script,contract,bundle)
        lookup_class=None if bundle is None else lambda date,row:bundle.asset_class(
            date,row,args.mode==FORMAL,eligible_time,cutoff)
        started=time.perf_counter()
        report=evaluate_rank(payload,args.signal_date,args.mode,lookup_class)
        ledger=topk_ledger(report)
        report.update({"script_sha256":script,"contract_sha256":contract,"input_sha256":args.input_sha256,
                       "input_manifest_sha256":bundle.sha256 if bundle else None,
                       "topk_ledger_parity":{"rank_top5":len(report["Top5"]),"report_TopK":report["coverage_funnel"]["N_TopK"],
                                             "formal_ledger_count":len(ledger) if args.mode==FORMAL else None},
                       "t0":t0,"pure_compute_seconds":time.perf_counter()-started,
                       "rss_bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss})
        write_results(dest,report)
    except (ValueError,KeyError,TypeError,AttributeError,IndexError,OSError,OverflowError) as exc:
        print(f"RANK_PIT_BLOCKED {exc}")
        return 3
    print(json.dumps({key:report[key] for key in ("mode","coverage_funnel","hard_reason_counts","score_reason_counts",
                                                 "t0","pure_compute_seconds","rss_bytes")},ensure_ascii=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
