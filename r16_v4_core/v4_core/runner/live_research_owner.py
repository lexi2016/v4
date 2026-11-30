"""Read exact-date V35 owner publications under their existing file bindings."""
from datetime import date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo


ZONE = ZoneInfo("Asia/Shanghai")
SAFETY = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
SHA = re.compile(r"[0-9a-f]{64}")
STOCK = re.compile(r"(?:0[0-3]|30|60|68|[48][0-9]|92)[0-9]{4}|HK\.[0-9]{5}")
V35_HOME = Path.home() / "Library/Application Support/com.lexi.v35.local/state"
MARKET_HOME = Path.home() / "Library/Application Support/com.lexi.v4.local/state/data"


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


def read_hourly(root, day, asof):
    stamp = compact_day(day)
    manifest, index_sha = read_json(root, "manifest.json")
    prefix = f"research/hourly/live/{stamp}/"
    slots = []
    for path in manifest:
        if path.startswith(prefix):
            match = re.fullmatch(r"((?:[01][0-9]|2[0-3])[0-5][0-9])\.json", path[len(prefix):])
            if match and (day < asof.date().isoformat() or match[1] <= asof.strftime("%H%M")):
                slots.append((match[1], path))
    if not slots:
        return None
    slot, path = max(slots)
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
