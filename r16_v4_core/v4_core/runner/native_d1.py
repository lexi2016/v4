"""Build isolated D-1 products from original, exact-session source-role evidence."""

from base64 import b64decode, b64encode
from csv import DictReader, Error as CSVError
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import StringIO
from pathlib import Path, PurePosixPath
import json
import math
import re
from stat import S_ISREG

from v4_core.contracts.a_share_instruments import a_share_instrument_rejection
from v4_core.contracts.publication import trade_date
from v4_core.contracts.session_calendar import (
    CalendarCoverageError, SESSION_SEARCH_DAYS, SessionCalendar,
)
from v4_core.contracts.workflows import HOURLY_RESEARCH_SLOTS, SAFE, SHA256, ZONE, aware_timestamp, safe_record
from v4_core.runner.cache_lanes import STAGE7_POOL, STAGE7_ROLE
from v4_core.runner.evidence import EvidenceError, FileEvidence, symbol
from v4_core.runner.state import file_identity

HOURLY_RESEARCH_POOL = "a_share_research_recommendation_pool"
HOURLY_RESEARCH_ROLE = "VERIFIED_HOURLY_RESEARCH"
_HOURLY_RESEARCH_ROOT = (Path.home() / "Library/Application Support/com.lexi.v35.local/state/data/preselection_pools")
_HOURLY_RESEARCH_ARTICLE_ID = re.compile(r"[A-Za-z0-9._:-]+")
_HOURLY_RESEARCH_WIRE = (
    ("artifact_json_b64", "source_sha256", 4 * 1024**2),
    ("receipt_json_b64", "receipt_sha256", 8192),
    ("manifest_json_b64", "manifest_sha256", 65536),
)
# Exact original publication and physically observed availability for this
# bounded replay. Neither staged bytes nor their sender chooses these pins.
_HOURLY_RESEARCH_SEALS = {
    ("2026-12-03", "2026-12-04"): {
        "source_sha256": "583df08310fc37fcfb8ba5227bb233f09e52a6c8d8c9a6bd5cc37f50e965acbd",
        "receipt_sha256": "d787b1fb5a2f1244e7b59c459b83415aa64cc11b99fa7600283908c797d0f0f5",
        "manifest_sha256": "5a9bceed3b7bee29477f13f80b0b364ef7e9bc37ac9a2eb59674155c78704b3c",
        "hourly_source_sha256": "d33bc3aebcf7a3a9885c2930a11837ea6ce13131ce2d70dc9b5d0ea6382f13f2",
        "available_at": "2026-12-03T23:40:44.340732+08:00",
        "calendar_sha256": "601cd78e386a3695b1b2eed33fc1f0033d6c6461fc7ad9a58bdc9bdbe06fbf6e",
    },
    ("2026-12-04", "2026-12-07"): {
        "source_sha256": "a2e474643c29d7aebe517fde01bf441a23ba341c1ec370c35b97026f05a0f35e",
        "receipt_sha256": "b15c787f25fdf80288390d9ec2c32b776f6dba4f0177efcf55592641700da892",
        "manifest_sha256": "8baef17a536587acf6f9f7e7c3362fbb384dbfc911811887e731ce819db57a9e",
        "hourly_source_sha256": "b8182a6db9795abcefc3cf6d0aa6a733d2ee9981e330c067f68a0b68751f441d",
        "available_at": "2026-12-04T18:01:32.195460+08:00",
        "calendar_sha256": "601cd78e386a3695b1b2eed33fc1f0033d6c6461fc7ad9a58bdc9bdbe06fbf6e",
    },
}
POOL_MARKETS = {
    "a_share_main_pool": "A", HOURLY_RESEARCH_POOL: "A",
    "a_share_fupan_observation_pool": "A", "a_share_video_pool": "A",
    "a_share_trend_pool": "A", "a_share_bridge_pool": "A", "a_share_quant_pool": "A",
    "hk_connect_pool": "HK",
}
_STRICT_ROLES = {
    "a_share_main_pool": "A_SHARE_V192_PREMARKET_POOL_V3",
    "hk_connect_pool": "HK_CONNECT_D1_TOP100_0_2",
}
_FUPAN_POOL = "a_share_fupan_observation_pool"
_FUPAN_ROLE = "D1_FUPAN_WATCHLIST"
_V192_VERSION = "v1.9.2_FMLA04_TRACE_AWARE_WAIT_SPLIT"
_V192_SOURCE = "FMLA04_V192_CANONICAL_CANDIDATE"
_HK_MODEL_SHA = "3b0d5d5239342439cabf25b30012365a64d78839bc3cd4d90bad7be6ff4aaa07"
SOURCE_SCHEMA = "v4.d1.source_inputs.v1"
PREPARED_MODE = "PREPARED_D1"
STAGE7_CARRY_SCHEMA = "v4.native_d1_stage7_carry.v1"
TOP200_POOL = "a_share_native_close_top200_pool"
TOP200_ROLE = "A_NATIVE_CLOSE_TOP200"
TOP200_DRIVE_FILE_ID = "1N1lpVboUgyLt7ppSBILfmDAmas19aNa4"
TOP200_SOURCE_SHA256 = "45bdf54245a98b86119c6231896da28e8ee01ebde1cabf4e6906eb1c255b6f5c"
_TOP200_SCHEMA = "v4.a_share.overnight_close_top200_export.v1"
_TOP200_GENERATION = "29000e46dd8bec70d08d9642435d747e3b7012762d67d2f557f14fafb5cbc218"
_TOP200_CALENDAR_SHA256 = "a28bd2721ddd0bd4d16eab83e4504f13b43e29679d210b657801157620e222ee"
_TOP200_DRIVE_MODIFIED_AT = datetime.fromisoformat("2026-12-02T21:16:29.157+08:00")
_TOP200_RANK_BASIS = "ORIGINAL_CLOSE_GAIN_RANK"
_TOP200_EXCHANGES = {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}
_FUPAN_COMPONENTS = frozenset({"anchor_role", "theme_stocks", "prior_plan", "intraday_handoff"})
# Frozen automatic review rule: base 50 + role increment + observation-group increment.
_FUPAN_ROLE_ADDITIONS = {"leader": 36 + 18, "capacity_anchor": 28 + 18, "rear_row": 12 - 6, "risk_anchor": -18 - 16}


