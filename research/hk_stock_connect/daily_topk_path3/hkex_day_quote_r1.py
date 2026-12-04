from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import html
import json
import re
import resource
import time
from pathlib import Path


AUTH_LIMIT=35_000_000
SHA=re.compile(r"^[0-9a-f]{64}$")
CODE=re.compile(r"^[0-9]{5}$")
TAG=re.compile(rb"<[^>\r\n]*>")
CURRENCY=rb"(HKD|CNY|RMB|USD|EUR)"
PRICE=rb"([\d.,-]+)"
COUNT=rb"([\d,-]+)"
HEADER=re.compile(rb"^\s*(\*)?\s*(\d{1,5})\s+(.+?)\s+"+CURRENCY+rb"\s+"+PRICE+rb"\s+"+PRICE+
                  rb"\s+"+PRICE+rb"\s+"+COUNT+rb"\s*$")
DETAIL=re.compile(rb"^\s*"+PRICE+rb"\s+"+PRICE+rb"\s+"+PRICE+rb"\s+"+COUNT+rb"\s*$")
SUSPENDED=re.compile(rb"^\s*(\*)?\s*(\d{1,5})\s+(.+?)\s+"+CURRENCY+rb"\s+TRADING SUSPENDED\s*$")
SHORT=re.compile(rb"^\s*(\d{1,5})\s+(.+?)\s+(\d[\d,]*)\s+(\d[\d,]*)\s+(\d[\d,]*)\s+(\d[\d,]*)\s*$")
ANCHORS=re.compile(rb"""<a\s+name\s*=\s*["']([a-zA-Z_]+)["']\s*>""",re.I)
DATE=re.compile(rb"\bDATE:\s*(\d{1,2})\s+([A-Z]{3})\s+(\d{4})\b")
MONTHS={b"JAN":1,b"FEB":2,b"MAR":3,b"APR":4,b"MAY":5,b"JUN":6,b"JUL":7,b"AUG":8,b"SEP":9,b"OCT":10,b"NOV":11,b"DEC":12}


def require(ok,message):
    if not ok:
        raise ValueError(message)


def normalize(line):
    # Keep rendered whitespace while removing page-boundary tags; the HTML
    # wrappers can precede either line of an official two-line quote.
    line=TAG.sub(b"",line)
    line=html.unescape(line.decode("latin1")).replace("\xa0"," ")
    return line.encode("latin1",errors="replace")


def stock_name(s):
    return s.decode("latin1").strip()


def ticker(s):
    return s.decode("ascii").zfill(5)


def numeric(s,integer=False):
    if s in (b"-",b"--"):
        return None
    clean=s.replace(b",",b"")
    value=int(clean) if integer else float(clean)
    require(value>=0,"negative HKEX numeric field")
    return value


def locate(raw,anchor):
    markers=list(ANCHORS.finditer(raw))
    positions=[i for i,m in enumerate(markers) if m.group(1).lower()==anchor]
    require(len(positions)==1,f"ambiguous or missing official section {anchor.decode()}")
    i=positions[0]
    start=markers[i].start()
    end=markers[i+1].start() if i+1<len(markers) else len(raw)
    return raw[start:end],raw.count(b"\n",0,start)+1


def parse_quotes(section,first_line,wanted):
    quotes={}
    unresolved=[]
    header=None
    for index,source in enumerate(section.splitlines(),first_line):
        plain=normalize(source)
        if not plain.strip():
            continue
        match=DETAIL.fullmatch(plain)
        if header is not None and match:
            code,data=header
            require(code not in quotes,"duplicated HKEX quote code "+code)
            close,bid,low,turn=(
                numeric(match[1]),numeric(match[2]),numeric(match[3]),numeric(match[4],True)
            )
            data.update(closing=close,bid=bid,low=low,turnover_reported=turn,
                        turnover_HKD=turn if data["currency"]=="HKD" else None,
                        quote_status="TRADED" if data["volume"] and close else "NO_TRADE_OR_INCOMPLETE",
                        source_lines=[data["source_lines"][0],index])
            quotes[code]=data
            header=None
            continue
        if header is not None:
            unresolved.append({"ticker":header[0],"line":header[1]["source_lines"][0],"reason":"UNPAIRED_FIRST_LINE"})
            header=None
        halted=SUSPENDED.fullmatch(plain)
        if halted:
            star,code,name,ccy=halted.groups()
            code=ticker(code)
            if code in wanted:
                require(code not in quotes,"duplicated suspended quote code "+code)
                quotes[code]={"ticker":code,"name":stock_name(name),"currency":ccy.decode(),"open":None,
                              "previous_close":None,"closing":None,"ask":None,"bid":None,"high":None,"low":None,
                              "volume":None,"turnover_reported":None,"turnover_HKD":None,
                              "source_lines":[index],"most_active":star is not None,"quote_status":"SUSPENDED"}
            continue
        m=HEADER.fullmatch(plain)
        if m:
            star,code,name,ccy,previous,ask,high,volume=m.groups()
            code=ticker(code)
            if code in wanted:
                header=code,{"ticker":code,"name":stock_name(name),"currency":ccy.decode(),
                             "open":None,"previous_close":numeric(previous),"ask":numeric(ask),"high":numeric(high),
                             "volume":numeric(volume,True),"source_lines":[index],"most_active":star is not None}
    if header is not None:
        unresolved.append({"ticker":header[0],"line":header[1]["source_lines"][0],"reason":"UNPAIRED_FIRST_LINE"})
    return quotes,unresolved


