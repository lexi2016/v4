"""Official source bindings for DIAG Step 1. No source has generic date inference."""
from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass

from diag_hlc_c2c_v1 import AssetClass, HK, code, no_duplicate_json, parse_time, require

HKEX = "https://www.hkex.com.hk"
SSE = "https://query.sse.com.cn"
SZSE = "https://www.szse.cn"
NEWS = "https://www1.hkexnews.hk"
SSE_SQL = "COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L"
SZSE_CATALOG = "SGT_GGTBDQD"
NEWS_LIMIT = 2000
MAX_PAGES = 60
SESSION_DOWNLOAD_BUDGET = 45_000_000
SRC_LIMITS = {
    "hkex_quote": 35_000_000,
    "hkex_master": 3_000_000,
    "sse_buyable": 2_000_000,
    "szse_buyable": 300_000,
    "hkexnews_actions": 5_000_000,
}
ADJ_TITLE = re.compile(
    r"dividend|distribution|consolidation|subdivision|split|rights issue|open offer|bonus issue|"
    r"blue form|capital reorganisation|change in board lot|trading suspension|trading halt",
    re.I,
)


def authorities(day, szse_page=1):
    require(type(day) is dt.date and 1 <= szse_page <= MAX_PAGES, "invalid source date or SZSE page")
    d8 = day.strftime("%Y%m%d")
    short_day = day.strftime("%y%m%d")
    params_sse = (
        ("sqlId", SSE_SQL), ("isPagination", "true"), ("pageHelp.pageSize", 1500),
        ("pageHelp.pageNo", 1), ("pageHelp.beginPage", 1), ("pageHelp.cacheSize", 1), ("pageHelp.endPage", 1),
    )
    params_szse = (("SHOWTYPE","JSON"),("CATALOGID",SZSE_CATALOG),("TABKEY","tab1"),("PAGENO",szse_page))
    params_news = (
        ("sortDir",0),("sortByOptions","DateTime"),("category",0),("market","SEHK"),("stockId",-1),
        ("documentType",-1),("fromDate",d8),("toDate",d8),("title",""),("searchType",0),("rowRange",NEWS_LIMIT),
        ("lang","en"),
    )
    query = urllib.parse.urlencode
    return {
        "hkex_quote": f"{HKEX}/eng/stat/smstat/dayquot/d{short_day}e.htm",
        "hkex_master": f"{HKEX}/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx",
        "sse_buyable": f"{SSE}/commonQuery.do?{query(params_sse)}",
        "szse_buyable": f"{SZSE}/api/report/ShowReport/data?{query(params_szse)}",
        "hkexnews_actions": f"{NEWS}/search/titleSearchServlet.do?{query(params_news)}",
    }


def headers_for(kind):
    headers = {"User-Agent":"Mozilla/5.0 DIAG_HLC_C2C_V1", "Accept-Encoding":"identity",
               "Cache-Control":"no-cache"}
    if kind == "sse_buyable":
        headers["Referer"] = "https://www.sse.com.cn/services/hkexsc/disclo/eligible/"
        headers["Accept"] = "application/json, text/plain, */*"
    elif kind == "szse_buyable":
        headers["Referer"] = "https://www.szse.cn/szhk/hkbussiness/underlylist/index.html"
        headers["Accept"] = "application/json, text/plain, */*"
    elif kind == "hkexnews_actions":
        headers["Referer"] = "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=en"
        headers["Accept"] = "application/json, text/plain, */*"
    return headers


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, hdrs, newurl):
        return None


@dataclass(frozen=True)
class Acquired:
    body: bytes
    receipt: dict