def _digest(value: object) -> str:
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ValueError("D1_SOURCE_SHA256_REQUIRED")
    return value


def prior_session(target: str, calendar: dict) -> str:
    if not isinstance(calendar, dict):
        raise ValueError("D1_MARKET_CALENDAR_UNAVAILABLE")
    prior = trade_date(calendar["prior_session"])
    start, end = date.fromisoformat(prior), date.fromisoformat(target)
    span = (end - start).days
    _digest(calendar.get("source_sha256"))
    if trade_date(calendar["target_date"]) != target or not 1 <= span <= SESSION_SEARCH_DAYS:
        raise ValueError("D1_MARKET_CALENDAR_INVALID")
    expected = [
        {"trade_date": (start + timedelta(days=step)).isoformat(), "is_session": step in {0, span}}
        for step in range(span + 1)
    ]
    if calendar.get("sessions") != expected:
        raise ValueError("D1_MARKET_CALENDAR_NOT_CONSECUTIVE")
    return prior


def next_stage7_calendar(prior: str, path: Path, expected_sha: str) -> dict:
    """Derive the next A session only from the pinned exchange calendar."""
    return next_market_session_binding(prior, "A", SessionCalendar.load(path, _digest(expected_sha)))


def next_market_session_binding(prior: str, market: str, calendar: SessionCalendar) -> dict:
    """Build the exact dated proof, including verified intervening closures."""
    prior = trade_date(prior)
    try:
        if calendar.session(market, prior) is None:
            raise ValueError("D1_STAGE7_SOURCE_DATE_NOT_A_SESSION" if market == "A" else "D1_SOURCE_DATE_NOT_A_SESSION")
        target = calendar.next_session(market, prior).date
    except CalendarCoverageError as exc:
        raise ValueError("D1_STAGE7_CALENDAR_COVERAGE_UNAVAILABLE") from exc
    start, end = date.fromisoformat(prior), date.fromisoformat(target)
    span = (end - start).days
    sessions = [
        {"trade_date": (start + timedelta(days=step)).isoformat(), "is_session": step in {0, span}}
        for step in range(span + 1)
    ]
    return {"prior_session": prior, "target_date": target, "source_sha256": calendar.sha256, "sessions": sessions}


def authority_bound_prior(day: str, market: str, binding: dict, calendar: SessionCalendar | None) -> str:
    prior = prior_session(day, binding)
    if calendar is not None:
        authority_market = "HK_CONNECT" if market == "HK" else market
        sessions = next_market_session_binding(prior, authority_market, calendar)
        if sessions["target_date"] != day or sessions["sessions"] != binding["sessions"]:
            raise ValueError("D1_MARKET_CALENDAR_SESSION_MISMATCH")
    return prior


def available_adjacent_sessions(calendar: SessionCalendar, day: str, markets=("A", "HK_CONNECT"), *,
                                previous: bool = False) -> tuple[dict[str, str], tuple[str, ...]]:
    """Resolve each market independently and preserve the missing calendar evidence."""
    adjacent = calendar.previous_session if previous else calendar.next_session
    bound, gaps = {}, []
    for market in markets:
        try:
            if calendar.session(market, day) is not None:
                bound[market] = adjacent(market, day).date
        except CalendarCoverageError:
            gaps.append(f"MARKET_CALENDAR_COVERAGE_UNAVAILABLE:{market}")
    return bound, tuple(gaps)


def stage7_supplement(base: dict, supplement: dict | None, *, cutoff: datetime | None = None) -> dict | None:
    """Attach a narrow Stage7 publication without updating the base D-1 pointer."""
    if supplement is None or STAGE7_POOL in base["payload"]["pools"]:
        return None
    body = supplement["payload"]
    if cutoff is not None and body.get("carry_available_at") is not None:
        if aware_timestamp(body["carry_available_at"]) > cutoff:
            return None
    day = base["trade_date"]
    if supplement["trade_date"] != day or body.get("trade_date") != day:
        return None
    pool = body.get("pool")
    if not isinstance(pool, dict) or pool.get("market") != "A" or not pool.get("rows"):
        return None
    if (body.get("schema") == "v4.native_d1_stage7_supplement.v1" and base["execution_mode"] == "NATURAL"
            and body.get("base_publication_id") == base["publication_id"]):
        return pool
    if body.get("schema") != STAGE7_CARRY_SCHEMA or supplement["execution_mode"] != PREPARED_MODE:
        return None
    signal = body.get("signal_date")
    binding = pool.get("source_binding", {})
    if (not isinstance(signal, str) or signal >= day or binding.get("role") != STAGE7_ROLE
            or binding.get("target_date") != day or binding.get("signal_date") != signal
            or binding.get("source_sha256") != body.get("stage7_source_sha256")
            or not SHA256.fullmatch(str(binding.get("raw_receipt_sha256", "")))
            or not isinstance(binding.get("raw_run_id"), str) or not binding["raw_run_id"]
            or not all(SHA256.fullmatch(str(body.get(key, "")))
                       for key in ("stage7_source_sha256", "stage_publication_id"))
            or any(row.get("market") != "A" or row.get("signal_date") != signal
                   or row.get("target_date") != day or row.get("stage_selection_eligible") is not False
                   for row in pool["rows"])):
        return None
    return pool


def _bytes(group: dict, field: str, digest_field: str) -> bytes:
    expected = _digest(group.get(digest_field))
    raw = b64decode(group[field], validate=True)
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"D1_SOURCE_DIGEST_MISMATCH:{field}")
    return raw


