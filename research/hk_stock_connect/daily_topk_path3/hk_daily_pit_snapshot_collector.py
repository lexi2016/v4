from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.client
import json
import math
import os
import re
import resource
import shutil
import socket
import ssl
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo


HK = ZoneInfo("Asia/Hong_Kong")
ACTIVE = Path("/Users/lexi/Desktop/学习/agents调试/_active_runs")
SCHEMA = "hk_daily_pit_manifest.v1"
EXTERNAL_LIMIT = 35_000_000
SHA = re.compile(r"^[0-9a-f]{64}$")
FIVE = re.compile(r"^[0-9]{5}$")
PARTITIONS = ("EOD_CLOSE","EOD_LATE","AFTER_EOD_LATE","UNVERIFIED_AVAILABILITY")
TOP10 = frozenset(("SSE_TOP10","SZSE_TOP10"))
SERVICES = frozenset((
    "HKEX_CLOSE_QUOTE","HKEX_SHORT_AM","HKEX_SHORT_FULL","SSE_BUYABLE","SZSE_BUYABLE",
    *TOP10,"HKEXNEWS_SOUTHBOUND_HOLDINGS","SFC_SHORT_POSITIONS",
))
GUARDS = {
    "STRICT_PIT":True,"RESEARCH_ONLY":True,"FIT":0,"P5.15":"0/0/0/0","V2.1":0,
    "SEALED_OOT_V2_TOUCH":0,"NO_GO":True,"orders":0,"production_allowed":False,
    "buy_gate_updated":False,"orders_sent":False,
}


def require(ok,message):
    if not ok:
        raise ValueError(message)


def sha_valid(value):
    return isinstance(value,str) and SHA.fullmatch(value) is not None


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def date(value):
    d=dt.date.fromisoformat(value)
    require(d.isoformat()==value,"collection date must be ISO YYYY-MM-DD")
    return d


def parse_time(value):
    parsed=dt.datetime.fromisoformat(value)
    require(parsed.utcoffset() is not None,"PIT time must be timezone-aware")
    return parsed.astimezone(HK)


def cutoff(day,minute):
    return dt.datetime.combine(day,minute,HK)


