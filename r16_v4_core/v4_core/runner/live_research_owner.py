"""Read exact-date V35 owner publications under their existing file bindings."""
from datetime import date, datetime
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


ZONE = ZoneInfo("Asia/Shanghai")
SAFETY = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
SHA = re.compile(r"[0-9a-f]{64}")
STOCK = re.compile(r"(?:0[0-3]|30|60|68|[48][0-9]|92)[0-9]{4}|HK\.[0-9]{5}")
V35_HOME = Path.home() / "Library/Application Support/com.lexi.v35.local/state"
MARKET_HOME = Path.home() / "Library/Application Support/com.lexi.v4.local/state/data"
RESEARCH_PERIPHERALS = ("external_finance", "ai_news")
_US_0515_SECTOR_PINS = {
    "20261208": ("35c861da1744154c0198c133a7d69f2a7412e0906dc9ea3776c8894c69b59c48",
                 "ac70e0659da85c621327800787cfb68e5cc77da975cf0e419a724977a242f021"),
}
_PERIPHERAL_ROW_FIELDS = (
    "id", "title", "title_zh", "summary", "summary_zh", "published_at", "fetched_at",
    "source_name", "source_tier", "theme_bucket", "theme_label", "translation_source", "translation_status",
)
_PERIPHERAL_URL_FIELDS = ("url", "original_url", "source_url")
_PRIVATE_LINK = re.compile(r"(?i)(auth|token|secret|password|api[_-]?key|sign(?:ature)?|subscription|subscriber)")
_PERIPHERAL_GAP = re.compile(r"[A-Z][A-Z0-9_]{0,127}")


def owner_roots():
    owner = Path(os.environ.get("V4_V35_OWNER_ROOT") or V35_HOME)
    news = Path(os.environ.get("V4_MORNING_NEWS_DATA_ROOT") or
                owner / "workspace/v3_shared_data/.runtime/data")
    return owner / "data", news