def _source(group: dict, role: str, market: str, day: str, prior: str, asof: datetime, *, strict=True):
    if (not isinstance(group, dict) or not safe_record(group) or group.get("source_contract") != role
            or trade_date(group["signal_date"]) != prior or trade_date(group["target_date"]) != day):
        raise ValueError("D1_SOURCE_ROLE_OR_SESSION_MISMATCH")
    cutoff = aware_timestamp(f"{day}T09:25:00+08:00")
    available = aware_timestamp(group["available_at"])
    if available > min(cutoff, asof) or available.date().isoformat() < prior:
        raise ValueError("D1_SOURCE_AFTER_POINT_IN_TIME")
    raw = _bytes(group, "artifact_csv_b64", "source_sha256")
    manifest = json.loads(_bytes(group, "manifest_json_b64", "manifest_sha256"))
    receipt = json.loads(_bytes(group, "receipt_json_b64", "receipt_sha256"))
    if not isinstance(manifest, dict) or not isinstance(receipt, dict):
        raise ValueError("D1_SOURCE_MANIFEST_INVALID")
    if strict:
        if (manifest.get("schema_version") != "v3_shared_data.manifest.v1"
                or receipt.get("schema_version") != "v3_shared_data.receipt.v1"
                or manifest.get("market") != ("A_SHARE" if market == "A" else "HK_CONNECT")
                or manifest.get("stage_id") != "D1_PREMARKET" or receipt.get("stage_id") != "D1_PREMARKET"
                or manifest.get("temporal_cutoff_safe") is not True or receipt.get("owner") != "v3_shared_data"
                or not all(receipt.get(key) is False for key in SAFE)
                or receipt.get("status") not in {"READY", "READY_EMPTY"} or receipt.get("role") != role
                or (manifest.get("role") is not None and manifest["role"] != role)
                or trade_date(manifest.get("signal_date")) != prior
                or trade_date(manifest.get("trade_date")) != day or trade_date(receipt.get("trade_date")) != day
                or receipt.get("source_id") != manifest.get("source_id")
                or receipt.get("artifact_sha256") != group["source_sha256"]
                or manifest.get("artifact_sha256") != group["source_sha256"]
                or receipt.get("manifest_sha256") != group["manifest_sha256"]
                or aware_timestamp(receipt.get("finished_at")) != available
                or aware_timestamp(manifest.get("captured_at")) > available):
            raise ValueError("D1_UPSTREAM_MANIFEST_RECEIPT_MISMATCH")
        compact = day.replace("-", "")
        path = PurePosixPath(manifest.get("artifact_relative", ""))
        if path.parts != ("runs", compact, role, receipt.get("run_id"), "artifact.csv"):
            raise ValueError("D1_UPSTREAM_PATH_IDENTITY_INVALID")
    reader = DictReader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    headers = reader.fieldnames
    if not headers or len(headers) != len(set(headers)):
        raise ValueError("D1_SOURCE_CSV_HEADER_INVALID")
    rows = list(reader)
    if any(None in row or None in row.values() for row in rows) or len(rows) != manifest.get("row_count"):
        raise ValueError("D1_SOURCE_CSV_COUNT_OR_SHAPE_INVALID")
    return rows, manifest, receipt


def d1_hk_close_binding(inputs, prior: str, target: str, available: datetime, calendar: SessionCalendar) -> dict:
    """Project the verified original HK close artifact trio into its D-1 lane."""
    calendar_binding = next_market_session_binding(prior, "HK_CONNECT", calendar)
    if calendar_binding["target_date"] != target:
        raise ValueError("D1_HK_CLOSE_TARGET_SESSION_UNBOUND")
    entry = inputs.entry("hk_cache")
    lane = {"source_contract": _STRICT_ROLES["hk_connect_pool"], "signal_date": prior,
            "target_date": target, "available_at": available.isoformat(), **SAFE}
    for kind, field, digest in (("artifact", "artifact_csv_b64", "source_sha256"),
                                ("manifest", "manifest_json_b64", "manifest_sha256"),
                                ("receipt", "receipt_json_b64", "receipt_sha256")):
        evidence = inputs.file(entry[kind])
        lane[field], lane[digest] = b64encode(evidence.data).decode("ascii"), evidence.sha256
    return {"schema": SOURCE_SCHEMA, "calendars": {"HK": calendar_binding},
            "lanes": {"hk_connect_pool": lane}, **SAFE}


def _num(raw: str) -> Decimal:
    try:
        number = Decimal(raw)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError("D1_SOURCE_NON_NUMERIC_SCORE") from exc
    if not number.is_finite() or not math.isfinite(float(number)):
        raise ValueError("D1_SOURCE_NON_NUMERIC_SCORE")
    return number


def _fupan_components(group: dict, receipt: dict, prior: str) -> list[dict]:
    packed, outputs, counts = group.get("source_components"), receipt.get("outputs"), receipt.get("counts")
    if (not isinstance(packed, dict) or set(packed) != _FUPAN_COMPONENTS
            or not isinstance(outputs, dict) or not _FUPAN_COMPONENTS <= outputs.keys()
            or not isinstance(counts, dict)):
        raise ValueError("D1_FUPAN_RECEIPT_COMPONENTS_UNAVAILABLE")
    parts = {}
    for name in sorted(_FUPAN_COMPONENTS):
        proof = outputs[name]
        if not isinstance(proof, dict):
            raise ValueError("D1_FUPAN_RECEIPT_COMPONENT_INVALID")
        digest = _digest(proof.get("sha256"))
        raw = b64decode(packed[name], validate=True)
        if sha256(raw).hexdigest() != digest:
            raise ValueError(f"D1_FUPAN_COMPONENT_DIGEST_MISMATCH:{name}")
        parts[name] = FileEvidence(name, digest, raw).csv()
        if len(parts[name]) != counts.get(name):
            raise ValueError(f"D1_FUPAN_COMPONENT_COUNT_MISMATCH:{name}")

    symbols = {}
    for row in parts["theme_stocks"]:
        if trade_date(row.get("target_trade_date")) != prior:
            raise ValueError("D1_FUPAN_THEME_WRONG_SESSION")
        name = row["name"].strip()
        stock = row.get("code", "").strip()
        if name and stock:
            # Preserve the upstream's historical suffixes and recognize the 920 BSE family.
            code = stock.zfill(6)
            market = "BJ" if code.startswith("920") else {
                "6": "SH", "9": "SH", "0": "SZ", "2": "SZ", "3": "SZ", "4": "BJ", "8": "BJ",
            }.get(stock[0])
            if market:
                symbols[name] = symbol(f"{code}.{market}", "A")
    plans = {row.get("mapped_theme") or row.get("planned_anchor") or "": row for row in parts["prior_plan"]}
    handoffs = {row.get("theme") or "": row for row in parts["intraday_handoff"]}
    selected = {}
    for source in parts["anchor_role"]:
        name = source.get("stock", "").strip()
        if not name or name in selected or name not in symbols:
            continue
        role = source.get("role_type") or ""
        theme = source.get("theme", "").strip()
        score = 50 + _FUPAN_ROLE_ADDITIONS.get(role, 0)
        selected[name] = {
            "symbol": symbols[name], "name": name, "pool_score": score,
            "role": role, "theme": theme, "route_context": source.get("why_this_role") or "",
            "trigger_condition": (source.get("tomorrow_if_strong") or plans.get(theme, {}).get("tomorrow_scenario")
                                  or "次日看09:25-09:45承接。"),
            "fail_condition": source.get("tomorrow_if_weak") or "容量锚或前排负反馈则降级。",
            "close_role": handoffs.get(theme, {}).get("close_role") or None,
        }
    return sorted(selected.values(), key=lambda row: (-row["pool_score"], row["theme"], row["name"]))