def request_source(kind, day, page, clock, guard, budget_remaining, deadline, opener_factory=None):
    """One wire request; guarded TLS, exact official route, completed-version receipt."""
    url = authorities(day, page)[kind]
    limit = min(SRC_LIMITS[kind], budget_remaining)
    require(limit > 0, "source request budget exhausted")
    make_opener = opener_factory or (lambda: urllib.request.build_opener(NoRedirect()))
    request = urllib.request.Request(url, headers=headers_for(kind), method="GET")
    pre_guard = guard()
    requested = clock()
    remaining_time = (deadline-requested).total_seconds()
    require(requested.date() == day and remaining_time > .05, "request would start outside deadline")
    chunks = []
    response_headers = {}
    status = None
    error = None
    try:
        try:
            response = make_opener().open(request, timeout=min(18,remaining_time))
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            status = response.getcode()
            response_headers = {key.lower():value for key,value in response.headers.items()}
            if response.geturl() != url:
                error = "UNAUTHORIZED_RESPONSE_URL"
            elif response_headers.get("content-encoding","identity").lower() != "identity":
                error = "UNSUPPORTED_CONTENT_ENCODING"
            else:
                remaining = limit
                read = getattr(response,"read1",response.read)
                while remaining:
                    if clock() >= deadline:
                        error = "RESPONSE_DEADLINE_REACHED"
                        break
                    try:
                        chunk = read(min(65_536,remaining))
                    except http.client.IncompleteRead as exc:
                        chunk = exc.partial[:remaining]
                        chunks.append(chunk)
                        error = "TRUNCATED_HTTP_RESPONSE"
                        break
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    chunks.append(chunk)
                size = sum(map(len,chunks))
                length = response_headers.get("content-length")
                if error is None and length is not None and (not length.isdecimal() or int(length) != size):
                    error = "TRUNCATED_OR_SIZE_LIMIT"
                elif error is None and size == limit and length is None:
                    error = "RESPONSE_SIZE_LIMIT"
                if status != 200 and error is None:
                    error = f"HTTP_{status}"
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        error = type(exc).__name__
    finally:
        seen = clock()
        post_guard = guard()
    body = b"".join(chunks)
    return Acquired(body,{
        "source_id":kind,"page":page,"url":url,"status":status,"headers":response_headers,
        "request_time":requested.isoformat(),"first_seen_time":seen.isoformat(),
        "elapsed_seconds":(seen-requested).total_seconds(),"response_bytes":len(body),
        "raw_sha256":hashlib.sha256(body).hexdigest(),"error":error,
        "source_publish_time":None,"header_timestamps_are_not_publication_proof":True,
        "path3_pre_contract_sha256":pre_guard,"path3_post_contract_sha256":post_guard,
    })


def sse_buyable(body, day):
    document = no_duplicate_json(body)
    page = document["pageHelp"]
    rows = document["result"]
    require(document["sqlId"] == SSE_SQL and not document["actionErrors"]
            and not document["fieldErrors"] and page["pageNo"] == page["pageCount"] == 1
            and type(page["total"]) is int and page["total"] == len(rows) > 0
            and page["data"] == rows, "SSE list incomplete or response identity mismatch")
    output = {}
    for row in rows:
        ticker = row["SECURITY_CODE"]
        require(code(ticker) and ticker not in output and row["UPDATE_DATE"] == day.isoformat()
                and row["TRADE_FLAG"] == "1", "SSE row not a unique same-day BUY_SELL")
        output[ticker] = row["SECURITY_TYPE"]
    return output


def szse_page(body, day, index):
    document = no_duplicate_json(body)
    require(isinstance(document,list) and len(document) == 1, "unexpected SZSE result envelope")
    response = document[0]
    meta = response["metadata"]
    rows = response["data"]
    require(response["error"] is None and meta["catalogid"] == SZSE_CATALOG and meta["tabkey"] == "tab1"
            and meta["subname"] == day.isoformat() and meta["pageno"] == index,
            "SZSE response is not the requested same-day BUY_SELL page")
    page_count,page_size,total = (meta[field] for field in ("pagecount","pagesize","recordcount"))
    require(all(type(x) is int for x in (page_count,page_size,total))
            and 1 <= index <= page_count <= MAX_PAGES and 1 <= page_size <= 100
            and (page_count-1)*page_size < total <= page_count*page_size,
            "SZSE pagination counts invalid")
    require(len(rows) == min(page_size,total-(index-1)*page_size), "SZSE page incomplete")
    codes = [row["zqdm"] for row in rows]
    require(all(code(value) for value in codes) and len(set(codes)) == len(codes), "SZSE invalid code or page duplicate")
    return (page_count,page_size,total),codes


def classify_master_row(category, subtype):
    if category == "Equity" and subtype in ("Ordinary Shares","Ordinary Shares (Main Board)","Ordinary Shares (GEM)"):
        return AssetClass.ORDINARY_EQUITY.value
    if category == "Exchange Traded Products" and subtype == "Exchange Traded Funds":
        return AssetClass.ETF.value
    if category in ("Real Estate Investment Trusts","Debt Securities","Derivative Warrants",
                    "Callable Bull/Bear Contracts","Exchange Traded Products",
                    "Equity Warrants (Main Board)","Equity Warrants (GEM)") or subtype in (
                    "Depositary Receipts","Preference Shares","Stapled Securities","Trading Only Securities",
                    "Investment Companies"):
        return "EXPLICIT_NONORDINARY_EXCLUDED"
    return AssetClass.UNVERIFIED.value