def canonical(data):
    return json.dumps(data,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()


def safe_path(path):
    require("2024_plus" not in path.absolute().parts,"sealed path forbidden")
    loc=path.resolve()
    require("2024_plus" not in loc.parts,"sealed resolved path forbidden")
    return loc


def read_bounded(path,cap):
    loc=safe_path(path)
    require(loc.is_file() and loc.stat().st_size<=cap,"local raw asset missing or too large")
    blob=loc.read_bytes()
    require(len(blob)<=cap,"local asset grew over limit")
    return blob


def check_url(service,value,asof):
    require(service in SERVICES,"collection service is not allowlisted")
    url=urllib.parse.urlsplit(value)
    host,path=url.hostname,url.path.lower()
    require(url.scheme=="https" and url.username is None and url.password is None and
            (url.port is None or url.port==443) and not url.fragment and "%" not in url.path
            and all(x not in (".","..") for x in url.path.split("/")),"official HTTPS endpoint invalid")
    q=urllib.parse.parse_qs(url.query)
    date_tokens=(asof.isoformat(),asof.strftime("%Y%m%d"),asof.strftime("%y%m%d"),asof.strftime("%d/%m/%Y"))
    for key,values in q.items():
        if key.lower() in ("date","asof","day","trade_date","tradedate","seldate","shareholdingdate"):
            require(values and all(x in date_tokens for x in values),"URL date escapes single authorized date")
    date_quote=f'/eng/stat/smstat/dayquot/d{asof.strftime("%y%m%d")}e.htm'
    active=f'/eng/csm/dailystat/data_tab_daily_{asof:%Y%m%d}e.js'
    if service=="HKEX_CLOSE_QUOTE":
        route=path in (date_quote,date_quote[:-5]+"c.htm","/eng/stat/smstat/dayquot/qtn.asp")
        require(host=="www.hkex.com.hk" and route,"unapproved HKEX date-bound quote URL")
    elif service in ("HKEX_SHORT_AM","HKEX_SHORT_FULL"):
        suffix="mshtmain.htm" if service=="HKEX_SHORT_AM" else "ashtmain.htm"
        short_url=path=="/eng/stat/smstat/ssturnover/ncms/"+suffix
        fallback=service=="HKEX_SHORT_FULL" and path==date_quote
        require(host=="www.hkex.com.hk" and (short_url or fallback),"unapproved HKEX short-turnover URL")
    elif service in TOP10 and host=="www.hkex.com.hk":
        require(path==active,"unapproved or wrong date HKEX historical top-ten route")
    elif service.startswith("SSE_"):
        page="/services/hkexsc/disclo/"
        web_route=host=="www.sse.com.cn" and (
            path in (page+"eligible/",page+"eligible/index.shtml") if service=="SSE_BUYABLE"
            else path in (page+"active/",page+"active/index.shtml",page+"top10/"))
        ids=q.get("sqlId",[])
        api_route=host=="query.sse.com.cn" and path=="/commonquery.do" and len(ids)==1 and (
            ids[0]=="COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L" if service=="SSE_BUYABLE"
            else ids[0] in ("COMMON_SSE_JYFW_HGT_XXPL_SDHY_L","COMMON_SSE_JYFW_HGT_XXPL_SDHYCJ_L"))
        require(web_route or api_route,"unapproved SSE service route")
    elif service.startswith("SZSE_"):
        web_routes=("/szhk/hkbussiness/underlylist/index.html",) if service=="SZSE_BUYABLE" else (
            "/szhk/hkbussiness/active/index.html","/szhk/hkbussiness/top10/index.html",
        )
        ids=q.get("CATALOGID",[])
        allowed=("SGT_GGTBDQD",) if service=="SZSE_BUYABLE" else ("SGT_GGTSDHY","SGT_GGTSDHYCJ")
        api_route=path=="/api/report/showreport/data" and len(ids)==1 and ids[0] in allowed
        require(host=="www.szse.cn" and (path in web_routes or api_route),"unapproved SZSE service route")
    elif service=="HKEXNEWS_SOUTHBOUND_HOLDINGS":
        require(host in ("www.hkexnews.hk","www3.hkexnews.hk") and path in (
            "/sdw/search/mutualmarket.aspx","/sdw/search/mutualmarketsh.aspx","/sdw/search/mutualmarketsz.aspx",
        ),"unapproved HKEXnews holdings URL")
    else:
        base="/en/regulatory-functions/market/short-position-reporting/"
        indexed=re.fullmatch(r"/-/media/en/pdf/spr/(\d{4})/(\d{2})/(\d{2})/short_position_reporting_aggregated_data_(\d{8})\.csv",path)
        csv_ok=False
        if indexed is not None:
            y,m,d,compact=indexed.groups()
            period=date(f"{y}-{m}-{d}")
            csv_ok=period.strftime("%Y%m%d")==compact and period<=asof
        require(host=="www.sfc.hk" and (
            path==base+"aggregated-reportable-short-positions-of-specified-shares" or csv_ok
        ),"unapproved SFC positions URL")
    return url


def verified_date_from_body(service,url,blob,asof):
    if service in ("HKEX_CLOSE_QUOTE","HKEX_SHORT_FULL") and "/dayquot/" in url.path.lower():
        # Require the quoted trading date in the official quote header, not a
        # calendar or retrieval timestamp. Non-quote/latest indexes stay raw-only.
        head=blob[:131072].lower()
        stamp=(asof.strftime("%d/%m/%Y").encode(),f"{asof.day}/{asof.month:02d}/{asof.year}".encode())
        marker=b'name = "quotations"' in head or b'name="quotations"' in head
        section=(service=="HKEX_CLOSE_QUOTE" or b"SHORT SELLING TURNOVER - DAILY REPORT" in blob)
        return marker and section and any(item in head for item in stamp)
    return False


class Budget:
    def __init__(self,limit=EXTERNAL_LIMIT):
        self.limit=limit
        self.used=0

    def read(self,response,individual_limit):
        remaining=min(self.limit-self.used,individual_limit)
        require(remaining>0,"daily body-byte budget exhausted")
        raw=response.headers.get("Content-Length")
        declared=int(raw) if raw is not None else None
        require(declared is None or 0<=declared<=remaining,"response body exceeds remaining budget")
        joined=[]
        spent=0
        while spent<remaining:
            try:
                chunk=response.read(min(65536,remaining-spent))
            except http.client.IncompleteRead as exc:
                self.used+=len(exc.partial)
                raise
            if not chunk:
                break
            spent+=len(chunk)
            self.used+=len(chunk)
            joined.append(chunk)
        require(self.used<=self.limit,"daily external exact body cap exceeded")
        complete=spent==declared if declared is not None else spent<remaining
        require(complete,"response body EOF or length could not be verified within budget")
        return b"".join(joined)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None


OPENER=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())