def _fupan_rows(rows: list, manifest: dict, receipt: dict, group: dict, day: str, prior: str) -> list:
    scope = "FUPAN_ONLY_STAGE7_NOT_SYNTHESIZED"
    available = aware_timestamp(group["available_at"])
    selector = manifest.get("selector_source_binding")
    if (not isinstance(selector, dict) or manifest.get("fupan_pool_rule") != "AUTO_FUPAN_THEN_VIDEO_SECOND_REVIEW"
            or manifest.get("status") != "FUPAN_WATCHLIST_POOL_READY_DATA_PARTIAL"
            or manifest.get("lane_scope") != scope or receipt.get("lane_scope") != scope
            or manifest.get("video_fupan_status") != "VIDEO_FUPAN_POOL_NOT_READY"
            or manifest.get("video_fupan_stock_rows_added") != 0 or manifest.get("stage7_row_count") != 0
            or not safe_record(manifest) or not all(receipt.get(key) is False for key in SAFE)
            or receipt.get("schema_version") != "v3_5.d1_review_sources.v2" or receipt.get("status") != "PARTIAL"
            or trade_date(manifest.get("target_date")) != day or trade_date(manifest.get("signal_date")) != prior
            or trade_date(receipt.get("trade_date")) != prior or trade_date(selector.get("signal_date")) != prior
            or receipt.get("selector_sha256") != _digest(selector.get("sha256"))
            or manifest.get("source_inputs_sha256") != _digest(receipt.get("inputs_sha256"))
            or manifest.get("source_receipt_sha256") != group["receipt_sha256"]
            or aware_timestamp(receipt.get("generated_at")) != available
            or manifest.get("auto_fupan_row_count") != len(rows)):
        raise ValueError("D1_FUPAN_UPSTREAM_RECEIPT_OR_SCOPE_INVALID")
    _digest(receipt.get("source_oracle_sha256"))
    _digest(receipt.get("public_manifest_sha256"))
    assembled = _fupan_components(group, receipt, prior)
    if len(assembled) != len(rows):
        raise ValueError("D1_FUPAN_AGGREGATE_DIFFERS_FROM_ORIGINAL_COMPONENTS")
    output, seen = [], set()
    for rank, (row, fact) in enumerate(zip(rows, assembled, strict=True), start=1):
        code = symbol(row.get("ts_code"), "A")
        if (row.get("pool_rank") != str(rank) or row.get("stage_id") != "D_MINUS_1_FUPAN"
                or row.get("pool_type") != "D_MINUS_1_FUPAN_OBSERVATION_POOL" or row.get("source_tag") != "D1_FUPAN"
                or trade_date(row.get("trade_date")) != day or trade_date(row.get("target_date")) != day
                or trade_date(row.get("signal_date")) != prior or code in seen or a_share_instrument_rejection(code, row)):
            raise ValueError("D1_FUPAN_UPSTREAM_ROW_INVALID")
        if (code != fact["symbol"] or (row.get("stock_name") or row.get("name")) != fact["name"]
                or _num(row["pool_score"]) != fact["pool_score"]
                or any((row.get(key) or "") != fact[key] for key in
                       ("role", "theme", "route_context", "trigger_condition", "fail_condition"))):
            raise ValueError("D1_FUPAN_AGGREGATE_DIFFERS_FROM_ORIGINAL_COMPONENTS")
        seen.add(code)
        output.append({
            **fact, "market": "A", "trade_date": day,
            "signal_date": prior.replace("-", ""), "target_date": day.replace("-", ""),
            "pool_rank": rank, "rank": rank,
            "source_tag": "D1_FUPAN", "source_tags": "（复）", "source_lanes": "fupan_lane",
            "recommendation_status": "WATCH_ONLY",
            **SAFE,
        })
    if not output:
        raise ValueError("D1_FUPAN_NO_SOURCE_ROWS")
    return output