def master_rows(body, day):
    import openpyxl

    with zipfile.ZipFile(io.BytesIO(body)) as zipped:
        require(sum(entry.file_size for entry in zipped.infolist()) <= 70_000_000,
                "instrument master exceeds decompression bound")
    book = openpyxl.load_workbook(io.BytesIO(body),read_only=True,data_only=True)
    try:
        require(book.sheetnames == ["ListOfSecurities"], "unexpected instrument master worksheet")
        sheet = book["ListOfSecurities"]
        sheet.reset_dimensions()
        rows = iter(sheet.values)
        title,asof,headers = (next(rows) for _ in range(3))
        require(title[0] == "List of Securities" and asof[0] == "Updated as at "+day.strftime("%d/%m/%Y"),
                "instrument master not explicitly dated D")
        fields = ("Stock Code","Category","Sub-Category","ISIN","Trading Currency")
        require(all(headers.count(name) == 1 for name in fields), "instrument master fields unproven")
        cols = [headers.index(name) for name in fields]
        output = {}
        for row in rows:
            if not row or not row[0]:
                continue
            ticker,category,subtype,isin,currency = (row[index] if index<len(row) else None for index in cols)
            if not code(ticker):
                continue
            require(ticker not in output and isinstance(category,str), "instrument master duplicate or invalid classified row")
            output[ticker] = {"category":category,"subtype":subtype,"isin":isin,"currency":currency,
                              "class_status":classify_master_row(category,subtype)}
        require(output, "instrument master scope is empty")
        return output
    finally:
        book.close()


def count_value(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value,str) and value.isascii() and value.isdecimal():
        return int(value)
    return None


def news_titles(body, day, first_seen, receipt=None):
    """Parse dated headlines. Only a proven full exact query can prove a ticker's no-hit."""
    doc = no_duplicate_json(body)
    rows = doc["result"]
    if isinstance(rows,str):
        rows = no_duplicate_json(rows)
    require(isinstance(rows,list) and len(rows) < NEWS_LIMIT, "HKEXnews response empty-schema or potentially truncated")
    reported = doc.get("rowCount",doc.get("recordCount"))
    require(rows or reported is not None, "empty HKEXnews result has no completed count witness")
    if reported is not None:
        require(count_value(reported)==len(rows), "HKEXnews reported count does not match")
    events = []
    all_hits = set()
    complete_tickers = True
    for row in rows:
        date_time = row["DATE_TIME"]
        event = None
        for fmt in ("%d/%m/%Y %H:%M","%d/%m/%Y %H:%M:%S","%Y-%m-%d %H:%M:%S"):
            try:
                event = dt.datetime.strptime(date_time,fmt)
                break
            except (ValueError,TypeError):
                continue
        require(event is not None and event.date() == day and event.replace(tzinfo=HK) <= first_seen,
                "HKEXnews row date/time mismatch or release after first observation")
        title = row["TITLE"]
        link = row["FILE_LINK"]
        require(isinstance(title,str) and isinstance(link,str), "HKEXnews row fields invalid")
        code_field = row.get("STOCK_CODE")
        codes = re.split(r"[,;\s]+",code_field.strip()) if isinstance(code_field,str) else []
        if not codes or not all(code(ticker) and ticker!="00000" for ticker in codes):
            complete_tickers = False
        else:
            all_hits.update(codes)
        if ADJ_TITLE.search(title):
            events.append({"title":title,"release_hkt":event.isoformat(),"stock_codes":str(code_field),
                           "file_link":link})
    raw_sha = hashlib.sha256(body).hexdigest()
    received = receipt or {}
    exact_request = (
        received.get("status")==200 and received.get("error") is None and received.get("page")==1
        and received.get("source_id")=="hkexnews_actions"
        and received.get("url")==authorities(day)["hkexnews_actions"]
        and received.get("raw_sha256")==raw_sha and received.get("response_bytes")==len(body)
        and received.get("first_seen_time") is not None
        and parse_time(received["first_seen_time"])==first_seen and first_seen.date()==day
    )
    counts = [count_value(doc[key]) for key in ("recordCount","totalCount","total") if key in doc]
    total_verified = bool(counts) and all(value==len(rows) for value in counts)
    more,success = doc.get("hasMore"),doc.get("success")
    pages_verified = (count_value(doc.get("pageCount"))==1 and count_value(doc.get("pageNo"))==1
                      and (more is None or more is False)
                      and doc.get("error") in (None,"") and (success is None or success is True))
    return {"date":day.isoformat(),"headline_rows":len(rows),"explicit_count_echoed":reported is not None,
            "complete_exact_query_verified":bool(exact_request and total_verified and pages_verified and complete_tickers),
            "query_url":authorities(day)["hkexnews_actions"],"raw_sha256":raw_sha,
            "total_echo_verified":total_verified,"one_page_echo_verified":pages_verified,
            "all_ticker_codes_parsed":complete_tickers,"all_reported_tickers":sorted(all_hits),
            "possibly_relevant_same_day_headlines":events,"carry_in_coverage":"CANNOT_CONFIRM",
            "verified_no_action_tickers":[]}