def official_get(item,url,budget):
    requested=item["source_url"]
    cap=item.get("max_body_bytes",EXTERNAL_LIMIT)
    require(type(cap) is int and 0<cap<=EXTERNAL_LIMIT,"invalid per-response byte cap")
    request=urllib.request.Request(requested,headers={"User-Agent":"Mozilla/5.0","Accept-Encoding":"identity"})
    attempts=[]
    retryable={408,429,500,502,503,504}
    for attempt in range(4):
        start=budget.used
        stamp=dt.datetime.now(HK).isoformat()
        try:
            with OPENER.open(request,timeout=12) as response:
                require(response.geturl()==requested and response.status==200,"unexpected official URL or HTTP status")
                blob=budget.read(response,cap)
                attempt_row={"attempt":attempt+1,"started_at":stamp,"status":response.status,
                             "body_bytes_read":budget.used-start,
                             "http_date_unverified":response.headers.get("Date"),
                             "last_modified_unverified":response.headers.get("Last-Modified")}
                attempts.append(attempt_row)
            return blob,dt.datetime.now(HK),attempts
        except urllib.error.HTTPError as exc:
            try:
                if exc.code not in (301,302,303,307,308):
                    budget.read(exc,cap)
            except (ValueError,OSError,http.client.HTTPException):
                pass
            finally:
                exc.close()
            attempts.append({"attempt":attempt+1,"started_at":stamp,"status":exc.code,
                             "body_bytes_read":budget.used-start,"error":f"HTTP {exc.code}"})
            if exc.code not in retryable:
                break
        except (TimeoutError,ssl.SSLError,urllib.error.URLError,socket.timeout,OSError,http.client.HTTPException) as exc:
            attempts.append({"attempt":attempt+1,"started_at":stamp,"status":"UNAVAILABLE",
                             "body_bytes_read":budget.used-start,"error":type(exc).__name__})
        except ValueError as exc:
            attempts.append({"attempt":attempt+1,"started_at":stamp,"status":"UNAVAILABLE",
                             "body_bytes_read":budget.used-start,"error":str(exc)})
            break
        if attempt<3 and budget.used<budget.limit:
            time.sleep(.25*2**attempt)
        elif budget.used>=budget.limit:
            break
    return None,None,attempts


def availability(publish,seen,validated,asof):
    strings=(publish,seen,validated)
    parsed=[parse_time(x) if x is not None else None for x in strings]
    if parsed[1] is not None and parsed[2] is not None:
        require(parsed[1]<=parsed[2],"first seen is later than validated")
    known=[x for x in parsed if x is not None]
    minimum=max(known) if known else None
    newest=minimum if len(known)==3 else None
    if newest is None:
        partition=("AFTER_EOD_LATE" if minimum is not None and minimum>cutoff(asof,dt.time(23,59))
                   else "UNVERIFIED_AVAILABILITY")
    elif newest<=cutoff(asof,dt.time(16,30)):
        partition="EOD_CLOSE"
    elif newest<=cutoff(asof,dt.time(23,59)):
        partition="EOD_LATE"
    else:
        partition="AFTER_EOD_LATE"
    clocks=dict(zip(("source_publish_time","first_seen_time","validation_completed_time"),strings,strict=True))
    return clocks|{"available_at":newest.isoformat() if newest else None},partition


def checked_records(item,service,has_source,date_confirmed):
    rows=item.get("records",[])
    require(isinstance(rows,list),"normalized records must be an array")
    if not rows or not has_source or not date_confirmed:
        return [{"ticker":None,"presence":"UNAVAILABLE","value":None}]
    seen=set()
    output=[]
    for row in rows:
        code,state,value=row.get("ticker"),row["presence"],row.get("value")
        require(code is None or isinstance(code,str) and FIVE.fullmatch(code),"non-HK ticker in normalized source record")
        require(code not in seen,"duplicated ticker status in source")
        seen.add(code)
        if state=="NOT_DISCLOSED":
            disclosed=item.get("disclosed_tickers")
            require(service in TOP10 and isinstance(disclosed,list) and len(disclosed)==len(set(disclosed))==10
                    and all(isinstance(x,str) and FIVE.fullmatch(x) for x in disclosed)
                    and item.get("complete_ranking") is True and code is not None and code not in disclosed and value is None,
                    "NOT_DISCLOSED requires complete official top-ten appearance proof and an outside ticker")
        elif state=="UNAVAILABLE":
            require(value is None,"UNAVAILABLE cannot contain a filled value")
        elif state=="VERIFIED_ZERO":
            require(type(value) in (float,int) and value==0 and row.get("zero_verified") is True,
                    "zero requires explicit verified origin")
        else:
            require(state=="DISCLOSED" and value is not None and not (type(value) in (float,int) and value==0),
                    "zero is not allowed to masquerade as a generic disclosed value")
        output.append({"ticker":code,"presence":state,"value":value,
                       **({"zero_verified":True} if state=="VERIFIED_ZERO" else {})})
    return output