def _ranked_rows(rows: list, manifest: dict, *, day: str, prior: str, market: str) -> list:
    provenance = manifest.get("provenance")
    if not isinstance(provenance, dict):
        raise ValueError("D1_UPSTREAM_PROVENANCE_UNAVAILABLE")
    if market == "HK":
        if (provenance.get("model_bundle_sha256") != _HK_MODEL_SHA or len(rows) != 100
                or provenance.get("source_contract") != "tdx_vipdoc_71_day_prob_active"
                or trade_date(provenance.get("security_master_trade_date")) != prior):
            raise ValueError("D1_HK_FROZEN_MODEL_OR_UNIVERSE_INVALID")
        for key in ("panel_sha256", "daily_features_sha256", "security_master_artifact_sha256", "proxy_prob_active_sha256"):
            _digest(provenance.get(key))
    elif (provenance.get("selector_version") != _V192_VERSION or provenance.get("source_kind") != _V192_SOURCE
            or provenance.get("formula_source") != "computed_main_chart_formula_20260515"
            or provenance.get("premarket_score_formula") != "V3_PREMARKET_POOL_V1"):
        raise ValueError("D1_A_FROZEN_FORMULA_INVALID")
    else:
        for key in ("panel_sha256", "fmla04_role_sha256", "feature_vector_sha256", "oracle_bundle_sha256",
                    "score_v19_multihead_sha256"):
            _digest(provenance.get(key))

    output, seen, previous_score = [], set(), None
    for rank, row in enumerate(rows, start=1):
        if (trade_date(row.get("trade_date")) != day or trade_date(row.get("target_date")) != day
                or trade_date(row.get("signal_date")) != prior):
            raise ValueError("D1_UPSTREAM_ROW_SESSION_MISMATCH")
        if market == "HK":
            code = symbol(row.get("code"), market)
            score = _num(row.get("score_prob_active"))
            if (row.get("rank") != str(rank) or not 0 <= score <= 1
                    or (previous_score is not None and score > previous_score)
                    or row.get("production_allowed", "").lower() != "false"
                    or row.get("research_only", "").lower() != "true"
                    or row.get("trade_status_contract") != "WATCH_ONLY"
                    or row.get("selected_strategy") != "prob_active" or row.get("d1_freshness_status") != "PASS"):
                raise ValueError("D1_HK_FROZEN_ROW_INVALID")
            previous_score = score
        else:
            code = symbol(row.get("ts_code"), market)
            score = _num(row["premarket_pool_score"]) if row.get("premarket_pool_score") else None
            if (row.get("review_rank_v19") != str(rank) or row.get("entry_pool", "").lower() not in {"true", "1"}
                    or row.get("formal_recommendation_allowed", "").lower() not in {"false", "0"}
                    or row.get("rank_usage_boundary") != "RANK_FOR_REVIEW_ONLY_NOT_BUY_PRIORITY"
                    or row.get("source_kind") != _V192_SOURCE or row.get("selector_version") != _V192_VERSION
                    or row.get("premarket_score_formula") != "V3_PREMARKET_POOL_V1"
                    or a_share_instrument_rejection(code, row)):
                raise ValueError("D1_A_FROZEN_ROW_INVALID")
        if code in seen:
            raise ValueError("D1_SOURCE_DUPLICATE_SYMBOL")
        seen.add(code)
        signal_fields = ("primary_buy_signal", "secondary_buy_signal", "brick_buy1_low_absorb",
                         "brick_buy2_attack", "B1", "B2", "B3")
        output.append({
            "symbol": code, "name": row.get("name") or row.get("stock_name") or None,
            "market": market, "signal_date": prior.replace("-", ""), "target_date": day.replace("-", ""),
            "pool_rank": rank, "rank": rank, "pool_score": float(score) if score is not None else None,
            "recommendation_status": "WATCH_ONLY",
            **({key: row.get(key) for key in signal_fields} if market == "A" else {}),
            **({"source_tag": "V192_SELECTOR", "source_tags": "（选）", "source_lanes": "selector_lane"}
               if market == "A" else {}),
            "trade_date": day,
            **SAFE,
        })
    return output


def _top200_pool(group: dict, day: str, prior: str, asof: datetime, calendar_sha: str) -> dict:
    """Publish the one authorized close-rank roster as an independent watch-only lane."""
    if ((prior, day) != ("2026-12-02", "2026-12-03") or calendar_sha != _TOP200_CALENDAR_SHA256
            or not isinstance(group, dict) or not safe_record(group)
            or group.get("source_contract") != TOP200_ROLE
            or group.get("source_drive_file_id") != TOP200_DRIVE_FILE_ID
            or group.get("source_sha256") != TOP200_SOURCE_SHA256
            or trade_date(group.get("signal_date")) != prior or trade_date(group.get("target_date")) != day):
        raise ValueError("D1_TOP200_SOURCE_IDENTITY_UNBOUND")
    available = aware_timestamp(group.get("available_at"))
    cutoff = aware_timestamp(f"{day}T09:25:00+08:00")
    if not _TOP200_DRIVE_MODIFIED_AT <= available <= min(asof, cutoff):
        raise ValueError("D1_TOP200_SOURCE_TIME_UNBOUND")

    source = json.loads(_bytes(group, "source_json_b64", "source_sha256"))
    if (not isinstance(source, dict) or source.get("schema") != _TOP200_SCHEMA
            or source.get("source_date") != prior or source.get("observation_date") != day
            or source.get("source_generation") != _TOP200_GENERATION or source.get("rank_basis") != _TOP200_RANK_BASIS
            or source.get("execution_mode") != "BACKFILL" or source.get("RESEARCH_ONLY") is not True
            or source.get("FIT") != 0 or source.get("history_calls") != 0
            or any(source.get(key) is not False for key in SAFE)):
        raise ValueError("D1_TOP200_ORIGINAL_CONTRACT_INVALID")
    raw_rows = source.get("rows")
    if source.get("count") != 200 or not isinstance(raw_rows, list) or len(raw_rows) != 200:
        raise ValueError("D1_TOP200_ORIGINAL_COUNT_MISMATCH")

    rows, seen = [], set()
    for rank, row in enumerate(raw_rows, 1):
        if not isinstance(row, dict):
            raise ValueError("D1_TOP200_ORIGINAL_ROW_INVALID")
        code = symbol(row.get("symbol"), "A")
        name, price, change = row.get("name"), row.get("close"), row.get("change_pct")
        if (code in seen or code != row["symbol"] or a_share_instrument_rejection(code, row)
                or row.get("exchange") != _TOP200_EXCHANGES[code[-2:]]
                or type(row.get("rank")) is not int or row["rank"] != rank
                or row.get("source_date") != prior or row.get("eligible_for_daily_gain_rank") is not True
                or not isinstance(name, str) or not name.strip()
                or type(price) not in (int, float) or not math.isfinite(price) or price <= 0
                or type(change) not in (int, float) or not math.isfinite(change)):
            raise ValueError("D1_TOP200_ORIGINAL_ROW_INVALID")
        seen.add(code)
        rows.append({
            "symbol": code, "name": name, "market": "A", "trade_date": day, "signal_date": prior,
            "target_date": day, "rank": rank, "pool_rank": rank, "close": price, "change_pct": change,
            "rank_basis": _TOP200_RANK_BASIS, "source_tag": TOP200_ROLE, "recommendation_status": "WATCH_ONLY",
            "identity_status": row.get("identity_status"), "historical_pit_eligibility": row.get("historical_pit_eligibility"),
            "research_only": True, **SAFE,
        })
    conflicts = sum(row["identity_status"] == "NAME_CONFLICT" for row in rows)
    return {
        "market": "A", "rows": rows, "status": "PARTIAL_WITH_ROWS" if conflicts else "READY",
        "data_origin": "NATIVE_FROM_VERIFIED_UPSTREAM_SIGNALS",
        "cannot_confirm": [f"D1_TOP200_ORIGINAL_NAME_CONFLICT:{conflicts}"] if conflicts else [],
        "source_binding": {
            "role": TOP200_ROLE, "signal_date": prior, "target_date": day, "available_at": available.isoformat(),
            "calendar_sha256": calendar_sha, "source_sha256": TOP200_SOURCE_SHA256, "drive_file_id": TOP200_DRIVE_FILE_ID,
            "generation": _TOP200_GENERATION, "source_execution_mode": "BACKFILL", "rank_basis": _TOP200_RANK_BASIS,
            "owner_top200_sha256": _digest(source["owner_top200"]["sha256"]),
            "official_input_sha256": _digest(source["official_input"]["sha256"]),
            "rule_sha256": _digest(source["rule"]["sha256"]),
        },
    }


