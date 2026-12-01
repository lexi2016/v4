"""Bounded native disclosure capture from the official HKEX title directory."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from html import unescape
from http.client import HTTPException
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, SHA256, ZONE, aware_timestamp, safe_record, timestamp
from v4_core.runner.native_capture import REAL_CAPTURE, _now
from v4_core.runner.state import json_bytes

ROLE = "announcements/exact"
PROVIDER = "HKEX_OFFICIAL_TITLE_SEARCH"
DIRECTORY_HOST = "https://www1.hkexnews.hk"
DOCUMENT_HOST = "https://www.hkexnews.hk"
DIRECTORY_PATH = "/search/titleSearchServlet.do"
DIRECTORY_LIMIT = 800
PDF_LIMIT = 8 * 1024 * 1024
TEXT_LIMIT = 120000
PACKAGE_TEXT_LIMIT = 4 * 1024 * 1024
_ISSUER = re.compile(r"[0-9]{5}")
_EVENT_ID = re.compile(r"[0-9]{1,24}")
_BREAK = re.compile(r"<br\s*/?>", re.I)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get(url: str, maximum: int) -> bytes:
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0 v4-core-research",
        "Accept": "application/json,application/pdf,*/*;q=0.1",
        "Referer": f"{DOCUMENT_HOST}/homelcititlesearch.html",
    })
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=12) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("HKEX_HTTP_RESPONSE_UNVERIFIED")
        raw = response.read(maximum + 1)
    if not raw or len(raw) > maximum:
        raise ValueError("HKEX_RESPONSE_SIZE_UNVERIFIED")
    return raw


def _directory_url(day: str) -> str:
    compact = day.replace("-", "")
    query = urlencode({
        "sortDir": 0, "sortByOptions": "DateTime", "category": 0, "market": "SEHK",
        "stockId": "", "documentType": -1, "fromDate": compact, "toDate": compact,
        "title": "", "searchType": 0, "t1code": -2, "t2Gcode": -2, "t2code": -2,
        "rowRange": DIRECTORY_LIMIT, "lang": "ZH",
    })
    return f"{DIRECTORY_HOST}{DIRECTORY_PATH}?{query}"


def _source_url(day: str, path: str) -> str:
    year, month, date = day.split("-")
    dated = re.escape(f"{year}/{month}{date}/{year}{month}{date}")
    if not re.fullmatch(rf"/listedco/listconews/(?:sehk|gem)/{dated}[A-Za-z0-9_-]+\.pdf", path, re.I):
        raise ValueError("HKEX_PDF_LINK_NOT_BOUND")
    return f"{DOCUMENT_HOST}{path}"


def _issuer_codes(raw: str) -> list[str]:
    values = _BREAK.split(raw)
    if not values or not all(_ISSUER.fullmatch(value.strip()) for value in values):
        raise ValueError("HKEX_DIRECTORY_ISSUER_UNVERIFIED")
    return [f"{value}.HK" for value in sorted({value.strip() for value in values})]


def _directory(raw: bytes) -> tuple[list[dict], bool]:
    page = json.loads(raw)
    rows = json.loads(page["result"])
    if (not isinstance(rows, list) or len(rows) > DIRECTORY_LIMIT
            or type(page.get("recordCnt")) is not int or type(page.get("loadedRecord")) is not int
            or type(page.get("hasNextRow")) is not bool or len(rows) != page["loadedRecord"]
            or page["recordCnt"] < page["loadedRecord"] or not all(isinstance(row, dict) for row in rows)):
        raise ValueError("HKEX_DIRECTORY_COUNT_UNVERIFIED")
    return rows, not page["hasNextRow"] and page["recordCnt"] == len(rows)


def _pdf_text(raw: bytes) -> str:
    import pymupdf

    if not raw.startswith(b"%PDF-"):
        raise ValueError("HKEX_PDF_CONTENT_TYPE_UNVERIFIED")
    parts, characters = [], 0
    try:
        with pymupdf.open(stream=raw, filetype="pdf") as document:
            if document.is_encrypted or not 1 <= len(document) <= 200:
                raise ValueError("HKEX_PDF_PAGE_SCOPE_UNVERIFIED")
            for page in document:
                rendered = page.get_text(sort=True).strip()
                characters += len(rendered) + 1
                if characters > TEXT_LIMIT:
                    raise ValueError("HKEX_PDF_TEXT_LIMIT")
                parts.append(rendered)
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("HKEX_PDF_READ_FAILED") from exc
    text = "\n".join(parts).strip()
    if not text:
        raise ValueError("HKEX_PDF_NO_EXTRACTABLE_TEXT")
    return text


def capture_hkex(day: str, *, issuers: tuple[str, ...] = (), max_documents: int = 48,
                 clock=_now, fetch=_get, extract=_pdf_text) -> tuple[bytes, dict]:
    day = trade_date(day)
    if (not 1 <= max_documents <= DIRECTORY_LIMIT
            or not all(_ISSUER.fullmatch(code) for code in issuers)):
        raise ValueError("HKEX_CAPTURE_SCOPE_INVALID")
    started = timestamp(clock().isoformat(), day)
    cutoff = min(started, datetime.fromisoformat(f"{day}T21:15:00+08:00"))
    directory_url = _directory_url(day)
    directory_raw = fetch(directory_url, 3 * 1024 * 1024)
    rows, full = _directory(directory_raw)
    wanted = frozenset(f"{code}.HK" for code in issuers)
    gaps, seen, candidates = Counter(), set(), []
    for row in rows:
        try:
            published = timestamp(datetime.strptime(row["DATE_TIME"], "%d/%m/%Y %H:%M")
                                  .replace(tzinfo=ZONE).isoformat(), day)
            codes = _issuer_codes(row["STOCK_CODE"])
        except (KeyError, TypeError, ValueError):
            gaps["HKEX_DIRECTORY_ROW_UNVERIFIED"] += 1
            continue
        if published > cutoff or (wanted and not wanted.intersection(codes)):
            continue
        if row.get("FILE_TYPE") != "PDF":
            gaps["HKEX_NON_PDF_FILE"] += 1
            continue
        try:
            event_id = row["NEWS_ID"]
            title, issuer = unescape(row["TITLE"]).strip(), unescape(row["STOCK_NAME"]).strip()
            url = _source_url(day, row["FILE_LINK"])
            if not _EVENT_ID.fullmatch(event_id) or event_id in seen or not title or not issuer:
                raise ValueError("HKEX_DIRECTORY_ROW_UNVERIFIED")
        except (KeyError, TypeError, ValueError):
            gaps["HKEX_DIRECTORY_ROW_UNVERIFIED"] += 1
            continue
        seen.add(event_id)
        candidates.append({"event_id": event_id, "stock_symbols": codes, "title": title[:500],
                           "issuer_name": " / ".join(_BREAK.split(issuer))[:500],
                           "published_at": published.isoformat(), "source_url": url})
    candidates.sort(key=lambda row: (row["published_at"], row["event_id"]), reverse=True)
    if len(candidates) > max_documents:
        gaps["HKEX_DOCUMENT_SCOPE_LIMIT"] = len(candidates) - max_documents
    if not full:
        gaps["HKEX_DIRECTORY_NOT_EXHAUSTED"] = 1

    def download(row):
        try:
            return fetch(row["source_url"], PDF_LIMIT), timestamp(clock().isoformat(), day)
        except (OSError, ValueError, HTTPException):
            return None, None

    documents, text_size = [], 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for offset in range(0, min(len(candidates), max_documents), 4):
            batch = candidates[offset:min(offset + 4, max_documents)]
            for row, (raw, received) in zip(batch, pool.map(download, batch), strict=True):
                if raw is None:
                    gaps["HKEX_PDF_FETCH_UNAVAILABLE"] += 1
                    continue
                try:
                    text = extract(raw)
                except ValueError as exc:
                    gaps[str(exc)] += 1
                    continue
                body = text.encode("utf-8")
                if not body or len(text) > TEXT_LIMIT or text_size + len(body) > PACKAGE_TEXT_LIMIT:
                    gaps["HKEX_BODY_PACKAGE_LIMIT"] += 1
                    continue
                text_size += len(body)
                documents.append({**row, "provider": PROVIDER, "retrieved_at": received.isoformat(),
                                  "document_sha256": sha256(raw).hexdigest(),
                                  "body_sha256": sha256(body).hexdigest(), "body_text": text})
    if not documents:
        raise ValueError("HKEX_BODY_EVIDENCE_UNAVAILABLE")
    observed = timestamp(clock().isoformat(), day)
    source = max(row["published_at"] for row in documents)
    summary = {
        "status": "PARTIAL" if gaps else "READY", "provider": PROVIDER,
        "observed_at": observed.isoformat(), "source_timestamp": source, "publication_cutoff_at": cutoff.isoformat(),
        "directory_url": directory_url, "directory_sha256": sha256(directory_raw).hexdigest(),
        "directory_rows": len(rows), "pdf_candidates": len(candidates), "body_count": len(documents),
        "requested_stock_symbols": sorted(wanted), "cannot_confirm": dict(sorted(gaps.items())),
    }
    member = {"trade_date": day, "role": ROLE, "capture_mode": REAL_CAPTURE, "documents": documents, **summary, **SAFE}
    validate_hkex_documents(day, member)
    return json_bytes(member), summary


def validate_hkex_documents(day: str, source: dict) -> dict:
    observed = timestamp(source["observed_at"], day)
    cutoff = timestamp(source["publication_cutoff_at"], day)
    docs, gaps = source["documents"], source["cannot_confirm"]
    requested = source["requested_stock_symbols"]
    if (source.get("provider") != PROVIDER or source.get("directory_url") != _directory_url(day)
            or not SHA256.fullmatch(source.get("directory_sha256", ""))
            or not isinstance(docs, list) or not docs or len(docs) != source.get("body_count")
            or not len(docs) <= source["pdf_candidates"] <= source["directory_rows"] <= DIRECTORY_LIMIT
            or not isinstance(gaps, dict) or source.get("status") != ("PARTIAL" if gaps else "READY")
            or (not gaps and len(docs) != source["pdf_candidates"])
            or not all(isinstance(value, int) and value > 0 for value in gaps.values())
            or not isinstance(requested, list) or sorted(set(requested)) != requested
            or not all(re.fullmatch(r"[0-9]{5}\.HK", code) for code in requested)
            or cutoff > min(observed, datetime.fromisoformat(f"{day}T21:15:00+08:00"))):
        raise ValueError("HKEX_BODY_SOURCE_BINDING_INVALID")
    seen, source_times = set(), []
    for row in docs:
        event, url, codes = row["event_id"], row["source_url"], row["stock_symbols"]
        published, retrieved = (timestamp(row[key], day) for key in ("published_at", "retrieved_at"))
        if (not safe_record(row) or not _EVENT_ID.fullmatch(event) or event in seen
                or not codes or sorted(set(codes)) != codes or not all(re.fullmatch(r"[0-9]{5}\.HK", code) for code in codes)
                or (requested and not set(requested).intersection(codes))
                or row["provider"] != PROVIDER or not url.startswith(DOCUMENT_HOST)
                or _source_url(day, url.removeprefix(DOCUMENT_HOST)) != url
                or not published <= min(cutoff, retrieved) <= observed or retrieved > observed
                or not SHA256.fullmatch(row.get("document_sha256", ""))
                or not row.get("title") or not row.get("issuer_name")
                or not 1 <= len(row["body_text"]) <= TEXT_LIMIT
                or sha256(row["body_text"].encode("utf-8")).hexdigest() != row.get("body_sha256")):
            raise ValueError("HKEX_BODY_ROW_BINDING_INVALID")
        seen.add(event)
        source_times.append(published)
    if max(source_times) != aware_timestamp(source["source_timestamp"]):
        raise ValueError("HKEX_BODY_SOURCE_TIME_UNBOUND")
    return {key: source[key] for key in (
        "status", "provider", "publication_cutoff_at", "directory_url", "directory_sha256",
        "directory_rows", "pdf_candidates", "body_count", "requested_stock_symbols", "cannot_confirm", "documents"
    )}


CONNECT_MEMBERSHIP_ROLE = "announcements/connect-membership"
_MEMBERSHIP_SCHEMA = "v4.hk_connect_membership_snapshot.v1"
_CONNECT_URLS = {
    "SZSE": ("www.szse.cn", "/api/report/ShowReport/data"),
    "SSE": ("query.sse.com.cn", "/commonQuery.do"),
}


def validate_connect_membership(day: str, source: dict) -> dict:
    """Verify the same-date complete domestic-exchange scopes and source references."""
    observed = timestamp(source["observed_at"], day)
    timestamp(source["source_timestamp"], day)
    providers = source.get("providers")
    if (source.get("schema") != _MEMBERSHIP_SCHEMA or not isinstance(providers, dict) or not providers
            or not providers.keys() <= _CONNECT_URLS.keys()):
        raise ValueError("HK_CONNECT_MEMBERSHIP_SCOPE_INVALID")
    for provider, evidence in providers.items():
        if not isinstance(evidence, dict):
            raise ValueError("HK_CONNECT_MEMBERSHIP_COMPLETE_LIST_UNBOUND")
        count = evidence.get("record_count")
        symbols = evidence.get("members")
        pages = evidence.get("source_pages")
        if (evidence.get("effective_date") != day or type(count) is not int or not 1 <= count <= 2000
                or not isinstance(symbols, list) or len(symbols) != count
                or not all(isinstance(code, str) and re.fullmatch(r"[0-9]{5}\.HK", code) for code in symbols)
                or symbols != sorted(set(symbols)) or not isinstance(pages, list) or not 1 <= len(pages) <= 64):
            raise ValueError("HK_CONNECT_MEMBERSHIP_COMPLETE_LIST_UNBOUND")
        rows, seen = 0, set()
        for page in pages:
            if not isinstance(page, dict) or not isinstance(page.get("url"), str):
                raise ValueError("HK_CONNECT_MEMBERSHIP_SOURCE_PAGE_INVALID")
            link = urlsplit(page["url"])
            query = parse_qs(link.query, keep_blank_values=True)
            host, path = _CONNECT_URLS[provider]
            if provider == "SZSE":
                expected = {"SHOWTYPE": ["JSON"], "CATALOGID": ["SGT_GGTBDQD"], "TABKEY": ["tab1"]}
                number = query.get("PAGENO", [])
                page_key = "PAGENO"
            else:
                number = query.get("pageHelp.pageNo", [])
                page_key = "pageHelp.pageNo"
                expected = {"sqlId": ["COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L"], "isPagination": ["true"], "keyword": [""],
                            "pageHelp.pageSize": ["100"], "pageHelp.cacheSize": ["1"], "pageHelp.beginPage": number,
                            "pageHelp.endPage": number}
            if (link.scheme != "https" or link.netloc != host or link.path != path or link.fragment
                    or any(query.get(key) != value for key, value in expected.items())
                    or query.keys() != expected.keys() | {page_key}
                    or len(number) != 1 or re.fullmatch(r"[1-9][0-9]?", number[0]) is None
                    or not isinstance(page.get("sha256"), str) or not SHA256.fullmatch(page["sha256"])
                    or type(page.get("rows")) is not int or page["rows"] <= 0):
                raise ValueError("HK_CONNECT_MEMBERSHIP_SOURCE_PAGE_INVALID")
            seen.add(int(number[0]))
            rows += page["rows"]
        if rows != count or seen != set(range(1, len(pages) + 1)):
            raise ValueError("HK_CONNECT_MEMBERSHIP_PAGE_COUNT_UNBOUND")
    return {"schema": _MEMBERSHIP_SCHEMA, "status": "READY" if len(providers) == 2 else "PARTIAL",
            "trade_date": day, "membership_effective_date": day, "observed_at": observed.isoformat(),
            "providers": providers, **SAFE}