def prepare_item(item,asof):
    service,mode=item["service"],item["mode"]
    url=check_url(service,item["source_url"],asof)
    require(mode in ("LOCAL","HTTPS"),"unrecognized collector input mode")
    require(isinstance(item.get("parser_version"),str) and item["parser_version"],"parser version required")
    if mode=="LOCAL":
        require(sha_valid(item.get("sha256")) and sha_valid(item.get("timing_receipt_sha256")) and item.get("path"),
                "local archive requires raw and independent timing receipt SHA")
    else:
        require(not item.get("records"),"first-contact HTTPS capture cannot certify caller's normalized records")
        if item.get("sha256") is not None:
            require(sha_valid(item["sha256"]),"invalid optional official raw byte pin")
    return url


def archive_one(item,url,asof,budget):
    service,mode=item["service"],item["mode"]
    now=dt.datetime.now(HK)
    publish=item.get("source_publish_time")
    if publish is not None:
        require(parse_time(publish)<=now,"future source publication metadata")
    if mode=="LOCAL":
        blob=read_bounded(Path(item["path"]),EXTERNAL_LIMIT)
        sha=digest(blob)
        require(sha==item["sha256"],"local raw byte SHA mismatch")
        seen=item.get("first_seen_time")
        validation=item.get("validation_completed_time")
        require(all(x is None or parse_time(x)<=now for x in (seen,validation)),"future observed timing evidence")
        declared_day=item.get("source_asof_date")
        require(declared_day is None or date(declared_day)==asof,"local record date escapes authorized day")
        date_confirmed=(verified_date_from_body(service,url,blob,asof) if service=="HKEX_CLOSE_QUOTE" or
                        service=="HKEX_SHORT_FULL" and "/dayquot/" in url.path.lower()
                        else declared_day is not None and item.get("source_asof_verified") is True)
        receipts=[]
    else:
        blob,observed,receipts=official_get(item,url,budget)
        sha=digest(blob) if blob is not None else None
        if item.get("sha256") is not None and blob is not None:
            require(sha==item["sha256"],"fresh official bytes differ from optional source pin")
        seen=observed.isoformat() if observed else None
        date_confirmed=blob is not None and verified_date_from_body(service,url,blob,asof)
        validation=dt.datetime.now(HK).isoformat() if blob is not None else None
        if publish is not None and not sha_valid(item.get("publish_evidence_sha256")):
            publish=None
    timestamps,partition=availability(publish,seen,validation,asof)
    rows=checked_records(item,service,blob is not None,date_confirmed)
    if not date_confirmed and partition!="AFTER_EOD_LATE":
        partition="UNVERIFIED_AVAILABILITY"
    common={
        "requested_date":asof.isoformat(),"service":service,"raw_source_url":item["source_url"],"mode":mode,
        "raw_sha256":sha,"raw_bytes":len(blob) if blob is not None else None,
        "parser_version":item["parser_version"],"source_date_verified":date_confirmed,
        "timing_receipt_sha256":item.get("timing_receipt_sha256"),"partition":partition,
        "exact_availability_verified":timestamps["available_at"] is not None,**timestamps,
    }
    if service=="HKEXNEWS_SOUTHBOUND_HOLDINGS":
        common["holdings_semantics"]="T_PLUS_2_INVENTORY_NOT_FLOW"
    if service=="SFC_SHORT_POSITIONS":
        publication_date=item.get("published_date")
        require(publication_date is None or (publish and date(publication_date)==parse_time(publish).date()),
                "SFC publish_date must be the evidenced actual publication day")
        common["published_date"]=publication_date
    records=[common|row|{"eligible_at_eod_close":partition=="EOD_CLOSE" and row["presence"] in (
        "DISCLOSED","VERIFIED_ZERO","NOT_DISCLOSED",
    )} for row in rows]
    return records,blob,sha,{"service":service,"url":item["source_url"],"attempts":receipts,
                              "status":"ARCHIVED_RAW" if blob is not None else "UNAVAILABLE",
                              "source_date_verified":date_confirmed,"partition":partition,"raw_sha256":sha}


def output_root(p):
    dest=safe_path(p)
    active=ACTIVE.resolve()
    require(dest.is_relative_to(active) and len(dest.relative_to(active).parts)>=2,"collector needs an HK active-run child")
    return dest


def write_json(path,data):
    with path.open("xb") as f:
        f.write(canonical(data))