def _hourly_research_snapshot(day: str, prior: str):
    """Export the dated original trio outside the plan fence."""
    compact = trade_date(day).replace("-", "")
    folder = _HOURLY_RESEARCH_ROOT / compact
    filename = HOURLY_RESEARCH_POOL + ".json"
    paths = (folder / filename, folder / "receipts" / filename, folder / "manifest.json")
    try:
        if any(path.resolve(strict=True) != path or not S_ISREG(path.lstat().st_mode) for path in paths):
            raise ValueError("D1_RESEARCH_OWNER_PATH_UNBOUND")
        before = [file_identity(path) for path in paths]
        raw = []
        for path, (_, _, limit) in zip(paths, _HOURLY_RESEARCH_WIRE, strict=True):
            with path.open("rb") as stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                raise ValueError("D1_RESEARCH_OWNER_FILE_TOO_LARGE")
            raw.append(data)
        if before != [file_identity(path) for path in paths]:
            raise ValueError("D1_RESEARCH_OWNER_FILES_CHANGED")
    except OSError as exc:
        raise ValueError("D1_RESEARCH_OWNER_FILES_UNAVAILABLE") from exc
    # The original receipt has no timestamp field. Its physical version is
    # the availability witness. The shared manifest may advance other lanes.
    available = datetime.fromtimestamp(max(item["mtime_ns"] for item in before[:2]) / 1e9, ZONE)
    _, binding = _hourly_research_evidence(raw, day, prior, available.isoformat())
    return {**binding, **{field: b64encode(data).decode("ascii")
                         for (field, _, _), data in zip(_HOURLY_RESEARCH_WIRE, raw, strict=True)}}


def _hourly_research_evidence(raw, day, prior, available):
    compact = day.replace("-", "")
    filename = HOURLY_RESEARCH_POOL + ".json"
    artifact, receipt, manifest = (json.loads(data) for data in raw)
    source_sha, receipt_sha, manifest_sha = (sha256(data).hexdigest() for data in raw)
    source_identity = {"trade_date": compact, "pool_id": HOURLY_RESEARCH_POOL, "source_role": HOURLY_RESEARCH_ROLE}
    if (not all(isinstance(value, dict) for value in (artifact, receipt, manifest))
            or artifact.get("schema_version") != "v3_5.preselection_pool.v1"
            or artifact.get("producer_id") != "v3_5_hourly_research_window_v1"
            or artifact.get("status") != "RESEARCH_RECOMMENDATION_POOL_READY" or artifact.get("market") != "A"
            or any(artifact.get(key) is not False for key in SAFE)
            or receipt.get("schema_version") != "v3_5.preselection_pool_receipt.v1"
            or any(artifact.get(key) != expected or receipt.get(key) != expected for key, expected in source_identity.items())
            or receipt.get("artifact_path") != f"preselection_pools/{compact}/{filename}"
            or receipt.get("artifact_sha256") != source_sha or manifest.get(HOURLY_RESEARCH_POOL) != source_sha
            or receipt.get("source_sha256") != _digest(artifact.get("source_sha256"))):
        raise ValueError("D1_RESEARCH_OWNER_RECEIPT_OR_MANIFEST_UNBOUND")
    binding = {"source_contract": HOURLY_RESEARCH_ROLE, "signal_date": prior, "target_date": day,
               "available_at": available, "source_sha256": source_sha, "receipt_sha256": receipt_sha,
               "manifest_sha256": manifest_sha, "hourly_source_sha256": receipt["source_sha256"], **SAFE}
    pin = _HOURLY_RESEARCH_SEALS.get((prior, day))
    if pin is None or any(binding[key] != val for key, val in pin.items() if key != "calendar_sha256"):
        raise ValueError("D1_RESEARCH_INDEPENDENT_ORIGINAL_SEAL_MISMATCH")
    return artifact, binding


def hourly_research_source_binding(day: str, prior: str) -> dict:
    """Produce the sealed native wire from the original files before scheduling."""
    return _hourly_research_snapshot(trade_date(day), trade_date(prior))


