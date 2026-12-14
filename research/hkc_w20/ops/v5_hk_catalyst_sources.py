"""Authoritative Southbound roster and eligible HKEXnews inventory for V5-157."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import html
import json
import re
from zoneinfo import ZoneInfo

import requests

from v5_freeze_pack_uploader import FreezePackError as Fail, sha256_bytes

HKT = ZoneInfo("Asia/Hong_Kong")
HKEX = "https://www1.hkexnews.hk"
SEARCH = HKEX + "/search/titleSearchServlet.do"
SSE = "https://query.sse.com.cn/commonQuery.do"
SZSE = "https://www.szse.cn/api/report/ShowReport/data"
CALENDAR_REFS = {
    "HKEX": "https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2025/ce_SEHK_CT_075_2025.pdf",
    "HKEX_CONNECT": "https://www.hkex.com.hk/-/media/HKEX-Market/Mutual-Market/Stock-Connect/Reference-Materials/Trading-Hour%2C-Trading-and-Settlement-Calendar/2026-Calendar_pdf_e.pdf",
    "SSE": "https://www.sse.com.cn/services/hkexsc/disclo/announ/c/c_20251222_10802519.shtml",
    "SZSE": "https://www.szse.cn/disclosure/notice/t20251222_618088.html",
}
# CT/075/25 full HKSE closure days. The three official half-days remain sessions.
HK_CLOSED = frozenset("0101 0217 0218 0219 0403 0406 0407 0501 0525 0619 0701 1001 1019 1225".split())
CONNECT_CLOSED = HK_CLOSED | frozenset("0216 0220 0223 0504 0505 0925 1002 1005 1006 1007".split())
CODE = re.compile(r"[0-9]{5}")
DOCUMENT_PATH = re.compile(r"/listedco/listconews/sehk/[0-9]{4}/[0-9]{4}/[a-z0-9_\-]+\.pdf", re.I)
SEALED_START = date(2026, 11, 23)
SEALED_END = date(2026, 11, 27)
INDEX_LIMIT = 8_000_000
PDF_LIMIT = 8_000_000


def measured(raw):
    return {"bytes": len(raw), "sha256": sha256_bytes(raw)}


def open_day(day, *, connect):
    if day.year == 2027:
        from hk_sessions import sessions
        try:
            eligible = day in sessions()
        except (ValueError, OSError) as exc:
            raise Fail("HK_CALENDAR_UNVERIFIED", str(exc)) from exc
        if eligible and connect:
            raise Fail("HK_CONNECT_REQUIRES_DATED_PROOF", day.isoformat())
        return eligible
    if day.year != 2026:
        raise Fail("HK_CALENDAR_UNSUPPORTED", day.isoformat())
    return day.weekday() < 5 and day.strftime("%m%d") not in (CONNECT_CLOSED if connect else HK_CLOSED)


@dataclass(frozen=True)
class Window:
    target: date
    previous: date
    start: datetime
    cutoff: datetime
    deadline: datetime

    @property
    def stamp(self):
        return self.target.strftime("%Y%m%d")


def window_for(day):
    # 2027 is a provisional HK window. sources() requires event and two dated rosters.
    if not open_day(day, connect=day.year!=2027):
        return None
    prev = day - timedelta(days=1)
    while not open_day(prev, connect=False):
        prev -= timedelta(days=1)
    if prev <= SEALED_END and day >= SEALED_START:
        raise Fail("HK_WINDOW_INTERSECTS_PROTECTED_SAMPLE", day.isoformat())
    return Window(day, prev, datetime.combine(prev, datetime.min.time(), HKT).replace(hour=16),
                  datetime.combine(day, datetime.min.time(), HKT).replace(hour=8, minute=30),
                  datetime.combine(day, datetime.min.time(), HKT).replace(hour=8, minute=39))


def get_bytes(url, *, params=None, referer=None, limit=INDEX_LIMIT, deadline=None):
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    seconds = (deadline - datetime.now(HKT)).total_seconds() if deadline else 15
    if seconds <= 0:
        raise Fail("HK_SOURCE_DEADLINE", url)
    try:
        with requests.get(url, params=params, headers=headers, timeout=(min(4, seconds), min(12, seconds)),
                          allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise Fail("HK_OFFICIAL_SOURCE_HTTP_STATUS", f"{url} {response.status_code}")
            raw = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if deadline and datetime.now(HKT) >= deadline:
                    raise Fail("HK_SOURCE_DEADLINE", url)
                raw.extend(chunk)
                if len(raw) > limit:
                    raise Fail("HK_OFFICIAL_SOURCE_TOO_LARGE", url)
            if not raw:
                raise Fail("HK_OFFICIAL_SOURCE_EMPTY", url)
            return bytes(raw)
    except requests.RequestException as exc:
        raise Fail("HK_OFFICIAL_SOURCE_REQUEST", f"{url}: {type(exc).__name__}") from exc


def _count(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,7}", value):
        return int(value)
    raise Fail("HK_PROVIDER_COUNT_INVALID", str(value))


def _record(rows, code, value, source):
    if not isinstance(code, str) or not CODE.fullmatch(code) or code in rows:
        raise Fail("HK_SOURCE_CODE_DUPLICATE_OR_INVALID", source)
    rows[code] = value


def parse_sse(raw, day):
    text = raw.decode("utf-8").strip()
    if not text.startswith("v5(") or not text.rstrip(";").endswith(")"):
        raise Fail("HK_SSE_JSONP_INVALID", day.isoformat())
    doc = json.loads(text.rstrip(";")[3:-1])
    items = doc["result"]
    page = doc["pageHelp"]
    if (_count(page["total"]) != len(items) or _count(page["pageCount"]) != 1
            or _count(page["pageNo"]) != 1 or not items):
        raise Fail("HK_SSE_LIST_INCOMPLETE", day.isoformat())
    rows = {}
    for row in items:
        if (row["SECURITY_TYPE"] not in {"股票", "ETF"} or row["TRADE_FLAG"] not in {"0", "1"}
                or row["UPDATE_DATE"] != day.isoformat()):
            raise Fail("HK_SSE_ROSTER_SCOPE_UNVERIFIED", day.isoformat())
        _record(rows, row["SECURITY_CODE"], (row["ABBR_CN"].strip(), row["ABBR_EN"].strip(), row["SECURITY_TYPE"],
                                           row["TRADE_FLAG"] == "1"), "SSE")
    return rows


def _szse_page(doc, day, i):
    m = doc["metadata"]
    spec = (_count(m["pagecount"]), _count(m["recordcount"]), _count(m["pagesize"]))
    pages, total, capacity = spec
    if (m["catalogid"] != "SGT_GGTBDQD" or m["tabkey"] != "tab1" or m["subname"] != day.isoformat()
            or _count(m["pageno"]) != i or capacity < 1 or not 1 <= i <= pages <= 99
            or (total + capacity - 1) // capacity != pages
            or len(doc["data"]) != min(capacity, total - capacity * (i - 1))):
        raise Fail("HK_SZSE_PAGE_UNVERIFIED", f"{day} page={i}")
    return spec


def parse_szse(pages, day):
    if not isinstance(pages, list) or not pages:
        raise Fail("HK_SZSE_PAGE_UNVERIFIED", day.isoformat())
    spec = _szse_page(pages[0], day, 1)
    if len(pages) != spec[0]:
        raise Fail("HK_SZSE_LIST_INCOMPLETE", day.isoformat())
    rows = {}
    for i, doc in enumerate(pages, 1):
        if _szse_page(doc, day, i) != spec:
            raise Fail("HK_SZSE_LIST_INCOMPLETE", f"{day} page={i}")
        for row in doc["data"]:
            _record(rows, row["zqdm"], (row["zqjc"].strip(), row["zqywjc"].strip()), "SZSE")
    if len(rows) != spec[1]:
        raise Fail("HK_SZSE_LIST_INCOMPLETE", day.isoformat())
    return rows


def roster(sse_raw, szse_pages, day):
    sse, szse = parse_sse(sse_raw, day), parse_szse(szse_pages, day)
    unresolved = sorted(szse.keys() - sse.keys())
    if unresolved:
        raise Fail("HK_SECURITY_TYPE_NOT_CONFIRMED_FOR_SZSE_ONLY", ",".join(unresolved))
    stocks = {}
    for code, (zh, en, kind, se) in sse.items():
        if kind != "股票" or not (se or code in szse):
            continue
        sz_zh, sz_en = szse.get(code, ("", ""))
        candidates = (("SSE_CN", zh), ("SZSE_CN", sz_zh), ("SSE_EN", en), ("SZSE_EN", sz_en))
        source, name = next((item for item in candidates if item[1]), ("HKEX_INDEX_FALLBACK", ""))
        stocks[code] = {"name": name, "name_source": source, "lanes": sorted(["沪"] * se + ["深"] * (code in szse))}
    if not stocks:
        raise Fail("HK_STOCK_ROSTER_EMPTY", day.isoformat())
    return stocks, {"asof_date": day.isoformat(), "SSE": len(sse), "SZSE": len(szse), "eligible_stocks": len(stocks),
                    "ETF_excluded": sum(r[2] == "ETF" for r in sse.values()), "both_lanes": sum(len(r["lanes"]) == 2 for r in stocks.values()),
                    "blank_CN_name_stocks": sorted(code for code in stocks if not sse[code][0] and not szse.get(code, ("", ""))[0]),
                    "SSE_endpoint": SSE, "SZSE_endpoint": SZSE, "SSE_payload": measured(sse_raw)}


def _sse(deadline):
    params = {"sqlId": "COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L", "isPagination": "true", "keyword": "",
              "pageHelp.pageNo": 1, "pageHelp.pageSize": 1000, "pageHelp.beginPage": 1,
              "pageHelp.cacheSize": 1, "pageHelp.endPage": 1, "jsonCallBack": "v5"}
    return get_bytes(SSE, params=params, referer="https://www.sse.com.cn/services/hkexsc/disclo/eligible/", deadline=deadline)


def _szse(day, deadline):
    """Never splice pages across attempts. A stale tail invalidates the whole set."""
    import hashlib
    import sys
    import time

    def attempt():
        token = str(time.time_ns())
        def page(i):
            args = {"SHOWTYPE":"JSON", "CATALOGID":"SGT_GGTBDQD", "TABKEY":"tab1", "PAGENO":i,
                    "random":token + str(i) + str(time.time_ns())}
            raw = get_bytes(SZSE, params=args,
                            referer="https://www.szse.cn/szhk/hkbussiness/underlylist/", deadline=deadline)
            doc = json.loads(raw)
            if not isinstance(doc, list) or len(doc) != 1 or not isinstance(doc[0], dict):
                raise Fail("HK_SZSE_RESPONSE_INVALID", f"page={i}")
            value = doc[0]
            try:
                spec = _szse_page(value, day, i)
            except (Fail, KeyError, TypeError, ValueError) as exc:
                fields = ("catalogid","tabkey","subname","pageno","pagecount","recordcount","pagesize")
                meta = value.get("metadata")
                summary = {k:str(meta.get(k))[:48] for k in fields} if isinstance(meta,dict) else {}
                diagnostic = dict(page=i, expected_date=day.isoformat(), observed=summary,
                                  rows=len(value["data"]) if isinstance(value.get("data"),list) else None,
                                  sha256=hashlib.sha256(raw).hexdigest())
                raise Fail("HK_SZSE_PAGE_UNVERIFIED", json.dumps(diagnostic)) from exc
            return value, {"page":i, **measured(raw)}, spec

        first = page(1)
        number = first[2][0]
        with ThreadPoolExecutor(max_workers=4) as pool:
            batch = [first, *pool.map(page, range(2, number+1))]
        values = [x[0] for x in batch]
        parse_szse(values, day)
        # Independent re-fetch binds the two edge pages through collection.
        for i in sorted({1, number}):
            repeat = page(i)
            if repeat[2] != first[2] or repeat[0]["data"] != values[i-1]["data"]:
                raise Fail("HK_SZSE_PAGE_CHANGED", f"page={i}")
        if deadline and datetime.now(HKT) >= deadline:
            raise Fail("HK_SOURCE_DEADLINE", SZSE)
        return values, [x[1] for x in batch]

    for n in range(3):
        try:
            return attempt()
        except (Fail, KeyError, TypeError, ValueError, AttributeError) as exc:
            code = getattr(exc, "code", "HK_SZSE_MALFORMED")
            print(json.dumps(dict(market="HK", stage="szse_roster", attempt=n+1, code=code,
                                  detail=str(exc)[:560])), file=sys.stderr, flush=True)
            if code == "HK_SOURCE_DEADLINE" or n == 2:
                if isinstance(exc, Fail):
                    raise
                raise Fail("HK_SZSE_MALFORMED", type(exc).__name__) from exc
            delay = 0.6 * (n+1)
            if deadline and (deadline-datetime.now(HKT)).total_seconds() <= delay:
                raise Fail("HK_SOURCE_DEADLINE", SZSE) from exc
            time.sleep(delay)


def _returned(raw, language):
    doc = json.loads(raw)
    rows = json.loads(doc["result"])
    loaded, total = _count(doc["loadedRecord"]), _count(doc["recordCnt"])
    more = doc["hasNextRow"]
    if (doc["lang"] != {"EN": "E", "ZH": "C"}[language] or not isinstance(rows, list)
            or len(rows) != loaded or type(more) is not bool or more != (loaded < total) or loaded > total):
        raise Fail("HKEXNEWS_INVENTORY_COUNTS_UNVERIFIED", language)
    return rows, more


def _hkex(window, language, deadline):
    for limit in (1000, 2000, 4000):
        p = {"sortDir": 0, "sortByOptions": "DateTime", "category": 0, "market": "SEHK", "stockId": -1,
             "documentType": "", "fromDate": window.previous.strftime("%Y%m%d"), "toDate": window.stamp,
             "lang": language, "searchType": 0, "t1code": "", "t2Gcode": "", "t2code": "", "rowRange": limit}
        raw = get_bytes(SEARCH, params=p, deadline=deadline)
        _, more = _returned(raw, language)
        if not more:
            return raw
    raise Fail("HKEXNEWS_INVENTORY_INCOMPLETE", language)


def inventory(raw, language, window, stocks):
    rows, more = _returned(raw, language)
    if more:
        raise Fail("HKEXNEWS_INVENTORY_INCOMPLETE", language)
    accepted, boundary, seen = [], [], set()
    for row in rows:
        seen_id = str(row["NEWS_ID"])
        if not re.fullmatch(r"[0-9]{1,12}", seen_id) or seen_id in seen:
            raise Fail("HKEXNEWS_ID_UNVERIFIED", language)
        seen.add(seen_id)
        when = datetime.strptime(row["DATE_TIME"], "%d/%m/%Y %H:%M").replace(tzinfo=HKT)
        code_cells = re.split(r"<br\s*/?>", row["STOCK_CODE"], flags=re.I)
        name_cells = re.split(r"<br\s*/?>", row.get("STOCK_NAME", ""), flags=re.I)
        raw_codes = tuple(sorted(set(code_cells)))
        member = tuple(sorted(stocks.keys() & set(raw_codes)))
        if not member or not window.start < when <= window.cutoff:
            continue
        title = " ".join(html.unescape(row["TITLE"]).split())
        category = " ".join(html.unescape(row["LONG_TEXT"]).split())
        doc = {"news_id": seen_id, "lang": language, "stock_codes": raw_codes, "members": member,
               "published_at": when.isoformat(), "title": title, "category": category,
               "type": row["FILE_TYPE"].upper(), "path": row["FILE_LINK"],
               "issuer_names": {c: html.unescape(n).strip() for c, n in zip(code_cells, name_cells) if c in member}}
        if when == window.cutoff:
            boundary.append(doc)
        else:
            accepted.append(doc)
    return accepted, {"all": len(rows), "indexed_members_inside": len(accepted), "boundary_minute": boundary,
                      "affected_issuers": len({s for row in accepted for s in row["members"]}), "payload": measured(raw)}


def deduplicate(en, zh):
    def key(item):
        return item["stock_codes"], item["published_at"], item["type"]

    left, right = defaultdict(list), defaultdict(list)
    for items, groups in ((en, left), (zh, right)):
        for item in items:
            groups[key(item)].append(item)
    used = set()
    output = []
    for item in en:
        matches = [other for other in right[key(item)] if abs(int(other["news_id"]) - int(item["news_id"])) == 1]
        if len(matches) == 1 and sum(abs(int(other["news_id"]) - int(matches[0]["news_id"])) == 1
                                     for other in left[key(item)]) == 1:
            other = matches[0]
            used.add(other["news_id"])
            output.append((item, other))
        else:
            output.append((item,))
    output.extend((item,) for item in zh if item["news_id"] not in used)
    return sorted(output, key=lambda rows: (rows[0]["published_at"], int(rows[0]["news_id"])))


def sources(window, *, deadline, capture=None):
    event = None
    if window.target.year == 2027:
        raw = (capture("HKEX_CALENDAR_" + window.stamp + ".html") if capture is not None
               else get_bytes(event_url(window.target), deadline=deadline))
        event = check_events(window.target,raw)
    if capture is None:
        with ThreadPoolExecutor(max_workers=4) as pool:
            sse_job = pool.submit(_sse, deadline)
            szse_job = pool.submit(_szse, window.target, deadline)
            en_job = pool.submit(_hkex, window, "EN", deadline)
            zh_job = pool.submit(_hkex, window, "ZH", deadline)
            sse_raw, (szse_pages, sz_digest), en_raw, zh_raw = (job.result() for job in (sse_job, szse_job, en_job, zh_job))
    else:
        # Fixture entry is replay-only. Do not use a current roster for a historical target.
        sse_raw = capture("SSE_" + window.stamp + ".jsonp")
        szse_raw = capture("SZSE_" + window.stamp + ".json")
        szse_pages = json.loads(szse_raw)
        sz_digest = {"captured_collection": measured(szse_raw)}
        en_raw = capture("HKEXNEWS_EN_" + window.stamp + ".raw.json")
        zh_raw = capture("HKEXNEWS_ZH_" + window.stamp + ".raw.json")
    stocks, roster_proof = roster(sse_raw, szse_pages, window.target)
    roster_proof["SZSE_payloads"] = sz_digest
    if event is not None:roster_proof["session_event"] = event
    en, en_proof = inventory(en_raw, "EN", window, stocks)
    zh, zh_proof = inventory(zh_raw, "ZH", window, stocks)
    paired = deduplicate(en, zh)
    return stocks, paired, {"aliases": sum(len(rows) == 2 for rows in paired), "total_announcement_groups": len(paired),
                            "roster": roster_proof, "HKEXnews_endpoint": SEARCH, "EN": en_proof, "ZH": zh_proof}

def calendar_refs(day):
    if day.year == 2026:
        return CALENDAR_REFS
    from hk_sessions import SHA
    return dict(HK057_sessions_sha256=SHA, HKEX=event_url(day), SSE=SSE, SZSE=SZSE)

def event_url(day):
    return f"https://www.hkex.com.hk/News/HKEX-Calendar?defaultdate={day}&sc_lang=en"

def check_events(day, raw):
    import ast
    try:
        found = re.search(r"""var\s+calendarDataSource\s*=\s*('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")\s*;""", raw.decode())
        if not found:raise ValueError("calendar missing")
        events = json.loads(ast.literal_eval(found[1]))["monthly"]
        if not isinstance(events,list):raise ValueError("invalid events")
        for event in events:
            start,end = (date.fromisoformat(event[k]) for k in ("startdate","enddate"))
            if end < start:raise ValueError("inverted dates")
            if start <= day <= end:
                title=event["name"].strip().lower()
                if not title:raise ValueError("missing event name")
                if re.search(r"south[ -]?bound|stock[ -]?connect|港股通|南向", title):
                    # Mixed settlement/trading wording is not authority to trade.
                    raise ValueError("closed or ambiguous Southbound session")
    except (ValueError,KeyError,AttributeError,SyntaxError,TypeError) as exc:
        raise Fail("HK_CONNECT_EVENT_UNVERIFIED",str(exc)) from exc
    return dict(url=event_url(day),**measured(raw))