def collect(dest,manifest,manifest_sha,asof,allow_https):
    started=time.perf_counter()
    require(manifest["schema"]==SCHEMA and date(manifest["asof"])==asof,"collector manifest date or schema mismatch")
    require(asof<=dt.datetime.now(HK).date(),"cannot collect a future date")
    items=manifest["items"]
    require(isinstance(items,list) and items and len(items)<=40,"daily source request count outside bound")
    urls=[prepare_item(item,asof) for item in items]
    remote=any(item["mode"]=="HTTPS" for item in items)
    require(not remote or allow_https,"official HTTPS needs explicit --allow-official-fetch")
    date_root=dest/asof.isoformat()
    sources=date_root/"generations"
    target=sources/manifest_sha
    require(not target.exists(),"immutable PIT snapshot generation already exists")
    sources.mkdir(parents=True,exist_ok=True)
    if remote:
        # Exclusive persistent daily claim forbids a second fresh sweep even
        # after a partial failure, keeping the per-date limit across invocations.
        write_json(date_root/"NETWORK_ATTEMPT_CLAIM.json",{"manifest_sha256":manifest_sha,
                    "daily_limit_body_bytes":EXTERNAL_LIMIT,"first_claim_at":dt.datetime.now(HK).isoformat()})
    stage=Path(tempfile.mkdtemp(prefix=".pit-stage-",dir=sources))
    budget=Budget()
    partitions={label:[] for label in PARTITIONS}
    fetches=[]
    try:
        raw=stage/"raw"
        raw.mkdir()
        for item,url in zip(items,urls,strict=True):
            records,blob,sha,receipt=archive_one(item,url,asof,budget)
            fetches.append(receipt)
            for row in records:
                partitions[row["partition"]].append(row)
            if blob is not None:
                filename=raw/f"{sha}.bin"
                if not filename.exists():
                    with filename.open("xb") as f:
                        f.write(blob)
        for label,rows in partitions.items():
            branch=stage/label
            branch.mkdir()
            write_json(branch/"records.json",rows)
        receipt={"schema":"hk_daily_pit_capture_receipt.v1","date":asof.isoformat(),"manifest_sha256":manifest_sha,
                 "collector_script_sha256":digest(Path(__file__).read_bytes()),"guards":GUARDS,
                 "partition_counts":{k:len(v) for k,v in partitions.items()},
                 "external_body_bytes":budget.used,"external_body_daily_cap_bytes":budget.limit,
                 "bytes_by_request":fetches,"mandatory_sources_not_requested":sorted(SERVICES-{x["service"] for x in items}),
                 "timing_rule":"available_at=max(source_publish_time,first_seen_time,validation_completed_time); unknown never qualifies for close; a known timestamp after EOD_LATE proves only its late lower bound",
                 "pure_compute_seconds":time.perf_counter()-started,
                 "rss_bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
        write_json(stage/"receipt.json",receipt)
        require(not target.exists(),"immutable generation was already committed")
        os.rename(stage,target)
    except (ValueError,KeyError,TypeError,AttributeError,IndexError,OSError,OverflowError) as exc:
        if remote:
            failure={"date":asof.isoformat(),"manifest_sha256":manifest_sha,"external_body_bytes":budget.used,
                     "external_body_daily_cap_bytes":budget.limit,"already_completed_fetches":fetches,
                     "failure":f"{type(exc).__name__}: {exc}","same_date_fresh_retry_allowed":False}
            write_json(date_root/f"NETWORK_FAILURE_{manifest_sha}.json",failure)
        raise
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return target,receipt


def main(argv=None):
    parser=argparse.ArgumentParser(description="Single HK date official PIT snapshot collector")
    parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--manifest-sha256",required=True)
    parser.add_argument("--asof",type=date,required=True)
    parser.add_argument("--output-dir",type=Path,required=True)
    parser.add_argument("--allow-official-fetch",action="store_true")
    args=parser.parse_args(argv)
    try:
        path=output_root(args.output_dir)
        manifest=read_bounded(args.manifest,2_000_000)
        require(sha_valid(args.manifest_sha256) and digest(manifest)==args.manifest_sha256,"trusted manifest SHA mismatch")
        target,receipt=collect(path,json.loads(manifest),args.manifest_sha256,args.asof,args.allow_official_fetch)
    except (ValueError,KeyError,TypeError,AttributeError,IndexError,OSError,OverflowError) as exc:
        print(f"PIT_COLLECTOR_BLOCKED {exc}")
        return 3
    print(json.dumps({"path":str(target),**{k:receipt[k] for k in (
        "partition_counts","external_body_bytes","mandatory_sources_not_requested","pure_compute_seconds","rss_bytes")}},
        ensure_ascii=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