def _hourly_research_pool(group: dict, day: str, prior: str, asof: datetime, calendar_sha: str) -> dict:
    if not isinstance(group, dict) or group.get("source_contract") != HOURLY_RESEARCH_ROLE:
        raise ValueError("D1_RESEARCH_SOURCE_ROLE_UNBOUND")
    pin = _HOURLY_RESEARCH_SEALS.get((prior, day))
    if pin is None or pin["calendar_sha256"] != calendar_sha:
        raise ValueError("D1_RESEARCH_CALENDAR_OR_SESSION_SEAL_MISMATCH")
    if any(group.get(key) != val for key, val in pin.items() if key != "calendar_sha256"):
        raise ValueError("D1_RESEARCH_ORIGINAL_BINDING_MISMATCH")
    available = aware_timestamp(pin["available_at"])
    cutoff = aware_timestamp(f"{day}T09:25:00+08:00")
    if available > min(cutoff, asof) or available.date().isoformat() < prior:
        raise ValueError("D1_RESEARCH_AFTER_POINT_IN_TIME")
    raw = []
    for field, digest_field, limit in _HOURLY_RESEARCH_WIRE:
        if not isinstance(group.get(field), str) or len(group[field]) > 4 * ((limit + 2) // 3):
            raise ValueError("D1_RESEARCH_OWNER_WIRE_INVALID")
        data = _bytes(group, field, digest_field)
        if len(data) > limit:
            raise ValueError("D1_RESEARCH_OWNER_WIRE_INVALID")
        raw.append(data)
    artifact, attested = _hourly_research_evidence(raw, day, prior, pin["available_at"])
    if {key: val for key, val in group.items() if key not in {field for field, _, _ in _HOURLY_RESEARCH_WIRE}} != attested:
        raise ValueError("D1_RESEARCH_ORIGINAL_BINDING_MISMATCH")
    adjacent = (date.fromisoformat(day) - date.fromisoformat(prior)).days == 1
    start = aware_timestamp(f"{prior}T{'08:30' if adjacent else '00:00'}:00+08:00")
    end = aware_timestamp(f"{day}T{'08:30' if adjacent else '09:00'}:00+08:00")
    compact, prior_compact = day.replace("-", ""), prior.replace("-", "")
    source_path = artifact.get("source_path")
    sources = source_path.split("|") if isinstance(source_path, str) else []
    if not sources or sources != sorted(set(sources)):
        raise ValueError("D1_RESEARCH_HOURLY_ARCHIVE_PATH_INVALID")
    for source in sources:
        parts = PurePosixPath(source).parts
        if (len(parts) != 5 or parts[:3] != ("research", "hourly", "live")
                or source != "/".join(parts)
                or not prior_compact <= parts[3] <= compact or not re.fullmatch(r"[0-9]{8}", parts[3])
                or not parts[4].endswith(".json") or parts[4][:-5] not in HOURLY_RESEARCH_SLOTS):
            raise ValueError("D1_RESEARCH_HOURLY_ARCHIVE_PATH_INVALID")
        slot = parts[4][:-5]
        if aware_timestamp(f"{trade_date(parts[3])}T{slot[:2]}:{slot[2:]}:00+08:00") > available:
            raise ValueError("D1_RESEARCH_AFTER_POINT_IN_TIME")

    rows, original_gaps = artifact.get("rows"), artifact.get("cannot_confirm")
    if (not isinstance(rows, list) or not rows or not isinstance(original_gaps, list)
            or any(not isinstance(reason, str) or not reason for reason in original_gaps)):
        raise ValueError("D1_RESEARCH_OWNER_ROWS_UNAVAILABLE")
    chosen, seen, articles, last_rank_key = [], set(), set(), None
    for rank, row in enumerate(rows, 1):
        code = row["code"]
        count, ids = row["article_count"], row["source_article_ids"]
        first = aware_timestamp(row["first_source_dt"])
        rank_key = (-count, first, code)
        if (not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code)
                or row.get("symbol") != f"A.{code}" or code in seen or a_share_instrument_rejection(code, row)
                or row.get("market") != "A" or row.get("pool_id") != HOURLY_RESEARCH_POOL
                or row.get("target_date") != compact or row.get("signal_date") != prior_compact
                or row.get("recommendation_status") != "RESEARCH_ONLY"
                or row.get("trade_status_contract") != "RESEARCH_ONLY_NO_BUY_GATE"
                or row.get("entity_resolution_source") != "hourly_research_stock_code"
                or any(row.get(key) is not False for key in SAFE)
                or type(row.get("pool_rank")) is not int or row["pool_rank"] != rank
                or type(count) is not int or count < 1 or type(row["pool_score"]) is not int or row["pool_score"] != count
                or not isinstance(ids, list) or len(ids) != count
                or any(not isinstance(item, str) or not _HOURLY_RESEARCH_ARTICLE_ID.fullmatch(item) for item in ids)
                or len(set(ids)) != count or articles.intersection(ids)
                or not start <= first <= available or first >= end or (last_rank_key is not None and rank_key < last_rank_key)
                or not isinstance(row.get("stock_name"), str) or not row["stock_name"].strip()):
            raise ValueError("D1_RESEARCH_OWNER_ROW_UNBOUND")
        seen.add(code)
        articles.update(ids)
        last_rank_key = rank_key
        exchange = "SZ" if code.startswith(("00", "30")) else "SH" if code.startswith(("60", "68")) else "BJ"
        chosen.append({"symbol": symbol(f"{code}.{exchange}", "A"), "name": row["stock_name"], "market": "A",
                       "signal_date": prior_compact, "target_date": compact, "trade_date": day,
                       "pool_rank": rank, "rank": rank, "pool_score": count, "article_count": count,
                       "first_source_dt": first.isoformat(), "source_article_ids": ids,
                       "source_tag": HOURLY_RESEARCH_ROLE, "research_only": True,
                       "recommendation_status": "WATCH_ONLY", **SAFE})
    gaps = ["D1_RESEARCH_OPENING_WINDOW_NOT_COMPLETE"] if available < end else []
    missing = sum(reason != "RESEARCH_ONLY_NO_BUY_GATE" for reason in original_gaps)
    if missing:
        gaps.append(f"D1_RESEARCH_UPSTREAM_GAPS_RETAINED:{missing}")
    return {"market": "A", "rows": chosen, "status": "PARTIAL_WITH_ROWS" if gaps else "READY",
            "data_origin": "NATIVE_FROM_VERIFIED_UPSTREAM_SIGNALS", "cannot_confirm": gaps,
            "source_binding": {**attested, "role": HOURLY_RESEARCH_ROLE, "calendar_sha256": calendar_sha}}