def instant(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(ZONE) if parsed.utcoffset() is not None else None


def compact_day(value):
    return date.fromisoformat(value).strftime("%Y%m%d")


def canonical(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_json(root, relative, *, maximum=4 * 1024**2):
    relative = Path(relative)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("OWNER_PATH_ESCAPES_ROOT")
    root = root.resolve(strict=True)
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("OWNER_PATH_ESCAPES_ROOT")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        before = os.fstat(handle.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= maximum:
            raise ValueError("OWNER_FILE_NOT_BOUNDED_REGULAR_FILE")
        data = handle.read(maximum + 1)
        after = os.fstat(handle.fileno())
    if len(data) != before.st_size or before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size:
        raise ValueError("OWNER_FILE_CHANGED_DURING_READ")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("OWNER_JSON_NOT_OBJECT")
    return value, sha256(data).hexdigest()


def safe(value):
    return all(value.get(key) is False for key in SAFETY)


def _public_peripheral_row(row):
    result = {key: row[key] for key in _PERIPHERAL_ROW_FIELDS if isinstance(row.get(key), str)}
    for key in _PERIPHERAL_URL_FIELDS:
        value = row.get(key)
        if not isinstance(value, str):
            continue
        parsed = urlsplit(value)
        if (parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None
                and not _PRIVATE_LINK.search(parsed.query + parsed.fragment)):
            result[key] = value
    gaps = row.get("cannot_confirm")
    if isinstance(gaps, list):
        result["cannot_confirm"] = [gap for gap in gaps if isinstance(gap, str) and _PERIPHERAL_GAP.fullmatch(gap)]
    return {**result, "recommendation_status": "RESEARCH_ONLY"}


def read_research_peripheral(root, day, asof, source, *, sector_snapshot=False):
    """Verify the existing owner's exact-date index, artifact and receipt together."""
    if source not in RESEARCH_PERIPHERALS:
        raise ValueError("OWNER_RESEARCH_PERIPHERAL_SOURCE_INVALID")
    stamp = compact_day(day)
    manifest_path = "research/peripherals/manifest.json"
    path = f"research/peripherals/{stamp}/{source}.json"
    receipt_path = "receipts/" + path
    manifest, manifest_sha = read_json(root, manifest_path)
    if path not in manifest:
        return None
    payload, artifact_sha = read_json(root, path)
    receipt, receipt_sha = read_json(root, receipt_path)
    if sector_snapshot and _US_0515_SECTOR_PINS.get(stamp) != (artifact_sha, receipt_sha):
        return None
    count, raw_count = payload.get("item_count"), payload.get("raw_item_count")
    status, fetched = payload.get("status"), instant(payload.get("fetched_at"))
    gaps = payload.get("cannot_confirm")
    rows = {key: payload.get(key) for key in ("items", "overview", "details")}
    if (payload.get("schema_version") != "v3_5.research_peripheral.v1"
            or receipt.get("schema_version") != "v3_5.research_peripheral_receipt.v1"
            or any(record.get("trade_date") != stamp or record.get("source") != source
                   or record.get("write_policy") != "read_only"
                   or record.get("recommendation_status") != "RESEARCH_ONLY" or not safe(record)
                   for record in (payload, receipt))
            or receipt.get("payload_path") != path
            or receipt.get("payload_sha256") != manifest[path] or manifest[path] != canonical(payload)
            or receipt.get("feed_receipts") != payload.get("feed_receipts")
            or fetched is None or fetched.date().isoformat() != day or fetched > asof
            or type(count) is not int or type(raw_count) is not int or not 0 <= count <= raw_count
            or receipt.get("item_count") != count or status not in {"READY", "READY_EMPTY", "CANNOT_CONFIRM"}
            or (status == "READY" and not count) or (status == "READY_EMPTY" and count)
            or not isinstance(gaps, list) or any(not isinstance(gap, str) for gap in gaps)
            or any(not isinstance(items, list)
                   or any(not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]
                          for row in items) for items in rows.values())):
        raise ValueError("OWNER_RESEARCH_PERIPHERAL_BINDING_UNVERIFIED")
    if source == "external_finance":
        ids = {row["id"] for row in rows["details"]}
        overview_ids = {row["id"] for row in rows["overview"]}
        rows_valid = (not rows["items"] and len(rows["details"]) == len(ids) == count
                      and len(overview_ids) == len(rows["overview"]) and overview_ids <= ids)
    else:
        rows_valid = (not rows["overview"] and not rows["details"]
                      and len(rows["items"]) == len({row["id"] for row in rows["items"]}) == count)
    if not rows_valid:
        raise ValueError("OWNER_RESEARCH_PERIPHERAL_ROWS_UNVERIFIED")
    binding = {
        "artifact": {"path": path, "sha256": artifact_sha},
        "manifest": {"path": manifest_path, "sha256": manifest_sha},
        "receipt": {"path": receipt_path, "sha256": receipt_sha},
        "payload_sha256": manifest[path],
    }
    if sector_snapshot:
        return _us_0515_sector_projection(payload, receipt, binding) if source == "external_finance" else None
    return {
        "status": status, "source": source, "trade_date": stamp, "fetched_at": fetched.isoformat(),
        "item_count": count, "raw_item_count": raw_count, "coverage_status": "CANNOT_CONFIRM",
        "cannot_confirm": [*gaps, "FULL_DAY_PROVIDER_COVERAGE_NOT_VERIFIED"],
        **{key: [_public_peripheral_row(row) for row in items] for key, items in rows.items()},
        "source_binding": binding,
        "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY", "RESEARCH_ONLY": True, **SAFETY,
    }


def _us_0515_sector_projection(payload, receipt, binding):
    snapshot = payload["market_snapshot"]
    captured = instant(snapshot["captured_at"])
    session = snapshot["capture_session_date"]
    target = payload["trade_date"]
    if (snapshot.get("schema_version") != "v3_5.us_market_snapshot.v1"
            or receipt.get("market_snapshot_schema_version") != snapshot["schema_version"]
            or not all(value.get("market_snapshot_status") == snapshot.get("status") == "READY"
                       for value in (payload, receipt))
            or receipt.get("market_snapshot_sha256") != canonical(snapshot)
            or not safe(snapshot) or snapshot.get("RESEARCH_ONLY") is not True
            or payload.get("original_time_capture") is not True or payload.get("capture_origin") != "ORIGINAL_TIME_CAPTURE"
            or snapshot.get("capture_phase") != "POST_CLOSE" or captured is None
            or captured != instant(payload["fetched_at"]) or (captured.hour, captured.minute) != (5, 15)
            or compact_day(session) != session or session >= target
            or captured.astimezone(ZoneInfo("America/New_York")).strftime("%Y%m%d") != session):
        return None
    if not any(capture.get("original_time_capture") is True and capture.get("capture_origin") == "ORIGINAL_TIME_CAPTURE"
               and capture.get("capture_phase") == "POST_CLOSE" and capture.get("us_session_date") == session
               and capture.get("session_timezone") == "America/New_York"
               and instant(capture.get("captured_at")) == captured for capture in payload.get("us_session_captures", [])):
        return None
    board = snapshot["futu_board_snapshot"]["native_board_snapshot"]
    rows = board["rows"]
    if (board.get("schema_version") != "v3_5.futu_us_native_board_snapshot.v2" or not safe(board)
            or board.get("RESEARCH_ONLY") is not True or board.get("market") != "US"
            or board.get("provider") != "Futu OpenD" or board.get("timezone") != "America/New_York"
            or board.get("capture_session_date") != session or board.get("status") != "READY"
            or board.get("requested_board_count") != 24 or board.get("available_board_count") != 24
            or not SHA.fullmatch(board.get("source_response_sha256", ""))
            or len(rows) != 24 or len({row["board_code"] for row in rows}) != 24
            or any(row.get("status") != "READY" or row.get("session_date") != session or not row.get("board_name")
                   or type(row.get("change_pct")) not in (int, float) or not isfinite(row["change_pct"]) for row in rows)):
        return None
    return {"schema_version": "v4.legacy_us_0515_sector_snapshot.v1", "research_date": target,
            "source_date": session, "captured_at": snapshot["captured_at"], "capture_phase": "POST_CLOSE",
            "capture_origin": "ORIGINAL_TIME_CAPTURE", "source_binding": binding, "native_board_snapshot": board,
            "RESEARCH_ONLY": True, **SAFETY}


def read_us_0515_sector_snapshot(day, asof):
    if compact_day(day) not in _US_0515_SECTOR_PINS:
        return None
    return read_research_peripheral(MARKET_HOME, day, asof, "external_finance", sector_snapshot=True)


def approved_us_0515_sector_dates():
    return tuple(date.fromisoformat(stamp).isoformat() for stamp in sorted(_US_0515_SECTOR_PINS, reverse=True))


def _hourly_entries(root, day, asof):
    stamp = compact_day(day)
    manifest, index_sha = read_json(root, "manifest.json")
    prefix = f"research/hourly/live/{stamp}/"
    slots = []
    for path in manifest:
        if path.startswith(prefix):
            match = re.fullmatch(r"((?:[01][0-9]|2[0-3])[0-5][0-9])\.json", path[len(prefix):])
            if match and (day < asof.date().isoformat() or match[1] <= asof.strftime("%H%M")):
                slots.append((match[1], path))
    return manifest, index_sha, sorted(slots)


def _read_bound_hourly(root, day, asof, manifest, index_sha, slot, path):
    stamp = compact_day(day)
    payload, payload_sha = read_json(root, path)
    receipt_path = "receipts/" + path
    receipt, receipt_sha = read_json(root, receipt_path)
    observed = instant(payload.get("source_generated_at"))
    articles, stocks = payload.get("articles"), payload.get("stock_pool")
    if (manifest[path] != payload_sha or payload.get("schema_version") != "v3_5.research_archive.v1"
            or receipt.get("schema_version") != "v3_5.hourly_research_receipt.v1"
            or payload.get("archive_date") != stamp or receipt.get("archive_date") != stamp
            or receipt.get("mode") != "LIVE" or receipt.get("slot") != slot
            or receipt.get("payload_path") != path or receipt.get("payload_sha256") != payload_sha
            or not SHA.fullmatch(str(payload.get("source_input_sha256", "")))
            or payload.get("source_input_sha256") != receipt.get("source_input_sha256")
            or not safe(payload) or not safe(receipt) or payload.get("status") not in {"READY", "READY_EMPTY"}
            or observed is None or observed.date().isoformat() != day or observed > asof
            or not isinstance(articles, list) or not isinstance(stocks, list)
            or len(articles) != payload.get("article_count") or len(articles) != receipt.get("article_count")
            or len(stocks) != payload.get("stock_pool_count") or len(stocks) != receipt.get("stock_pool_count")
            or not all(isinstance(row, dict) and row.get("archive_date") == stamp for row in articles + stocks)):
        raise ValueError("OWNER_HOURLY_BINDING_UNVERIFIED")
    return payload, {
        "status": "VERIFIED", "slot": slot, "observed_at": observed.isoformat(),
        "payload_path": path, "payload_sha256": payload_sha,
        "receipt_path": receipt_path, "receipt_sha256": receipt_sha,
        "manifest_path": "manifest.json", "manifest_sha256": index_sha,
        "artifact": {"path": path, "sha256": payload_sha},
        "receipt": {"path": receipt_path, "sha256": receipt_sha},
        "manifest": {"path": "manifest.json", "sha256": index_sha},
    }


def read_hourly(root, day, asof):
    manifest, index_sha, slots = _hourly_entries(root, day, asof)
    if not slots:
        return None
    return _read_bound_hourly(root, day, asof, manifest, index_sha, *slots[-1])


def read_hourly_publication(root, day, asof):
    """Bind the newest source and verify every disclosed same-day hour slot."""
    manifest, index_sha, slots = _hourly_entries(root, day, asof)
    if not slots:
        return None
    payload, source = _read_bound_hourly(root, day, asof, manifest, index_sha, *slots[-1])
    valid, gaps = [source], []
    for entry in slots[:-1]:
        try:
            _, binding = _read_bound_hourly(root, day, asof, manifest, index_sha, *entry)
        except (OSError, ValueError, TypeError, KeyError):
            gaps.append(f"OWNER_HOURLY_SLOT_BINDING_UNVERIFIED:{entry[0]}")
        else:
            valid.append(binding)
    return payload, source, sorted(valid, key=lambda entry: entry["slot"]), gaps


def read_daily_archive_binding(root, day):
    """Recognize an independently published exact-date full-day archive.

    Returning its identity and summaries never elevates hourly rows to daily authority.
    """
    stamp = compact_day(day)
    path = f"research/day/archives/{stamp}.json"
    index, _ = read_json(root, "manifest.json")
    if path not in index:
        return None
    payload, _ = read_json(root, path, maximum=16 * 1024**2)
    receipt, receipt_sha = read_json(root, "receipts/" + path)
    schema = "v3_5.research_day_product.v1"
    digest = canonical(payload)
    slots = [f"{hour:02d}00" for hour in range(10, 18)]
    coverage = payload.get("coverage", {})
    if (index[path] != digest or payload.get("schema_version") != schema or payload.get("contract_id") != schema
            or payload.get("workflow_name") != "V4_DAILY_RESEARCH_AUTHORITY_V1"
            or payload.get("pass_signal") != "V4_DAILY_RESEARCH_AUTHORITY_PASS_V1"
            or payload.get("date_mode") != "EXACT" or payload.get("timezone") != "Asia/Shanghai"
            or payload.get("archive_date") != stamp or payload.get("status") != "READY"
            or payload.get("authoritative") is not True or payload.get("RESEARCH_ONLY") is not True
            or payload.get("write_policy") != "read_only" or payload.get("recommendation_status") != "RESEARCH_ONLY"
            or payload.get("expected_slots") != slots or coverage.get("complete") is not True
            or coverage.get("ready_slots") != len(slots) or coverage.get("missing_slots") != []
            or not isinstance(payload.get("counts"), dict) or not safe(payload)
            or receipt != {
                "schema_version": "v3_5.research_day_product_receipt.v1", "contract_id": schema,
                "archive_date": stamp, "payload_path": path, "payload_sha256": digest,
                "source_slots": slots, "counts": payload["counts"], "status": "READY", "authoritative": True,
                **SAFETY,
            }):
        raise ValueError("OWNER_DAILY_ARCHIVE_BINDING_UNVERIFIED")
    return {
        "trade_date": day, "market": "ALL", "lane": "RESEARCH_DAILY_ARCHIVE",
        "producer": payload["workflow_name"], "run_id": receipt_sha, "input_sha256": digest,
        "cutoff_at": None, "execution_mode": "READ_ONLY_ARCHIVE", "gap_reasons": [],
        "status": "READY", "authoritative": True, "payload_sha256": digest,
        "source_path": path, "counts": payload["counts"],
    }


def read_morning_news(root, day, *, asof=None):
    stamp = compact_day(day)
    pointer, _ = read_json(root, "morning_news/latest.json")
    if pointer.get("schema_version") != "v3_shared_data.morning_news_latest.v1":
        raise ValueError("OWNER_MORNING_NEWS_POINTER_INVALID")
    entry = pointer["entries"].get(stamp)
    if entry is None:
        return None
    run = entry["run_id"]
    if not re.fullmatch(rf"{stamp}-morning-news-[0-9a-f]{{12}}", run):
        raise ValueError("OWNER_MORNING_NEWS_RUN_INVALID")
    prefix = f"morning_news/runs/{stamp}/{run}"
    paths = {kind: f"{prefix}/{kind}.json" for kind in ("payload", "manifest", "receipt")}
    if any(entry.get(f"{kind}_relative") != path for kind, path in paths.items()):
        raise ValueError("OWNER_MORNING_NEWS_REFERENCE_MISMATCH")
    payload, payload_file_sha = read_json(root, paths["payload"])
    manifest, manifest_file_sha = read_json(root, paths["manifest"])
    receipt, receipt_file_sha = read_json(root, paths["receipt"])
    payload_sha = canonical(payload)
    articles = payload.get("articles")
    if (payload.get("schema_version") != "v3_shared_data.morning_news.v1"
            or payload.get("source_role") != "JIUYANGONGSHE_MORNING_NEWS"
            or any(value.get("trade_date") != stamp for value in (entry, payload, manifest, receipt))
            or any(value.get("payload_sha256") != payload_sha for value in (entry, manifest, receipt))
            or manifest.get("run_id") != run or receipt.get("run_id") != run
            or receipt.get("manifest_sha256") != canonical(manifest)
            or not all(safe(value) for value in (payload, manifest, receipt))
            or not isinstance(articles, list) or not all(isinstance(row, dict) for row in articles)
            or any(value.get("article_count") != len(articles) for value in (payload, manifest, receipt))):
        raise ValueError("OWNER_MORNING_NEWS_BINDING_UNVERIFIED")
    refs = {kind: {"path": paths[key], "sha256": digest} for kind, key, digest in (
        ("artifact", "payload", payload_file_sha),
        ("manifest", "manifest", manifest_file_sha), ("receipt", "receipt", receipt_file_sha),
    )}
    if asof is not None:
        articles = [row for row in articles if (captured := instant(row.get("fetched_at"))) and captured <= asof]
    return {**payload, "articles": articles, "article_count": len(articles), "source_binding": refs}


def owner_read(reader, *args, **kwargs):
    try:
        return reader(*args, **kwargs)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def live_dates(*, now=None):
    root, _ = owner_roots()
    loaded = owner_read(read_json, root, "manifest.json")
    if not loaded:
        return set()
    today = (now or datetime.now(ZONE)).strftime("%Y%m%d")
    return {match[1] for path, digest in loaded[0].items()
            if (match := re.fullmatch(r"research/hourly/live/([0-9]{8})/[0-9]{4}\.json", path))
            and match[1] <= today and SHA.fullmatch(str(digest))}


def read_live_lane(day, mode, *, roots=None, asof=None):
    root, news_root = roots or owner_roots()
    hourly = owner_read(read_hourly, root, day, asof or datetime.now(ZONE))
    if hourly is None:
        return None
    payload, binding = hourly
    news = owner_read(read_morning_news, news_root, day)
    pool, quarantined = [], []
    for row in payload["stock_pool"]:
        (pool if STOCK.fullmatch(str(row.get("stock_code", ""))) else quarantined).append(row)
    timeline = [{**row, "evidence_id": row["article_id"], "event_id": row["article_id"],
                 "event_time": row.get("published_at")} for row in payload["articles"] if isinstance(row.get("article_id"), str)]
    return {
        "schema_version": "v3_5.research_lane.v1", "status": "LIVE_HOURLY", "lane_status": "LIVE_HOURLY",
        "daily_archive_status": "NOT_MATERIALIZED", "research_date": compact_day(day), "endpoint_mode": mode,
        "stock_research_daily": pool, "stock_research_timeline": timeline, "research_pool_bridge": pool,
        "stock_pool_original_count": len(payload["stock_pool"]), "stock_pool_quarantined": quarantined,
        "quarantined_row_count": len(quarantined), "source_binding": binding,
        "morning_news": news or {"status": "CANNOT_CONFIRM", "articles": [], "article_count": 0},
        "hourly_research": {"status": "LIVE_HOURLY", "latest_slot": binding["slot"], "source_binding": binding},
        "research_quality_summary": {"source_counts": payload.get("source_counts", {})},
        "cannot_confirm": payload.get("cannot_confirm", []), "write_policy": "read_only",
        "recommendation_status": "RESEARCH_ONLY", "RESEARCH_ONLY": True, **SAFETY,
    }


def read_us_captures(root, day, asof):
    stamp = compact_day(day)
    manifest, manifest_sha = read_json(root, "manifest.json")
    path = f"research/peripherals/{stamp}/external_finance.json"
    if path not in manifest:
        return None
    payload, digest = read_json(root, path)
    receipt_path = "receipts/" + path
    receipt, receipt_sha = read_json(root, receipt_path)
    source = instant(payload.get("fetched_at"))
    snapshot = payload.get("market_snapshot")
    if (manifest[path] != canonical(payload) or receipt.get("payload_sha256") != manifest[path]
            or receipt.get("payload_path") != path or not all(safe(value) for value in (payload, receipt))
            or any(value.get("trade_date") != stamp or value.get("source") != "external_finance" for value in (payload, receipt))
            or source is None or source > asof or source.date().isoformat() != day
            or not isinstance(snapshot, dict) or receipt.get("market_snapshot_sha256") != canonical(snapshot)):
        return None
    ready = []
    for capture in payload.get("us_session_captures", []):
        if not isinstance(capture, dict):
            continue
        available = instant(capture.get("available_at") or capture.get("fetched_at"))
        session = str(capture.get("us_session_date", "")).replace("-", "")
        if (re.fullmatch(r"[0-9]{8}", session) and session < stamp
                and capture.get("original_time_capture") is True
                and capture.get("capture_origin") == "ORIGINAL_TIME_CAPTURE"
                and available is not None and available <= asof):
            ready.append((session, available))
    if not ready:
        return None
    session, available = max(ready)
    return len(ready), {
        "path": path, "sha256": digest, "market_session_date": session, "available_at": available.isoformat(),
        "manifest_sha256": manifest_sha, "receipt": {"path": receipt_path, "sha256": receipt_sha},
    }


def preopen_sources(day, asof, *, roots=None, market_root=None):
    owner, news_root = roots or owner_roots()
    market = Path(market_root or os.environ.get("V4_MARKET_OWNER_DATA_ROOT") or MARKET_HOME)
    hourly = owner_read(read_hourly, owner, day, asof)
    news = owner_read(read_morning_news, news_root, day, asof=asof)
    us = owner_read(read_us_captures, market, day, asof)
    records, bind = hourly if hourly else ({}, {})
    articles = records.get("articles", [])
    announcements = sum(row.get("source_type") in {"announcement", "announcements"} for row in articles)
    news_count = len(news["articles"]) if news else 0
    states = {
        "materials": "READY" if articles else "CANNOT_CONFIRM",
        "announcements": "READY" if announcements else "CANNOT_CONFIRM",
        "morning_news": "READY" if news_count else "CANNOT_CONFIRM",
        "us_market": "READY" if us else "CANNOT_CONFIRM",
    }
    refs = {}
    if bind:
        refs["materials"] = bind["artifact"]
        if announcements:
            refs["announcements"] = bind["artifact"]
    if news_count:
        refs["morning_news"] = news["source_binding"]["artifact"]
    if us:
        refs["us_market"] = us[1]
    return {
        "cutoff_at": asof.isoformat(), "materials_count": len(articles), "announcements_count": announcements,
        "morning_news_count": news_count, "us_market_count": us[0] if us else 0,
        "source_states": states, "source_identities": refs,
    }
