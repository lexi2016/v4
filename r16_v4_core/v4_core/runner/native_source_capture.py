"""Sealed public-source acquisition for the scheduled native V4 owner.

The parent scheduler is fenced from network access. This module is executed as a
bounded child process (not import-time) and only performs read-only HTTP pulls of
the public sources already accepted by the native contracts. It never publishes;
it writes content-addressed staging indexes that the parent admits and materializes.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date, datetime, timedelta
from hashlib import sha256
from http.client import HTTPSConnection
from ipaddress import ip_address
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from threading import local
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import CalendarCoverageError, SessionCalendar, US_CALENDAR_URL, US_ZONE
from v4_core.contracts.workbench import CONTEXT_ROLE, HK_DAILY_ROLE, HK_DAILY_SLOT, KIND as WORKBENCH_KIND, SLOT
from v4_core.contracts.workflows import SAFE, SHA256, ZONE, aware_timestamp, safe_record, timestamp
from v4_core.publications import NativePublications
from v4_core.runner.hkex_capture import DIRECTORY_HOST, DOCUMENT_HOST, capture_hkex
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, _read_local, _staged, validate_capture_member
from v4_core.runner.native_capture_scope import require_capture_home
from v4_core.runner.native_market_context import _asia_quote, _us_benchmarks
from v4_core.runner.native_workbench import HK_INPUT_SCHEMA_V2, HK_TENCENT_HISTORY_BASIS
from v4_core.runner.plan import CLAIM_WINDOW
from v4_core.runner.plan_dynamic_events import US_CLOSE_BUFFER
from v4_core.runner.state import publish_bytes, writer_lease

CAPTURE_OWNER = "v4_core.native_source_capture"
MANAGER_ROLE = "manager/workbench-research"
MEMBERSHIP_ROLE = "announcements/connect-membership"
MEMBERSHIP_LATE_ROLE = "announcements/connect-membership-late"
ANNOUNCEMENTS_ROLE = "announcements/exact"
US_CLOSE_ROLE = "workbench/context-us-close"
ASIA_OPEN_ROLE = "workbench/context-asia-open"
_TIMED_CONTEXT_SCHEMA = "v4.native_timed_context_input.v1"
_ASIA_OPEN_SYMBOLS = ("^N225", "^KS11")
CHILD_TIMEOUT_SECONDS = 300
SOURCE_WINDOWS = {
    "0800": (HK_DAILY_ROLE, MEMBERSHIP_ROLE),
    "0830": (CONTEXT_ROLE,),
    "1540": (ANNOUNCEMENTS_ROLE, MEMBERSHIP_LATE_ROLE),
}
MANAGER_INPUT_WINDOW = "1610"
SSE_URL = "https://query.sse.com.cn/commonQuery.do"
SZSE_URL = "https://www.szse.cn/api/report/ShowReport/data"
YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
TENCENT_HOST = "web.ifzq.gtimg.cn"
FUTUNN_HOST = "www.futunn.com"
ISSUER_RELATION_HOSTS = {
    "data.alibabagroup.com", "www.prnewswire.com", "ir.baidu.com", "ir.jd.com",
    "ir.trip.com", "www.sec.gov", "www.hkexnews.hk", "www1.hkexnews.hk",
}
PUBLIC_SOURCE_HOSTS = frozenset({
    "query.sse.com.cn", "www.szse.cn", *YAHOO_HOSTS, TENCENT_HOST, FUTUNN_HOST,
    "www.hkex.com.hk", "www.nyse.com", *ISSUER_RELATION_HOSTS,
})
_SOCKET_SCOPE = local()
HK_UNIVERSE_EXTRAS = {
    "09988.HK": "阿里巴巴-W", "09888.HK": "百度集团-SW", "09618.HK": "京东集团-SW",
    "09961.HK": "携程集团-S", "00700.HK": "腾讯控股",
}
ISSUERS = (
    ("BABA", "09988.HK", "阿里巴巴-W", "2026-11-06",
     "https://data.alibabagroup.com/ir_filings/HKEX/09988/en/202611062026110600669/2026110600669.pdf", True),
    ("BIDU", "09888.HK", "百度集团-SW", "2026-10-27",
     "https://www.hkexnews.hk/listedco/listconews/sehk/2026/1027/2026102700440.pdf", True),
    ("JD", "09618.HK", "京东集团-SW", "2026-11-04",
     "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1104/2026110401524.pdf", True),
    ("TCOM", "09961.HK", "携程集团-S", "2026-11-19",
     "https://www.prnewswire.com/news-releases/tripcom-group-limited-to-report-third-quarter-of-2026-financial-results-on-december-1-2026-us-time-302945070.html", False),
)
_SSE_PAGE = SSE_URL + "?" + urlencode({
    "sqlId": "COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L", "isPagination": "true", "keyword": "",
    "pageHelp.pageSize": "100", "pageHelp.cacheSize": "1",
})
_SZSE_PAGE = SZSE_URL + "?" + urlencode({
    "SHOWTYPE": "JSON", "CATALOGID": "SGT_GGTBDQD", "TABKEY": "tab1",
})


def _now() -> datetime:
    return datetime.now(ZONE)


def _public_address(address: tuple, family: int) -> bool:
    try:
        parsed = ip_address(address[0])
    except (IndexError, TypeError, ValueError):
        return False
    if (family, parsed.version, len(address)) not in {(socket.AF_INET, 4, 2), (socket.AF_INET6, 6, 4)}:
        return False
    return (address[1] == 443 and (len(address) == 2 or address[2:] == (0, 0))
            and parsed.is_global and not (parsed.is_multicast or parsed.is_reserved)
            and getattr(parsed, "ipv4_mapped", None) is None)


def public_source_socket_allowed(address) -> bool:
    """Release audit-hook callback for the single already-validated numeric address."""
    return isinstance(address, tuple) and address == getattr(_SOCKET_SCOPE, "address", None)


def _connect_public(endpoint, timeout, source_address=None):
    host, port = endpoint
    if host not in PUBLIC_SOURCE_HOSTS or port != 443 or source_address is not None:
        raise ValueError("SOURCE_CAPTURE_CONNECT_SCOPE_DENIED")
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not addresses or any(not _public_address(address, family) for family, _, _, _, address in addresses):
        raise ValueError("SOURCE_CAPTURE_NONPUBLIC_ADDRESS_DENIED")
    error = OSError("SOURCE_CAPTURE_PUBLIC_ENDPOINT_UNAVAILABLE")
    for family, kind, protocol, _, address in addresses:
        connection = socket.socket(family, kind, protocol)
        try:
            connection.settimeout(timeout)
            _SOCKET_SCOPE.address = address
            try:
                connection.connect(address)
            finally:
                del _SOCKET_SCOPE.address
            return connection
        except BaseException as exc:
            connection.close()
            if not isinstance(exc, OSError):
                raise
            error = exc
    raise error


def _fetch_bytes(url: str, cap: int, *, allowed: frozenset[str] | set[str],
                 headers: dict[str, str] | None = None) -> bytes:
    target = urlsplit(url)
    host = target.hostname
    if (target.scheme != "https" or host not in PUBLIC_SOURCE_HOSTS or host not in allowed
            or target.netloc != host or not target.path.startswith("/") or target.fragment):
        raise ValueError("SOURCE_CAPTURE_HTTP_SCOPE_DENIED")
    # A direct HTTPS connection retains TLS hostname verification. Unlike a
    # URL opener it has no proxy or redirect behavior.
    connection = HTTPSConnection(host, timeout=12)
    connection._create_connection = _connect_public
    try:
        path = f"{target.path}?{target.query}" if target.query else target.path
        connection.request("GET", path, headers={
            "User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity", **(headers or {}),
        })
        with connection.getresponse() as reply:
            if reply.status != 200:
                raise ValueError(f"SOURCE_CAPTURE_HTTP_STATUS_{reply.status}")
            declared = reply.headers.get("Content-Length")
            if declared is not None and (not declared.isdecimal() or int(declared) > cap):
                raise ValueError("SOURCE_CAPTURE_CONTENT_LENGTH_INVALID")
            raw = reply.read(cap + 1)
    finally:
        connection.close()
    if not 0 < len(raw) <= cap:
        raise ValueError("SOURCE_CAPTURE_BODY_SIZE_INVALID")
    return raw


def _h(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _canonical(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _observed_at(day: str, clock) -> str:
    return timestamp(clock().isoformat(), day).isoformat()


def _bounded(exc: BaseException) -> str:
    text = " ".join(str(exc).split())[:120]
    code = str(exc).strip()
    if re.fullmatch(r"[A-Z][A-Z0-9_]{3,95}", code):
        return code
    return f"{type(exc).__name__.upper()}:{text}" if text else type(exc).__name__.upper()


def _staged_root(home: Path, day: str) -> Path:
    root = home / "data" / "native_inputs" / day / "staged"
    if root.resolve() != root:
        raise ValueError("SOURCE_CAPTURE_STAGING_ROOT_UNBOUND")
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write_member(root: Path, raw: bytes, suffix: str = ".json", *, lease=None) -> str:
    if lease is None:
        with writer_lease(root, root, "native-source-stage-member") as own:
            return _write_member(root, raw, suffix, lease=own)
    name = _h(raw) + suffix
    target = root / name
    if target.resolve() != target:
        raise ValueError("SOURCE_CAPTURE_MEMBER_PATH_UNBOUND")
    if target.exists():
        if not target.is_file() or target.stat().st_size > len(raw):
            raise ValueError("SOURCE_CAPTURE_MEMBER_CONFLICT")
        previous = target.read_bytes()
        if previous == raw:
            return name
        # A strict prefix can only be repaired by the exact bytes at this hash.
        if len(previous) >= len(raw) or not raw.startswith(previous):
            raise ValueError("SOURCE_CAPTURE_MEMBER_CONFLICT")
        orphan = root / ".torn" / f"{name}.{_h(previous)}"
        if orphan.resolve() != orphan or (orphan.exists() and orphan.read_bytes() != previous):
            raise ValueError("SOURCE_CAPTURE_TORN_EVIDENCE_CONFLICT")
        if not orphan.exists():
            publish_bytes(orphan, previous, lease=lease)
    publish_bytes(target, raw, lease=lease)
    return name


def stage_sources(home: Path, day: str, payloads: dict[str, bytes]) -> dict:
    """Write one staging index compatible with native_capture.collect_window_inputs."""
    day = trade_date(day)
    if not payloads:
        raise ValueError("SOURCE_CAPTURE_NO_PAYLOADS")
    root = _staged_root(home, day)
    validated = {}
    for role, raw in payloads.items():
        if role.count("/") != 1 or not isinstance(raw, bytes) or not raw:
            raise ValueError("SOURCE_CAPTURE_ROLE_OR_MEMBER_INVALID")
        validated[role] = _canonical_payload(raw, role, day)
    with writer_lease(root, root, "native-source-stage-index") as lease:
        sources = {role: {"path": _write_member(root, member, lease=lease), "sha256": _h(member)}
                   for role, member in validated.items()}
        index = {"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                 "capture_owner": CAPTURE_OWNER, "sources": sources, **SAFE}
        encoded = _canonical(index)
        pin = _h(encoded)
        _write_member(root, encoded, lease=lease)
    return {"status": "STAGED", "pin": pin, "roles": sorted(sources),
            "sources": {role: sources[role]["sha256"] for role in sources}}


def _canonical_payload(raw: bytes, role: str, day: str) -> bytes:
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("role") != role or trade_date(value.get("trade_date")) != day:
        raise ValueError("SOURCE_CAPTURE_PAYLOAD_BINDING_INVALID")
    if value.get("capture_mode") != REAL_CAPTURE or value.get("fixture") is not False or not safe_record(value):
        raise ValueError("SOURCE_CAPTURE_PAYLOAD_UNSAFE")
    return _canonical(value)


def _member(role: str, day: str, body: dict, observed: str, source_at: str) -> bytes:
    return _canonical({"role": role, "trade_date": day, "capture_mode": REAL_CAPTURE,
                       "observed_at": observed, "source_timestamp": source_at, "fixture": False,
                       **body, **SAFE})


def capture_membership(day: str, *, clock=_now, fetch=_fetch_bytes, role: str = MEMBERSHIP_ROLE) -> dict:
    """Fetch the complete same-day SSE/SZSE HK Connect scopes."""
    day = trade_date(day)
    _observed_at(day, clock)
    if role not in {MEMBERSHIP_ROLE, MEMBERSHIP_LATE_ROLE}:
        raise ValueError("HK_CONNECT_MEMBERSHIP_ROLE_INVALID")
    providers = {}

    def sse_page(number: int) -> dict:
        url = _SSE_PAGE + "&" + urlencode({
            "pageHelp.pageNo": number, "pageHelp.beginPage": number, "pageHelp.endPage": number,
        })
        raw = fetch(url, 200_000, allowed={"query.sse.com.cn"}, headers={"Referer": "https://www.sse.com.cn/", "Accept": "application/json, text/plain, */*"})
        value = json.loads(raw)
        help_ = value.get("pageHelp") or {}
        rows = value.get("result")
        if help_.get("pageNo") != number or not isinstance(rows, list) or not rows:
            raise ValueError("HK_CONNECT_SSE_PAGE_INVALID")
        if any(row.get("UPDATE_DATE") != day for row in rows):
            raise ValueError("HK_CONNECT_MEMBERSHIP_EFFECTIVE_DATE_UNAVAILABLE")
        codes = [row["SECURITY_CODE"] + ".HK" for row in rows]
        return {"url": url, "sha256": _h(raw), "rows": len(rows), "codes": codes,
                "page_count": help_.get("pageCount"), "record_count": help_.get("total")}

    first = sse_page(1)
    count = first.get("page_count")
    if type(count) is not int or not 1 <= count <= 32:
        raise ValueError("HK_CONNECT_SSE_PAGE_COUNT_INVALID")
    pages = [first] + [sse_page(n) for n in range(2, count + 1)]
    if any(page["page_count"] != count for page in pages):
        raise ValueError("HK_CONNECT_SSE_PAGE_COUNT_INVALID")
    sse = sorted({code for page in pages for code in page["codes"]})
    if any(page["record_count"] != len(sse) for page in pages) or len(sse) != sum(page["rows"] for page in pages):
        raise ValueError("HK_CONNECT_SSE_MEMBER_COUNT_MISMATCH")
    providers["SSE"] = {"effective_date": day, "members": sse, "record_count": len(sse),
                        "source_pages": [{k: page[k] for k in ("url", "sha256", "rows")} for page in pages]}

    def szse_page(number: int) -> dict:
        url = _SZSE_PAGE + "&" + urlencode({"PAGENO": number})
        raw = fetch(url, 200_000, allowed={"www.szse.cn"}, headers={"Referer": "https://www.szse.cn/", "Accept": "application/json, text/javascript, */*; q=0.01"})
        value = json.loads(raw)
        if not isinstance(value, list) or len(value) != 1:
            raise ValueError("HK_CONNECT_SZSE_PAGE_INVALID")
        meta, rows = value[0].get("metadata") or {}, value[0].get("data")
        subname = meta.get("subname")
        if subname != day:
            raise ValueError("HK_CONNECT_MEMBERSHIP_EFFECTIVE_DATE_UNAVAILABLE")
        if (meta.get("catalogid") != "SGT_GGTBDQD" or value[0].get("error")
                or meta.get("pageno") != number or not isinstance(rows, list) or not rows):
            raise ValueError("HK_CONNECT_SZSE_PAGE_INVALID")
        codes = [row["zqdm"] + ".HK" for row in rows]
        return {"url": url, "sha256": _h(raw), "rows": len(rows), "codes": codes,
                "page_count": meta.get("pagecount"), "record_count": meta.get("recordcount")}

    first = szse_page(1)
    count = first.get("page_count")
    if type(count) is not int or not 1 <= count <= 64:
        raise ValueError("HK_CONNECT_SZSE_PAGE_COUNT_INVALID")
    pages = [first] + [szse_page(n) for n in range(2, count + 1)]
    if any(page["page_count"] != count for page in pages):
        raise ValueError("HK_CONNECT_SZSE_PAGE_COUNT_INVALID")
    szse = sorted({code for page in pages for code in page["codes"]})
    if any(page["record_count"] != len(szse) for page in pages) or len(szse) != sum(page["rows"] for page in pages):
        raise ValueError("HK_CONNECT_SZSE_MEMBER_COUNT_MISMATCH")
    if sse != szse:
        raise ValueError("HK_CONNECT_MEMBERSHIP_PROVIDER_SCOPE_MISMATCH")
    providers["SZSE"] = {"effective_date": day, "members": szse, "record_count": len(szse),
                         "source_pages": [{k: page[k] for k in ("url", "sha256", "rows")} for page in pages]}
    observed = _observed_at(day, clock)
    source_at = f"{day}T00:00:00+08:00"
    body = {"schema": "v4.hk_connect_membership_snapshot.v1", "status": "READY", "trade_date": day,
            "membership_effective_date": day, "observed_at": observed, "source_timestamp": source_at,
            "providers": providers, "RESEARCH_ONLY": True, **SAFE}
    from v4_core.runner.hkex_capture import validate_connect_membership

    validate_connect_membership(day, body)
    return {"status": "READY", "roles": [role], "payloads": {role: _member(
        role, day, {"schema": body["schema"], "status": body["status"], "source_timestamp_precision": "DATE_ONLY",
        "membership_effective_date": day, "providers": providers}, observed, source_at)}, "members": len(sse)}


def _yahoo_hk(symbol: str, start: str, end: str, *, fetch=_fetch_bytes) -> tuple[dict, dict]:
    code = f"{int(symbol[:5]):04d}"
    stamp_start = int(datetime.fromisoformat(start + "T00:00:00+08:00").timestamp())
    stamp_end = int(datetime.fromisoformat(end + "T23:59:59+08:00").timestamp())
    query = urlencode({"period1": stamp_start, "period2": stamp_end, "interval": "1d",
                       "events": "history,div,splits", "includeAdjustedClose": "true"})
    last_error = None
    for host in YAHOO_HOSTS:
        url = f"https://{host}/v8/finance/chart/{code}.HK?" + query
        try:
            raw = fetch(url, 22_000, allowed={host})
            result = json.loads(raw)["chart"]["result"][0]
            meta = result["meta"]
            if (meta.get("symbol"), meta.get("currency"), meta.get("exchangeTimezoneName"), meta.get("dataGranularity")) == (
                    code + ".HK", "HKD", "Asia/Hong_Kong", "1d"):
                quotes = result["indicators"]["quote"][0]
                adjusted = (result["indicators"].get("adjclose") or [{}])[0].get("adjclose") or []
                bars = []
                for index, epoch in enumerate(result.get("timestamp") or []):
                    session = datetime.fromtimestamp(epoch, ZoneInfo("Asia/Hong_Kong")).date().isoformat()
                    if session < start or session > end:
                        continue
                    values = {key: (quotes.get(key) or [None] * (index + 1))[index]
                              for key in ("open", "high", "low", "close", "volume")}
                    adj = adjusted[index] if index < len(adjusted) else None
                    if any(type(value) is not float and type(value) is not int for value in (*values.values(), adj)):
                        continue
                    if any(not math.isfinite(float(value)) for value in (*values.values(), adj)):
                        continue
                    if min(float(values[key]) for key in ("open", "high", "low", "close")) <= 0 or float(values["volume"]) < 0:
                        continue
                    if adj is None or float(adj) <= 0:
                        continue
                    if not (values["low"] <= min(values["open"], values["close"]) <= max(values["open"], values["close"]) <= values["high"]):
                        continue
                    bars.append({"trade_date": session, "open": float(values["open"]), "high": float(values["high"]),
                                 "low": float(values["low"]), "close": float(values["close"]),
                                 "adjusted_close": float(adj), "volume": float(values["volume"])})
                if not bars or bars[-1]["trade_date"] != end:
                    raise ValueError("HK_SOURCE_FINAL_SESSION_ABSENT")
                item = {"symbol": symbol, "source_url": url, "source_sha256": _h(raw), "data_currency": "HKD",
                        "adjustment": "YAHOO_ADJCLOSE_RATIO_ASOF", "bars": bars}
                return item, {"symbol": symbol, "rows": len(bars), "raw_sha256": _h(raw),
                              "source_url": url, "last_session": bars[-1]["trade_date"]}
        except Exception as exc:  # try the alternate Yahoo host only
            last_error = exc
    raise ValueError(_bounded(last_error or ValueError("HK_SOURCE_UNAVAILABLE")))


def _pool_group(publications: NativePublications, day: str) -> tuple[dict, dict]:
    pool = publications.read(day, "pool", "d1")
    group = pool["payload"]["pools"].get("hk_connect_pool", {}) if pool else {}
    binding = group.get("source_binding") or {}
    rows = group.get("rows") or []
    if (not pool or group.get("status") != "READY" or group.get("cannot_confirm")
            or binding.get("role") != "HK_CONNECT_D1_TOP100_0_2"
            or not isinstance(binding.get("signal_date"), str) or len(rows) != 100
            or any(not re.fullmatch(r"[0-9]{5}\.HK", row.get("symbol") or "") for row in rows)):
        raise ValueError("HK_WORKBENCH_D1_CORE_SCOPE_UNBOUND")
    return pool, group


def _tencent_hk(symbol: str, start: str, end: str, *, fetch=_fetch_bytes) -> tuple[dict | None, dict]:
    code = symbol[:5]
    param = ",".join(("hk" + code, "day", start, end, "100", "qfq"))
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?" + urlencode({"param": param})
    try:
        raw = fetch(url, 16_000, allowed={"web.ifzq.gtimg.cn"})
        base = json.loads(raw)
        if base.get("code") != 0:
            raise ValueError("TENCENT_SOURCE_STATUS_INVALID")
        packet = base["data"]["hk" + code]
        if not isinstance(packet.get("qfqday"), list):
            raise ValueError("TENCENT_VERIFIED_QFQ_SERIES_UNAVAILABLE")
        bars = []
        for line in packet["qfqday"]:
            session, opened, closed, high, low, volume = line[:6]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", session):
                continue
            values = [float(opened), float(closed), float(high), float(low), float(volume)]
            if any(not math.isfinite(value) for value in values):
                continue
            row = {"trade_date": session, "open": values[0], "high": values[2], "low": values[3],
                   "close": values[1], "adjusted_close": values[1], "volume": values[4]}
            if (min(row["open"], row["close"], row["high"], row["low"]) <= 0 or row["volume"] < 0
                    or row["low"] > min(row["open"], row["close"]) or row["high"] < max(row["open"], row["close"])):
                continue
            bars.append(row)
        if not bars or bars[-1]["trade_date"] != end:
            raise ValueError("TENCENT_SOURCE_FINAL_SESSION_ABSENT")
        raw_series = packet.get("day") or []
        if raw_series and (raw_series[-1][0] != end or abs(float(raw_series[-1][2]) - bars[-1]["close"]) > 0.005):
            raise ValueError("TENCENT_QFQ_ASOF_ANCHOR_MISMATCH")
        item = {"symbol": symbol, "source_url": url, "source_sha256": _h(raw), "data_currency": "HKD",
                "adjustment": HK_TENCENT_HISTORY_BASIS, "provider_series_key": "qfqday",
                "volume_unit": "TENCENT_REPORTED_VOLUME", "anchor_close": bars[-1]["close"], "bars": bars}
        return item, {"symbol": symbol, "series": "qfqday", "rows": len(bars), "raw_sha256": _h(raw), "source_url": url}
    except Exception as exc:
        return None, {"symbol": symbol, "reason": _bounded(exc), "source_url": url}


def _verified_hk_history(symbol: str, start: str, end: str, *, fetch=_fetch_bytes) -> tuple[dict | None, dict]:
    item, provider = _tencent_hk(symbol, start, end, fetch=fetch)
    if item is not None:
        return item, provider
    try:
        return _yahoo_hk(symbol, start, end, fetch=fetch)
    except Exception as exc:
        return None, {"symbol": symbol, "reason": _bounded(exc), "tencent_gap": provider["reason"]}


def capture_hk_daily(day: str, *, home: Path, clock=_now, fetch=_fetch_bytes,
                     calendar: SessionCalendar | None = None) -> dict:
    day = trade_date(day)
    captured = aware_timestamp(_observed_at(day, clock))
    calendar = calendar if calendar is not None else SessionCalendar.from_runtime()
    hk_scope = calendar.date_context("HK", captured, observation_session=day)
    connect_scope = calendar.date_context("HK_CONNECT", captured, observation_session=day)
    publications = NativePublications(home / "data", home / "logs")
    pool, group = _pool_group(publications, day)
    if trade_date(group["source_binding"]["signal_date"]) != connect_scope.source_session:
        raise ValueError("HK_WORKBENCH_D1_SIGNAL_SESSION_UNBOUND")
    source_date = hk_scope.source_session
    start = (date.fromisoformat(source_date) - timedelta(days=120)).isoformat()
    sessions = calendar.session_window("HK", start, source_date)
    if not 61 <= len(sessions) <= 180 or sessions[-1] != source_date:
        raise ValueError("HK_WORKBENCH_CALENDAR_WINDOW_INVALID")
    root = _staged_root(home, day)
    calendar_name = _write_member(root, calendar.raw, ".json")
    calendar_url = calendar.authority_url("HK", source_date)
    core = {row["symbol"]: row.get("name") for row in group["rows"]}
    universe = {**core, **HK_UNIVERSE_EXTRAS}
    items, failures = [], []
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {symbol: executor.submit(_verified_hk_history, symbol, sessions[0], source_date, fetch=fetch)
                   for symbol in universe}
        for symbol, future in futures.items():
            item, report = future.result()
            if item is None:
                failures.append(report)
                continue
            item["name"] = universe[symbol]
            items.append(item)
    if not items:
        raise ValueError("HK_WORKBENCH_NO_VERIFIED_HISTORY")
    observed = _observed_at(day, clock)
    source_at = hk_scope.source_close_at
    packet = {"schema": HK_INPUT_SCHEMA_V2, "source_date": source_date, "observation_date": day,
              "captured_at": observed, "source_timestamp_precision": "SESSION_CLOSE",
              "date_context": {"HK": asdict(hk_scope), "HK_CONNECT": asdict(connect_scope)},
              "source_refs": {
                  "calendar": {"path": calendar_name, "sha256": calendar.sha256, "source_url": calendar_url,
                               "provenance": "Sealed HK securities calendar"},
                  "d1_pool": {"sha256": pool["input_sha256"], "provenance": f"native pool/d1 publication {pool['publication_id']}"},
              },
              "calendar": {"sessions": sessions, "source_url": calendar_url, "sha256": calendar.sha256},
              "securities": items, "gaps": failures, **SAFE}
    raw = _canonical(packet)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("HK_WORKBENCH_INPUT_TOO_LARGE")
    payload = _member(HK_DAILY_ROLE, day, json.loads(raw), observed, source_at)
    return {"status": "READY" if not failures else "PARTIAL", "roles": [HK_DAILY_ROLE],
            "payloads": {HK_DAILY_ROLE: payload}, "captured": len(items), "failed": failures[:8],
            "calendar_sessions": len(sessions), "core": len(core)}


def _yahoo_quote(us: str, start: str, end: str, *, fetch=_fetch_bytes) -> tuple[dict, dict]:
    first = datetime.fromisoformat(trade_date(start)).replace(tzinfo=US_ZONE)
    following = datetime.fromisoformat(trade_date(end)).replace(tzinfo=US_ZONE) + timedelta(days=1)
    query = urlencode({"period1": int(first.timestamp()), "period2": int(following.timestamp()), "interval": "1d"})
    last = None
    for host in YAHOO_HOSTS:
        url = f"https://{host}/v8/finance/chart/{us}?" + query
        try:
            raw = fetch(url, 22_000, allowed={host})
            encoded = json.loads(raw)["chart"]["result"][0]
            if (encoded["meta"].get("symbol"), encoded["meta"].get("currency"),
                    encoded["meta"].get("exchangeTimezoneName")) == (us, "USD", "America/New_York"):
                return {"path": None, "sha256": _h(raw), "url": url, "raw": raw}, encoded
        except Exception as exc:
            last = exc
    raise ValueError(_bounded(last or ValueError("MARKET_CONTEXT_ISSUER_QUOTE_UNAVAILABLE")))


def _timed_context_session(role, day, scheduled, calendar):
    if role == US_CLOSE_ROLE:
        session = calendar.latest_completed("US", scheduled)
        if session.close_at + US_CLOSE_BUFFER != scheduled:
            raise ValueError("TIMED_CONTEXT_US_CLOSE_WINDOW_UNBOUND")
        return session
    if (role != ASIA_OPEN_ROLE or scheduled.strftime("%H:%M:%S") != "08:00:00"
            or not any(calendar.session(market, day) for market in ("A", "HK_CONNECT"))):
        raise ValueError("TIMED_CONTEXT_ASIA_OPEN_WINDOW_UNBOUND")
    return None


def _verify_timed_context(root, day, role, packet, digest, scheduled, cutoff, calendar):
    captured = timestamp(packet.get("observed_at"), day)
    if (packet.get("schema") != _TIMED_CONTEXT_SCHEMA or packet.get("fixture") is not False
            or packet.get("calendar_sha256") != calendar.sha256
            or timestamp(packet.get("scheduled_for"), day) != scheduled
            or not scheduled <= captured <= cutoff or captured >= scheduled + CLAIM_WINDOW):
        raise ValueError("TIMED_CONTEXT_CAPTURE_WINDOW_UNBOUND")
    session = _timed_context_session(role, day, scheduled, calendar)
    if session:
        if packet.get("source_session") != session.date or aware_timestamp(packet.get("source_timestamp")) != session.close_at:
            raise ValueError("TIMED_CONTEXT_US_SESSION_UNBOUND")
        verified = _us_benchmarks(root, day, packet["us"], captured,
            {"path": f"/native_inputs/{day}/staged/{digest}.json", "sha256": digest}, sealed_calendar=calendar)
        if any(aware_timestamp(row["read_at"]) < scheduled for row in verified["rows"]):
            raise ValueError("TIMED_CONTEXT_US_SOURCE_CAPTURE_PRECEDES_WINDOW")
        return verified
    if packet.get("source_session") != day or set(packet["asia"]) != set(_ASIA_OPEN_SYMBOLS):
        raise ValueError("TIMED_CONTEXT_JP_KR_SOURCE_UNBOUND")
    rows = [_asia_quote(root, day, symbol, packet["asia"][symbol], captured) for symbol in _ASIA_OPEN_SYMBOLS]
    times = [aware_timestamp(row["source_asof"]) for row in rows]
    if min(times) < scheduled or max(times) != aware_timestamp(packet.get("source_timestamp")):
        raise ValueError("TIMED_CONTEXT_JP_KR_SESSION_QUOTE_UNBOUND")
    return None


def capture_timed_context(home: Path, role: str, scheduled: datetime, *, calendar: SessionCalendar,
                          clock=_now, fetch=_fetch_bytes) -> dict:
    """Capture one admitted slot through the existing public-source owner."""
    scheduled = aware_timestamp(scheduled.isoformat())
    day = scheduled.date().isoformat()
    require_capture_home(home, day, roles=frozenset({role}))
    session = _timed_context_session(role, day, scheduled, calendar)
    begun = timestamp(_observed_at(day, clock), day)
    if not scheduled <= begun < scheduled + CLAIM_WINDOW:
        raise ValueError("TIMED_CONTEXT_CAPTURE_WINDOW_UNBOUND")
    root = _staged_root(home, day)

    def original(url, limit, host):
        raw = fetch(url, limit, allowed={host})
        recorded = _observed_at(day, clock)
        name = _write_member(root, raw)
        return {"path": name, "sha256": _h(raw), "recorded_at": recorded, "source_url": url}, raw

    body = {"schema": _TIMED_CONTEXT_SCHEMA, "calendar_sha256": calendar.sha256,
            "scheduled_for": scheduled.isoformat(), "source_session": session.date if session else day}
    if session:
        calendar_name = _write_member(root, calendar.raw)
        calendar_ref = {"path": calendar_name, "sha256": calendar.sha256, "recorded_at": begun.isoformat(),
                        "source_url": US_CALENDAR_URL, "session_close_at": session.close_at.isoformat()}
        body["us"] = {"calendar": calendar_ref, "benchmarks": {
            symbol: original(f"https://www.futunn.com/index/{symbol}-US", 1_200_000, "www.futunn.com")[0]
            for symbol in (".DJI", ".SPX", ".IXIC")
        }}
        source_at = session.close_at
    else:
        host = "query1.finance.yahoo.com"
        body["asia"] = {}
        stamps = []
        for symbol in _ASIA_OPEN_SYMBOLS:
            ref, raw = original(f"https://{host}/v8/finance/chart/{symbol}?range=1d&interval=1d", 80_000, host)
            body["asia"][symbol] = ref
            stamps.append(datetime.fromtimestamp(json.loads(raw)["chart"]["result"][0]["meta"]["regularMarketTime"], ZONE))
        source_at = max(stamps)
    observed = _observed_at(day, clock)
    raw = _member(role, day, body, observed, source_at.isoformat())
    _verify_timed_context(root, day, role, json.loads(raw), _h(raw), scheduled, aware_timestamp(observed), calendar)
    return stage_sources(home, day, {role: raw})


def _resolve_timed_context(home: Path, role: str, scheduled: datetime, cutoff: datetime, *, calendar: SessionCalendar,
                           expected: str | None) -> tuple[str, dict | None] | None:
    day = scheduled.date().isoformat()
    require_capture_home(home, day, roles=frozenset({role}))
    root = home / "data" / "native_inputs" / day / "staged"
    if not root.is_dir():
        return None
    prefix = f"staged:{role}:{day}:"
    if expected is not None:
        reference = expected.removeprefix(prefix).split(":")
        if not expected.startswith(prefix) or len(reference) != 2 or not all(SHA256.fullmatch(x) for x in reference):
            raise ValueError("TIMED_CONTEXT_REFERENCE_UNBOUND")
        pins = [reference[0]]
    else:
        pins = []
        for checked, path in enumerate(root.iterdir(), start=1):
            if checked > 512:
                raise ValueError("TIMED_CONTEXT_INDEX_SEARCH_LIMIT")
            if (path.suffix != ".json" or not SHA256.fullmatch(path.stem) or path.is_symlink()
                    or not path.is_file() or path.stat().st_size > 64 * 1024):
                continue
            try:
                index = json.loads(_read_local(root, path.name, path.stem))
            except (OSError, ValueError):
                continue
            if (isinstance(index, dict) and index.get("schema") == STAGING_SCHEMA
                    and index.get("capture_owner") == CAPTURE_OWNER and isinstance(index.get("sources"), dict)
                    and set(index["sources"]) == {role}):
                pins.append(path.stem)
    if len(pins) > 1:
        raise ValueError("TIMED_CONTEXT_OWNER_INDEX_AMBIGUOUS")
    if not pins:
        return None
    roles = frozenset({role})
    members, evidence = _staged(root, pins[0], day, cutoff, roles)
    if evidence[role]["capture_owner"] != CAPTURE_OWNER:
        raise ValueError("TIMED_CONTEXT_CAPTURE_OWNER_UNBOUND")
    digest = evidence[role]["sha256"]
    reference = f"{prefix}{pins[0]}:{digest}"
    if expected is not None and reference != expected:
        raise ValueError("TIMED_CONTEXT_REFERENCE_UNBOUND")
    packet = json.loads(members[role])
    benchmarks = _verify_timed_context(root, day, role, packet, digest, scheduled, cutoff, calendar)
    evidence = ({"us_close_benchmarks": benchmarks, "source_session": packet["source_session"],
                 "us_close_refs": [reference]} if benchmarks is not None else None)
    return reference, evidence


def timed_context_ref(home: Path, role: str, scheduled: datetime, cutoff: datetime, *, calendar: SessionCalendar,
                      expected: str | None = None) -> str | None:
    """Resolve the exact staged owner packet, or revalidate an already bound ref."""
    resolved = _resolve_timed_context(home, role, scheduled, cutoff, calendar=calendar, expected=expected)
    return resolved[0] if resolved is not None else None


def timed_us_close_evidence(home: Path, scheduled: datetime, cutoff: datetime, *, calendar: SessionCalendar,
                            expected: str) -> dict | None:
    """Project benchmark evidence from an exact, already bound timed US archive."""
    resolved = _resolve_timed_context(home, US_CLOSE_ROLE, scheduled, cutoff, calendar=calendar, expected=expected)
    return resolved[1] if resolved is not None else None


def capture_market_context(day: str, *, home: Path, clock=_now, fetch=_fetch_bytes,
                           calendar: SessionCalendar | None = None) -> dict:
    day = trade_date(day)
    observed = aware_timestamp(_observed_at(day, clock))
    try:
        calendar = calendar if calendar is not None else SessionCalendar.from_runtime()
        a_context = calendar.date_context("A", observed, observation_session=day)
    except CalendarCoverageError as exc:
        raise ValueError(f"MARKET_CONTEXT_WORKBENCH_SOURCE_DATE_UNAVAILABLE:{exc}") from exc
    source_date = a_context.source_session
    publications = NativePublications(home / "data", home / "logs")
    workbench = publications.read(source_date, WORKBENCH_KIND, SLOT)
    if (not workbench or workbench["payload"].get("observation_date") != day
            or not workbench.get("input_sha256")):
        raise ValueError("MARKET_CONTEXT_WORKBENCH_SOURCE_DATE_UNAVAILABLE")

    us_session = calendar.latest_completed("US", observed)
    previous_us = calendar.previous_session("US", us_session.date)
    next_us = calendar.next_session("US", us_session.date)
    us_context = calendar.date_context("US", observed, observation_session=next_us.date)
    root = _staged_root(home, day)
    calendar_name = _write_member(root, calendar.raw, ".json")
    close = us_session.close_at
    calendar_ref = {"path": calendar_name, "sha256": calendar.sha256, "recorded_at": observed.isoformat(),
                    "source_url": US_CALENDAR_URL, "session_close_at": close.isoformat()}
    benchmarks = {}
    for symbol in (".DJI", ".SPX", ".IXIC"):
        url = f"https://www.futunn.com/index/{symbol}-US"
        raw = fetch(url, 1_200_000, allowed={"www.futunn.com"})
        name = _write_member(root, raw, ".json")
        benchmarks[symbol] = {"path": name, "sha256": _h(raw), "recorded_at": _observed_at(day, clock),
                              "source_url": url}
    asia, latest_source = {}, close
    for code in ("^N225", "^KS11", "^KQ11"):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}?" + urlencode({"range": "1d", "interval": "1d"})
        raw = fetch(url, 80_000, allowed={"query1.finance.yahoo.com", "query2.finance.yahoo.com"})
        meta = json.loads(raw)["chart"]["result"][0]["meta"]
        stamp = datetime.fromtimestamp(meta["regularMarketTime"], ZoneInfo(
            {"^N225": "Asia/Tokyo", "^KS11": "Asia/Seoul", "^KQ11": "Asia/Seoul"}[code]))
        if stamp.date().isoformat() != day:
            raise ValueError("MARKET_CONTEXT_ASIA_DATE_UNAVAILABLE")
        name = _write_member(root, raw, ".json")
        asia[code] = {"path": name, "sha256": _h(raw), "recorded_at": _observed_at(day, clock), "source_url": url}
        latest_source = max(latest_source, stamp)
    issuer_rows = []
    for us, hk, issuer_name, published, relation_url, is_pdf in ISSUERS:
        relation = fetch(relation_url, 550_000, allowed=ISSUER_RELATION_HOSTS)
        suffix = ".pdf" if is_pdf else ".html"
        if is_pdf:
            if not relation.startswith(b"%PDF"):
                raise ValueError("MARKET_CONTEXT_ISSUER_RELATION_INVALID")
        elif not re.search(rb"\b" + us.encode() + rb"\b", relation) or hk[1:5].encode() not in relation:
            raise ValueError("MARKET_CONTEXT_ISSUER_RELATION_INVALID")
        relation_name = _write_member(root, relation, suffix)
        quote, encoded = _yahoo_quote(us, previous_us.date, us_session.date, fetch=fetch)
        quote_name = _write_member(root, quote["raw"], ".json")
        closes = encoded["indicators"]["quote"][0]["close"]
        stamped = [(datetime.fromtimestamp(t, US_ZONE).date().isoformat(), value)
                   for t, value in zip(encoded["timestamp"], closes, strict=True)]
        if [session for session, _ in stamped] != [previous_us.date, us_session.date]:
            raise ValueError("MARKET_CONTEXT_ISSUER_QUOTE_DATE_INVALID")
        close_value, previous_value = stamped[-1][1], stamped[-2][1]
        if not all(isinstance(value, (int, float)) and math.isfinite(value) and value > 0
                   for value in (close_value, previous_value)):
            raise ValueError("MARKET_CONTEXT_ISSUER_QUOTE_VALUE_INVALID")
        issuer_rows.append({
            "us_symbol": us, "hk_symbol": hk, "name": issuer_name, "relation_type": "SAME_ISSUER_CROSS_LISTING",
            "relation_source": {"path": relation_name, "sha256": _h(relation), "url": relation_url,
                                "published_date": published},
            "quote_source": {"path": quote_name, "sha256": _h(quote["raw"]), "url": quote["url"],
                             "recorded_at": _observed_at(day, clock)},
            "quote": {"close": close_value, "previous_close": previous_value, "trade_date": us_session.date,
                      "previous_trade_date": stamped[-2][0], "currency": "USD",
                      "change_pct": (close_value / previous_value - 1) * 100},
        })
    observed = _observed_at(day, clock)
    issuers_raw = _canonical({"schema": "v4.native_workbench_us_issuer_observations_input.v1",
                              "session_date": us_session.date, "captured_at": observed, "rows": issuer_rows, **SAFE})
    issuer_name = _write_member(root, issuers_raw, ".json")
    source = {"schema": "v4.native_workbench_market_context_input.v2", "trade_date": day,
              "date_context": {"A": asdict(a_context), "US": asdict(us_context)},
              "source_date": source_date, "workbench_input_sha256": workbench["input_sha256"],
              "asia": asia, "us": {"calendar": calendar_ref, "benchmarks": benchmarks},
              "us_issuer_observations": {"path": issuer_name, "sha256": _h(issuers_raw)},
              "captured_at": observed, "RESEARCH_ONLY": True, **SAFE}
    raw = _canonical(source)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("MARKET_CONTEXT_INPUT_TOO_LARGE")
    payload = _member(CONTEXT_ROLE, day, json.loads(raw), observed, latest_source.astimezone(ZONE).isoformat())
    return {"status": "READY", "roles": [CONTEXT_ROLE], "payloads": {CONTEXT_ROLE: payload},
            "source_date": source_date, "us_session": us_session.date, "issuers": len(issuer_rows)}


def _fetch_hkex(url: str, cap: int) -> bytes:
    return _fetch_bytes(url, cap, allowed={urlsplit(DIRECTORY_HOST).hostname, urlsplit(DOCUMENT_HOST).hostname},
                        headers={"Referer": f"{DOCUMENT_HOST}/homelcititlesearch.html",
                                 "Accept": "application/json,application/pdf,*/*;q=0.1"})


def capture_announcements(day: str, *, home: Path, clock=_now, hkex_capture=capture_hkex) -> dict:
    day = trade_date(day)
    raw, receipt = hkex_capture(day, max_documents=48, clock=clock, fetch=_fetch_hkex)
    value = json.loads(raw)
    if value.get("role") != ANNOUNCEMENTS_ROLE or trade_date(value.get("trade_date")) != day:
        raise ValueError("ANNOUNCEMENTS_SOURCE_BINDING_INVALID")
    return {"status": "STAGED", "roles": [ANNOUNCEMENTS_ROLE], "payloads": {ANNOUNCEMENTS_ROLE: raw},
            "documents": value.get("body_count"), "receipt": {k: receipt.get(k) for k in ("status", "body_count")}}


def workbench_manager_source(cfg, start: datetime, now: datetime, *, require_natural=False) -> tuple[dict, list[str]]:
    """Read the same-date prerequisites from a single immutable publication head."""
    day = start.date().isoformat()
    if now.tzinfo is None or now.date().isoformat() != day or now < start:
        raise ValueError("WORKBENCH_MANAGER_BUILD_OUTSIDE_WINDOW")
    publications = NativePublications(cfg.data_dir, cfg.logs_dir)
    snapshot = publications.manifests.active()
    required = (("hk_history", WORKBENCH_KIND, HK_DAILY_SLOT),
                ("membership", "announcements", "connect-membership"))
    optional = (("market_context", WORKBENCH_KIND, "market-context"),
                ("announcements_exact", "announcements", "exact"),
                ("review_close", "review", "close"))
    refs = {}
    for key, kind, slot in (*required, *optional):
        if snapshot is not None:
            record = publications.read_pinned(snapshot, day, kind, slot)
        elif require_natural:
            continue
        else:
            record = publications.read(day, kind, slot)
        if (record and timestamp(record["observed_at"], day) <= now
                and (not require_natural or record["execution_mode"] == "NATURAL")):
            refs[key + "_publication_id"] = record["publication_id"]
    missing = [key for key, _, _ in required if key + "_publication_id" not in refs]
    return refs, missing


def build_workbench_manager_input(cfg, start: datetime, *, clock=_now, require_natural=False) -> dict:
    day = start.date().isoformat()
    now = clock()
    refs, missing = workbench_manager_source(cfg, start, now, require_natural=require_natural)
    if missing:
        return {"status": "CANNOT_CONFIRM", "reason": "WORKBENCH_MANAGER_REQUIRED_DEPENDENCY_UNAVAILABLE:" + ",".join(missing)}
    source = {"schema": "v4.native_workbench_manager_input.v1", "role": MANAGER_ROLE, "trade_date": day,
              "observed_at": now.isoformat(), "source_timestamp": now.isoformat(),
              "capture_mode": REAL_CAPTURE, "fixture": False, **refs, **SAFE}
    validate_capture_member(source, day, MANAGER_ROLE, now)
    staged = stage_sources(cfg.base_dir, day, {MANAGER_ROLE: _canonical(source)})
    return {"status": "STAGED", "pin": staged["pin"], "roles": [MANAGER_ROLE], **refs}


def _child(home: Path, day: str, window: str, *, runner=subprocess.run) -> dict:
    root = Path(__file__).resolve().parents[2]
    entry = root.parent / "entry_032j.py"
    seal = os.environ.get("V4_RELEASE_MANIFEST_SHA256", "")
    commit = os.environ.get("V4_CANDIDATE_COMMIT_SHA", "")
    if (root.name != "runtime_source" or root.parent != home.parent / "rollout"
            or not SHA256.fullmatch(seal) or not re.fullmatch(r"[0-9a-f]{40}", commit)
            or entry.resolve(strict=True) != entry):
        raise ValueError("SOURCE_CAPTURE_SEALED_ENTRY_REQUIRED")
    environment = {"V4_RELEASE_MANIFEST_SHA256": seal, "V4_CANDIDATE_COMMIT_SHA": commit}
    completed = runner([sys.executable, "-IB", str(entry), "public-source", day, window, str(home)],
                       capture_output=True, text=True, timeout=CHILD_TIMEOUT_SECONDS, env=environment)
    if completed.returncode != 0:
        return {"status": "CANNOT_CONFIRM",
                "reason": f"SOURCE_CAPTURE_EXIT:{completed.returncode}:{completed.stderr.strip()[:120]}"}
    try:
        result = json.loads(completed.stdout)
    except (TypeError, ValueError):
        return {"status": "CANNOT_CONFIRM", "reason": "SOURCE_CAPTURE_OUTPUT_INVALID"}
    return result if isinstance(result, dict) else {"status": "CANNOT_CONFIRM", "reason": "SOURCE_CAPTURE_OUTPUT_INVALID"}


def capture_due_sources(cfg, start: datetime, *, runner=subprocess.run, clock=_now) -> dict | None:
    window = start.strftime("%H%M")
    if window == MANAGER_INPUT_WINDOW:
        try:
            return build_workbench_manager_input(cfg, start, clock=clock)
        except Exception as exc:
            return {"status": "CANNOT_CONFIRM", "reason": _bounded(exc)}
    if window not in SOURCE_WINDOWS:
        return None
    try:
        return _child(cfg.base_dir, start.date().isoformat(), window, runner=runner)
    except Exception as exc:
        return {"status": "CANNOT_CONFIRM", "reason": _bounded(exc)}


def main() -> int:
    if len(sys.argv) != 4:
        print(json.dumps({"status": "CANNOT_CONFIRM", "reason": "SOURCE_CAPTURE_ARGUMENTS_INVALID"}))
        return 2
    day, window, home = trade_date(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    roles = SOURCE_WINDOWS.get(window)
    if roles is None:
        print(json.dumps({"status": "CANNOT_CONFIRM", "reason": "SOURCE_CAPTURE_WINDOW_UNKNOWN"}))
        return 2
    result = {"status": "CANNOT_CONFIRM", "window": window, "sources": {}}
    payloads, errors = {}, {}
    try:
        require_capture_home(home, day, roles=frozenset(roles))
        if HK_DAILY_ROLE in roles:
            try:
                captured = capture_hk_daily(day, home=home)
                payloads.update(captured["payloads"])
                result["sources"][HK_DAILY_ROLE] = {k: captured.get(k) for k in ("status", "captured", "failed")}
            except Exception as exc:
                errors[HK_DAILY_ROLE] = _bounded(exc)
        if MEMBERSHIP_ROLE in roles or MEMBERSHIP_LATE_ROLE in roles:
            role = MEMBERSHIP_ROLE if MEMBERSHIP_ROLE in roles else MEMBERSHIP_LATE_ROLE
            try:
                captured = capture_membership(day, role=role)
                payloads.update(captured["payloads"])
                result["sources"][role] = {"status": captured["status"], "members": captured["members"]}
            except Exception as exc:
                errors[role] = _bounded(exc)
        if CONTEXT_ROLE in roles:
            try:
                captured = capture_market_context(day, home=home)
                payloads.update(captured["payloads"])
                result["sources"][CONTEXT_ROLE] = {"status": captured["status"], "issuers": captured["issuers"]}
            except Exception as exc:
                errors[CONTEXT_ROLE] = _bounded(exc)
        if ANNOUNCEMENTS_ROLE in roles:
            try:
                captured = capture_announcements(day, home=home)
                payloads.update(captured["payloads"])
                result["sources"][ANNOUNCEMENTS_ROLE] = {"status": captured["status"],
                                                         "documents": captured.get("documents")}
            except Exception as exc:
                errors[ANNOUNCEMENTS_ROLE] = _bounded(exc)
        if payloads:
            staged = stage_sources(home, day, payloads)
            result.update(status="STAGED", pin=staged["pin"], roles=staged["roles"])
    except Exception as exc:
        errors["capture"] = _bounded(exc)
    if errors:
        result["errors"] = errors
        if not payloads:
            result["reason"] = next(iter(errors.values()))
    print(json.dumps(result, ensure_ascii=False))
    return 0