def build_d1(day: str, binding: dict, asof: datetime, *,
             calendar: SessionCalendar | None = None) -> tuple[dict, dict]:
    """Materialize authority-backed lanes separately; missing rules stay explicit."""
    if (not isinstance(binding, dict) or not safe_record(binding) or binding.get("schema") != SOURCE_SCHEMA
            or not isinstance(binding.get("lanes"), dict) or not isinstance(binding.get("calendars"), dict)):
        raise ValueError("D1_SOURCE_PACKAGE_INVALID")
    calendars, lanes = binding["calendars"], binding["lanes"]
    output = {}
    rejected = {}
    for lane, group in lanes.items():
        is_fupan, is_top200, is_research = lane == _FUPAN_POOL, lane == TOP200_POOL, lane == HOURLY_RESEARCH_POOL
        if lane not in _STRICT_ROLES and not (is_fupan or is_top200 or is_research):
            rejected[lane] = "D1_LANE_RULE_AUTHORITY_UNAVAILABLE"
            continue
        market = "A" if is_top200 else POOL_MARKETS[lane]
        try:
            prior = authority_bound_prior(day, market, calendars.get(market), calendar)
            execution_day = asof.date().isoformat()
            if execution_day < day and (execution_day < prior or (calendar is None and execution_day != prior)):
                raise ValueError("D1_PREPARATION_REQUIRES_PRIOR_SESSION")
            if is_research:
                if calendar is None:
                    raise ValueError("D1_RESEARCH_SEALED_A_CALENDAR_REQUIRED")
                calendar.require_native()
                if calendars[market]["source_sha256"] != calendar.sha256:
                    raise ValueError("D1_RESEARCH_CALENDAR_IDENTITY_UNBOUND")
                output[lane] = _hourly_research_pool(group, day, prior, asof, calendar.sha256)
                continue
            if is_top200:
                if calendar is not None and calendar.sha256 != _TOP200_CALENDAR_SHA256:
                    raise ValueError("D1_TOP200_CALENDAR_IDENTITY_UNBOUND")
                output[lane] = _top200_pool(group, day, prior, asof, calendars[market]["source_sha256"])
                continue
            role = _FUPAN_ROLE if is_fupan else _STRICT_ROLES[lane]
            rows, manifest, receipt = _source(group, role, market, day, prior, asof, strict=not is_fupan)
            selected = (_fupan_rows(rows, manifest, receipt, group, day, prior) if is_fupan
                        else _ranked_rows(rows, manifest, day=day, prior=prior, market=market))
            if not selected and receipt["status"] != "READY_EMPTY":
                raise ValueError("D1_SOURCE_EMPTY_WITHOUT_PROOF")
        except (CSVError, EvidenceError, TypeError, ValueError, KeyError) as exc:
            rejected[lane] = str(exc)
        else:
            output[lane] = {
                "market": market, "rows": selected, "data_origin": "NATIVE_FROM_VERIFIED_UPSTREAM_SIGNALS",
                "status": "PARTIAL_WITH_ROWS" if is_fupan else "READY" if selected else "READY_EMPTY",
                "cannot_confirm": ["D1_VIDEO_SECOND_REVIEW_UNAVAILABLE"] if is_fupan else [],
                "source_binding": {"role": role, "signal_date": prior, "run_id": receipt.get("run_id"),
                                   "calendar_sha256": calendars[market]["source_sha256"],
                                   **{key: group[key] for key in ("source_sha256", "manifest_sha256", "receipt_sha256")}},
            }
    return output, rejected


def stage7_review_pool(day: str, prior: str, source: dict, source_sha: str, calendar: dict) -> dict:
    """Retain verified prior-session minute evidence as its own source-only D-1 lane."""
    start = datetime.fromisoformat(f"{prior}T14:45:00+08:00")
    end = datetime.fromisoformat(f"{prior}T15:00:00+08:00")
    group = source["markets"]["A"]
    evidence = source["upstream_evidence"]["A"]
    artifact_sha = evidence["artifact_ref"]["sha256"]
    manifest_sha = evidence["manifest_ref"]["sha256"]
    candidates = group["candidate_rows"]
    if (prior_session(day, calendar) != prior or source.get("trade_date") != prior
            or source.get("role") != "stage/STAGE_1445_1500" or aware_timestamp(group["cutoff_at"]) != end
            or group["status"] not in {"READY", "PARTIAL"} or not safe_record(group)
            or not all(SHA256.fullmatch(value) for value in (source_sha, artifact_sha, manifest_sha))
            or not isinstance(candidates, list) or not candidates or len(candidates) != evidence["eligible"]
            or not isinstance(evidence["requested"], int) or evidence["requested"] < len(candidates)):
        raise ValueError("D1_STAGE7_SOURCE_IDENTITY_INVALID")
    rows, seen = [], set()
    for item in candidates:
        code = symbol(item["symbol"], "A")
        captured = aware_timestamp(item["available_at"])
        if (code in seen or item.get("trade_date") != prior or item.get("market") != "A"
                or item.get("stage_window_complete") is False
                or not start <= captured <= end or item.get("raw_artifact_sha256") != artifact_sha
                or item.get("raw_manifest_sha256") != manifest_sha):
            raise ValueError("D1_STAGE7_ROW_BINDING_INVALID")
        rows.append({"symbol": code, "name": item.get("name") or code, "market": "A", "rank": len(rows) + 1,
                     "trade_date": day, "signal_date": prior, "target_date": day, "data_cutoff": captured.isoformat(),
                     "source_merge_role": "SOURCE_ONLY", "stage_selection_eligible": False,
                     **{key: item.get(key) for key in ("open_price", "last_price", "high_price", "low_price", "volume",
                                                      "stage_window_change_pct", "stage_close_position", "source_bar_count")},
                     **SAFE})
        seen.add(code)
    gaps = list(group.get("gaps", []))
    if evidence["requested"] > len(candidates):
        gaps.append("D1_STAGE7_REQUESTED_SCOPE_INCOMPLETE")
    return {"market": "A", "rows": rows, "data_origin": "NATIVE_STAGE7_MINUTE_EVIDENCE",
            "status": "PARTIAL_WITH_ROWS" if gaps or group["status"] == "PARTIAL" else "READY", "cannot_confirm": gaps,
            "source_binding": {"role": STAGE7_ROLE, "signal_date": prior, "target_date": day, "source_sha256": source_sha,
                               "artifact_sha256": artifact_sha, "manifest_sha256": manifest_sha,
                               "calendar_sha256": calendar["source_sha256"], "source_count": len(candidates),
                               "requested_count": evidence["requested"], "observed_at": source["observed_at"]}}