def parse_shorts(section,first_line,wanted):
    found={}
    for index,source in enumerate(section.splitlines(),first_line):
        m=SHORT.fullmatch(normalize(source))
        if not m:
            continue
        code=ticker(m[1])
        if code not in wanted:
            continue
        require(code not in found,"duplicated HKEX daily short code "+code)
        short_volume,short_turnover,volume,turnover=[numeric(x,True) for x in m.groups()[2:]]
        require(short_volume<=volume and short_turnover<=turnover,"short exceeds venue stated same-day total")
        found[code]={"ticker":code,"name":stock_name(m[2]),"currency":"HKD","volume":short_volume,
                     "turnover_HKD":short_turnover,"total_volume":volume,"total_turnover_HKD":turnover,
                     "source_line":index}
    return found


def parse(raw,asof,universe):
    require(len(raw)<=AUTH_LIMIT,"raw quote exceeds single authorized file bound")
    found=DATE.search(raw[:4096].upper())
    require(found is not None and dt.date(int(found[3]),MONTHS[found[2]],int(found[1]))==asof,
            "HKEX quote archive does not establish exact requested date")
    require(isinstance(universe,list) and len(universe)==len(set(universe)) and universe
            and all(isinstance(x,str) and CODE.fullmatch(x) for x in universe),"invalid or duplicated scoped ticker universe")
    owned=set(universe)
    section,line=locate(raw,b"quotations")
    require(b"PRV.CLO." in section[:8192] and b"CLOSING" in section[:8192] and b"SHARES TRADED" in section[:8192],
            "official quote field positions cannot be established")
    quotes,unpaired=parse_quotes(section,line,owned)
    section,line=locate(raw,b"short_selling")
    require(b"SHORT SELLING TURNOVER - DAILY REPORT" in section[:8192] and b"Total Turnover" in section[:8192],
            "daily short turnover table header not verified")
    shorts=parse_shorts(section,line,owned)
    missing=sorted(owned-quotes.keys())
    return {
        "schema":"hkex_dated_day_quote_r1.v1","asof":asof.isoformat(),
        "raw_sha256":hashlib.sha256(raw).hexdigest(),"raw_bytes":len(raw),
        "parser_version":"hkex-dated-quote-hlc-no-open.r1","eligibility":"RAW_PARSED_DIAGNOSTIC_ONLY",
        "quotes":[quotes[c] for c in sorted(quotes)],"shorts":[shorts[c] for c in sorted(shorts)],
        "audit":{
            "universe_N":len(owned),"quote_rows":len(quotes),"short_rows":len(shorts),
            "quote_codes":sorted(quotes),"short_codes":sorted(shorts),"missing_quote_codes":missing,
            "quote_unpaired_recognized_first_lines":unpaired,
            "quote_missing_classification":"POST_PARSE_NOT_ESTABLISHED_NOT_OFFICIAL_MISSING" if missing else "NONE",
            "no_reported_short_row_count":len(owned)-len(shorts),
            "short_absence_is_not_zero":True,"open_source":"NOT_A_FIELD_IN_DAILY_QUOTE",
            "previous_close_semantics":"DISPLAYED_PRV_CLO_MAY_ALREADY_REFLECT_ACTION",
        },
    }


def bounded(path,limit):
    require("2024_plus" not in path.absolute().parts,"sealed input forbidden")
    p=path.resolve(strict=True)
    require("2024_plus" not in p.parts and p.stat().st_size<=limit,"invalid or over-budget input")
    raw=p.read_bytes()
    require(len(raw)<=limit,"input grew above budget")
    return raw


def main(argv=None):
    ap=argparse.ArgumentParser(description="HKEX same-day official quotation and shortlist HTML boundary repair")
    ap.add_argument("--raw",type=Path,required=True)
    ap.add_argument("--raw-sha256",required=True)
    ap.add_argument("--asof",type=dt.date.fromisoformat,required=True)
    ap.add_argument("--universe",type=Path,required=True)
    ap.add_argument("--universe-sha256")
    ap.add_argument("--output",type=Path,required=True)
    args=ap.parse_args(argv)
    try:
        raw=bounded(args.raw,AUTH_LIMIT)
        require(SHA.fullmatch(args.raw_sha256) and hashlib.sha256(raw).hexdigest()==args.raw_sha256,"official raw bytes do not match established SHA")
        ids=bounded(args.universe,500_000)
        ids_sha=hashlib.sha256(ids).hexdigest()
        require(args.universe_sha256 is None or ids_sha==args.universe_sha256,"scoped universe SHA mismatch")
        start=time.perf_counter()
        result=parse(raw,args.asof,json.loads(ids))
        result.update(universe_sha256=ids_sha,pure_compute_seconds=time.perf_counter()-start,
                      rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        require("2024_plus" not in args.output.absolute().parts and
                "2024_plus" not in args.output.resolve().parts,"sealed output forbidden")
        payload=json.dumps(result,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
        with args.output.open("xb") as f:
            f.write(gzip.compress(payload,mtime=0) if args.output.suffix==".gz" else payload)
    except (ValueError,TypeError,KeyError,OSError,OverflowError) as exc:
        print(f"QUOTE_R1_BLOCKED {exc}")
        return 3
    print(json.dumps({k:result["audit"][k] for k in ("universe_N","quote_rows","short_rows","missing_quote_codes")}))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
