"""ops.materialize_research_peripherals: finance_payload (review candidate, not deployment)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
from threading import Event
from time import monotonic
from urllib.error import HTTPError, URLError
from xml.etree.ElementTree import ParseError

from ._namespace import read_global as _v4_global

_FEED_CONCURRENCY = 3
_FEED_SOCKET_TIMEOUT_SECONDS = 2
_FEED_ROUND_SECONDS = 7.5
_CIRCUIT_TRIPPED = "HTTP_503_CIRCUIT_TRIPPED"
_CIRCUIT_OPEN = "HTTP_503_CIRCUIT_OPEN"
_ROUND_DEADLINE = "FINANCE_FEED_ROUND_DEADLINE"
_RETRYABLE_FEED_GAPS = frozenset({_CIRCUIT_TRIPPED, _CIRCUIT_OPEN, _ROUND_DEADLINE})


def has_retryable_finance_gap(payload):
    """Detect only the transient feed receipts defined by the bounded round."""
    return any(row.get("error") in _RETRYABLE_FEED_GAPS for row in payload.get("feed_receipts", []))


def _fetch_external_feeds(scope, fetcher, jobs, timeout, transport):
    """Return one result per subscription in input order, including skipped feeds."""
    if not jobs:
        return []
    deadline = monotonic() + _FEED_ROUND_SECONDS
    unavailable = Event()
    transport_error = _v4_global(scope, "TransportError")
    normal_fetch = fetcher is _v4_global(scope, "fetch_url")

    def fetch(url):
        # All URLs come from the same fixed Google RSS origin. An explicit
        # upstream 503 stops queued requests for this round only. Timeouts and
        # malformed documents do not open the circuit.
        if unavailable.is_set():
            return None, {}, _CIRCUIT_OPEN
        remaining = deadline - monotonic()
        if remaining < 0.1:
            return None, {}, _ROUND_DEADLINE
        cap = min(float(timeout), _FEED_SOCKET_TIMEOUT_SECONDS, remaining)
        try:
            # urllib opener state is local to a worker. Explicit injected
            # transports retain their test/application seam.
            worker_transport = transport
            if normal_fetch and worker_transport is None:
                worker_transport = _v4_global(scope, "ProxyAwareHTTPTransport")()
            body, receipt = _v4_global(scope, "_fetch_feed")(
                fetcher, url, cap, transport=worker_transport,
            )
        except transport_error as error:
            receipt = error.receipt
            if receipt.get("http_status") == 503:
                unavailable.set()
                return None, receipt, _CIRCUIT_TRIPPED
            return None, receipt, receipt.get("error") or type(error).__name__
        except HTTPError as error:
            status = error.code
            error.close()
            if status == 503:
                unavailable.set()
                return None, {"http_status": status}, _CIRCUIT_TRIPPED
            return None, {"http_status": status}, f"HTTP_STATUS_{status}"
        except (URLError, TimeoutError, OSError, ValueError) as error:
            return None, {}, f"{type(error).__name__}:{str(error)[:240]}"
        if receipt.get("http_status") == 503:
            unavailable.set()
            return None, receipt, _CIRCUIT_TRIPPED
        return body, receipt, None

    executor = ThreadPoolExecutor(max_workers=min(_FEED_CONCURRENCY, len(jobs)))
    try:
        futures = [executor.submit(fetch, url) for _, url in jobs]
        done, _ = wait(futures, timeout=max(0.0, deadline - monotonic()))
        return [
            future.result()
            if future in done
            else (None, {}, _ROUND_DEADLINE)
            for future in futures
        ]
    finally:
        # The owning scheduler process bounds the child as well. In-flight
        # sockets keep their own short timeout; a pending job is cancelable.
        executor.shutdown(wait=False, cancel_futures=True)


def _overview_from_details_body(_v4_scope, /, details):
    overview: list[dict[str, Any]] = []
    seen_theme: set[str] = _v4_global(_v4_scope, 'set')()
    for row in details:
        theme = _v4_global(_v4_scope, 'str')(row.get("theme_bucket") or "")
        if theme and theme in seen_theme and _v4_global(_v4_scope, 'len')(overview) >= 8:
            continue
        if theme:
            seen_theme.add(theme)
        overview.append(
            {
                "id": row.get("id"),
                "title": row.get("title"),
                "title_zh": row.get("title_zh"),
                "summary": row.get("summary"),
                "summary_zh": row.get("summary_zh"),
                "source_name": row.get("source_name"),
                "source_url": row.get("source_url"),
                "url": row.get("url"),
                "original_url": row.get("original_url"),
                "fetched_at": row.get("fetched_at"),
                "published_at": row.get("published_at"),
                "source_tier": row.get("source_tier"),
                "theme_bucket": row.get("theme_bucket"),
                "cannot_confirm": _v4_global(_v4_scope, 'list')(row.get("cannot_confirm") or []),
                "translation_status": row.get("translation_status"),
                "translation_source": row.get("translation_source"),
                "recommendation_status": "RESEARCH_ONLY",
            }
        )
        if _v4_global(_v4_scope, 'len')(overview) >= 12:
            break
    return overview


def __base_payload_body(_v4_scope, /, *, trade_date, source, status, source_url, fetched_at, raw_item_count, item_count, overview, details, items, cannot_confirm, feed_receipts):
    payload = {
        "schema_version": "v3_5.research_peripheral.v1",
        "trade_date": _v4_global(_v4_scope, '_date')(trade_date),
        "source": source,
        "status": status,
        "source_url": source_url,
        "fetched_at": fetched_at,
        "raw_item_count": _v4_global(_v4_scope, 'int')(raw_item_count),
        "item_count": _v4_global(_v4_scope, 'int')(item_count),
        "overview": overview,
        "details": details,
        "items": items,
        "cannot_confirm": _v4_global(_v4_scope, 'sorted')(_v4_global(_v4_scope, 'set')(_v4_global(_v4_scope, 'str')(item) for item in cannot_confirm if _v4_global(_v4_scope, 'str')(item))),
        "write_policy": "read_only",
        "recommendation_status": "RESEARCH_ONLY",
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    if feed_receipts is not None:
        payload["feed_receipts"] = [_v4_global(_v4_scope, 'dict')(receipt) for receipt in feed_receipts]
    return payload


def _build_external_finance_payload_body(_v4_scope, /, trade_date, *, fetched_at, fetch_rss, subscriptions, lookback_days, limit_per_feed, max_items, timeout, translate_text, resolve_original_url, transport):
    selected_date = _v4_global(_v4_scope, '_date')(trade_date)
    fetched_dt = _v4_global(_v4_scope, '_coerce_datetime')(fetched_at)
    fetched_iso = _v4_global(_v4_scope, 'isoformat_utc')(fetched_dt)
    fetcher = fetch_rss or _v4_global(_v4_scope, 'fetch_url')
    rows: list[dict[str, Any]] = []
    cannot_confirm: list[str] = ["GOOGLE_NEWS_RSS_DISCOVERY_ONLY"]
    feed_receipts: list[dict[str, Any]] = []
    fetch_failures = 0
    jobs = []
    for subscription in subscriptions:
        normalized = {_v4_global(_v4_scope, 'str')(key): _v4_global(_v4_scope, 'str')(value) for key, value in subscription.items()}
        feed_url = _v4_global(_v4_scope, 'google_rss_url')(normalized["query"], lookback_days)
        jobs.append((normalized, feed_url))
    outcomes = _fetch_external_feeds(_v4_scope, fetcher, jobs, timeout, transport)
    for (subscription, feed_url), (raw_xml, receipt, error) in zip(jobs, outcomes, strict=True):
        if error is None:
            try:
                rows.extend(
                    _v4_global(_v4_scope, 'parse_rss_items')(
                        raw_xml,
                        subscription_id=subscription["id"],
                        theme_bucket=subscription.get("theme_bucket", subscription["id"]),
                        fetched_at=fetched_dt,
                        source_url=feed_url,
                        limit=limit_per_feed,
                    )
                )
            except (ParseError, ValueError) as parse_error:
                error = f"{type(parse_error).__name__}:{str(parse_error)[:240]}"
        feed_receipts.append(
            _v4_global(_v4_scope, '_feed_receipt')(subscription["id"], feed_url, receipt, error=error)
        )
        if error is not None:
            fetch_failures += 1
            cannot_confirm.append(f"EXTERNAL_FINANCE_FETCH_FAILED:{subscription['id']}")
    admission_rejections: list[str] = []
    details = _v4_global(_v4_scope, 'dedupe_and_rank')(
        rows,
        max_items=max_items,
        fetched_at=fetched_dt,
        lookback_days=lookback_days,
        rejected_reasons=admission_rejections,
    )
    if resolve_original_url is not None:
        details = _v4_global(_v4_scope, '_resolve_original_rows')(
            details,
            resolver=resolve_original_url,
            timeout=timeout,
        )
        if _v4_global(_v4_scope, 'any')(
            row.get("original_url_status") != "VERIFIED_PUBLISHER_URL"
            for row in details
        ):
            cannot_confirm.append("ORIGINAL_URL_INCOMPLETE")
        details, resolved_rejections = _v4_global(_v4_scope, '_admit_external_rows')(
            details,
            fetched_at=fetched_dt,
            lookback_days=lookback_days,
        )
        admission_rejections.extend(resolved_rejections)
    cannot_confirm.extend(admission_rejections)
    translation_incomplete = False
    if translate_text is not None:
        details = _v4_global(_v4_scope, '_translate_rows')(
            details,
            translate_text=translate_text,
            timeout=timeout,
        )
        translation_incomplete = _v4_global(_v4_scope, 'any')(
            row.get("translation_status") == "CANNOT_CONFIRM" for row in details
        )
        if translation_incomplete:
            cannot_confirm.append("ZH_TRANSLATION_INCOMPLETE")
    status = (
        "CANNOT_CONFIRM"
        if details and translation_incomplete
        else "READY"
        if details
        else "CANNOT_CONFIRM"
        if fetch_failures or admission_rejections
        else "READY_EMPTY"
    )
    return _v4_global(_v4_scope, '_base_payload')(
        trade_date=selected_date,
        source="external_finance",
        status=status,
        source_url=_v4_global(_v4_scope, 'GOOGLE_NEWS_RSS'),
        fetched_at=fetched_iso,
        raw_item_count=_v4_global(_v4_scope, 'len')(rows),
        item_count=_v4_global(_v4_scope, 'len')(details),
        overview=_v4_global(_v4_scope, 'overview_from_details')(details),
        details=details,
        items=[],
        cannot_confirm=cannot_confirm,
        feed_receipts=feed_receipts,
    )
