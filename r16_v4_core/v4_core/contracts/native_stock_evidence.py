"""Native exact stock supplemental evidence and artifact identities."""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, time
from hashlib import sha256
import json
import math
import re

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SHA256, safe_record, timestamp

ASSET_SCHEMA = "v4.native_stock_asset.v1"
POSITION_SCHEMA = "v4.zero_to_history_high.v1"
ASSET_SCOPES = frozenset({"single-research", "skill-r2", "v192"})
_ASSET_LIMIT = 2 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9._-]{1,100}\Z")
_MEDIA = frozenset({"image/png", "image/jpeg", "application/pdf", "application/json", "text/plain"})


def _identifier(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _digest(value: object) -> bool:
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def _bound(evidence: dict, day: str, symbol: str, observed: datetime) -> None:
    if (trade_date(evidence.get("trade_date")) != day or evidence.get("symbol") != symbol
            or not safe_record(evidence) or timestamp(evidence.get("observed_at"), day) > observed):
        raise ValueError("STOCK_EVIDENCE_IDENTITY_INVALID")


def _validate_media(raw: bytes, media: str) -> None:
    if media == "image/png" and not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("STOCK_ASSET_MEDIA_INVALID")
    if media == "image/jpeg" and not (raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9")):
        raise ValueError("STOCK_ASSET_MEDIA_INVALID")
    if media == "application/pdf" and not raw.startswith(b"%PDF-"):
        raise ValueError("STOCK_ASSET_MEDIA_INVALID")
    if media == "application/json":
        json.loads(raw)
    if media == "text/plain":
        raw.decode("utf-8")


def validate_asset(asset: dict, day: str, symbol: str, observed: datetime) -> bytes:
    if not isinstance(asset, dict) or asset.get("schema") != ASSET_SCHEMA:
        raise ValueError("STOCK_ASSET_SCHEMA_INVALID")
    _bound(asset, day, symbol, observed)
    scope, panel, model = asset.get("scope"), asset.get("panel_revision"), asset.get("model_sha256")
    if (scope not in ASSET_SCOPES or not _identifier(asset.get("kind")) or not _identifier(asset.get("revision"))
            or (not _identifier(panel) if scope == "single-research" else panel is not None)
            or (not _digest(model) if scope == "v192" else model is not None)
            or not _digest(asset.get("sha256")) or not _digest(asset.get("source_sha256"))):
        raise ValueError("STOCK_ASSET_SELECTOR_INVALID")
    media, encoded = asset.get("media_type"), asset.get("content_base64")
    if (media not in _MEDIA or not isinstance(encoded, str) or not encoded
            or len(encoded) > ((_ASSET_LIMIT + 2) // 3) * 4):
        raise ValueError("STOCK_ASSET_CONTENT_INVALID")
    try:
        raw = base64.b64decode(encoded, validate=True)
        if (not raw or len(raw) > _ASSET_LIMIT or sha256(raw).hexdigest() != asset["sha256"]
                or type(asset.get("bytes")) is not int or asset["bytes"] != len(raw)):
            raise ValueError("STOCK_ASSET_DIGEST_INVALID")
        _validate_media(raw, media)
    except (binascii.Error, UnicodeError) as exc:
        raise ValueError("STOCK_ASSET_CONTENT_INVALID") from exc
    return raw


def validate_position(position: dict, day: str, symbol: str, observed: datetime) -> None:
    if not isinstance(position, dict) or position.get("schema") != POSITION_SCHEMA:
        raise ValueError("STOCK_POSITION_SCHEMA_INVALID")
    _bound(position, day, symbol, observed)
    if (trade_date(position.get("asof")) != day or not _digest(position.get("source_history_sha256"))
            or position.get("coverage") != "THROUGH_ASOF_ALL_AVAILABLE"
            or trade_date(position.get("history_start")) > day):
        raise ValueError("STOCK_POSITION_HISTORY_BINDING_INVALID")
    close, top, value = (position.get(key) for key in ("close", "historical_high", "position_pct"))
    if any(type(amount) not in (int, float) or not math.isfinite(amount) for amount in (close, top, value)):
        raise ValueError("STOCK_POSITION_VALUE_INVALID")
    if not (0 < close <= top and 0 < value <= 100 and math.isclose(value, close / top * 100, rel_tol=1e-8, abs_tol=1e-6)):
        raise ValueError("STOCK_POSITION_ARITHMETIC_INVALID")


def native_stock_evidence(row: dict, day: str, symbol: str, observed: datetime) -> tuple[list, dict | None]:
    assets = row.get("assets", [])
    if not isinstance(assets, list) or len(assets) > 24:
        raise ValueError("STOCK_ASSET_LIST_INVALID")
    seen = set()
    for asset in assets:
        validate_asset(asset, day, symbol, observed)
        key = tuple(asset.get(field) for field in ("scope", "kind", "revision", "panel_revision", "model_sha256"))
        if key in seen:
            raise ValueError("STOCK_ASSET_SELECTOR_AMBIGUOUS")
        seen.add(key)
    position = row.get("zero_to_history_high")
    if position is not None:
        validate_position(position, day, symbol, observed)
    return assets, position


def post_close_quote(row: dict, day: str, observed: datetime) -> dict | None:
    if row.get("evidence_scope") != "POST_CLOSE_QUOTE_OBSERVATION":
        return None
    retrieved = timestamp(row.get("quote_retrieved_at"), day)
    source = timestamp(row.get("source_observed_at"), day)
    raw = row.get("quote_update_time")
    actual = row.get("last_price")
    cutoff = {"A": time(15, 0), "HK": time(16, 10)}.get(row.get("market"))
    if (cutoff is None or retrieved.time() < cutoff or row.get("source") != "FUTU_OPEND_GET_MARKET_SNAPSHOT"
            or not isinstance(raw, str) or raw != source.strftime("%Y-%m-%d %H:%M:%S")
            or not source <= retrieved <= observed or type(actual) not in (int, float)
            or not math.isfinite(actual) or actual <= 0):
        raise ValueError("STOCK_POST_CLOSE_QUOTE_BINDING_INVALID")
    return {"source": row["source"], "scope": "POST_CLOSE_QUOTE_OBSERVATION", "last_price": actual,
            "source_observed_at": row["source_observed_at"], "quote_retrieved_at": row["quote_retrieved_at"],
            "quote_update_time": raw, "historical_pit_verified": False}
