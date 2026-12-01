"""Bounded acquisition for the existing native workflow owner."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from hashlib import sha256
import json
import logging
import math
import os
from pathlib import Path
import re
import stat

from v4_core.config import V4Config, assert_disk_space
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, SHA256, STAGE_CLOCKS, ZONE, aware_timestamp, safe_record, timestamp
from v4_core.runner.native_d1 import PREPARED_MODE, SOURCE_SCHEMA, prior_session
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.state import WriterBusy, json_bytes, publish_bytes, writer_lease

STAGING_SCHEMA = "v4.native_capture_staging.v1"
REAL_CAPTURE = "REAL_OBSERVATION"
ZSXQ_CAPTURE_OWNER = "v4_core.native_zsxq_capture"
FUTU_STAGE_CAPTURE_OWNER = "v4_core.native_futu_stage_snapshot"
PLATES = ("HK.GangGuTong", "HK.LIST1922")
CLOSE_CUTOFF = time(16, 10)
CLOSING_SESSION_START = time(16, 0)
MEMBER_LIMIT = 8 * 1024 * 1024
PACKAGE_LIMIT = 64 * 1024 * 1024
MAX_HK_UNIVERSE = 1800
MIN_HK_UNIVERSE = 600
HISTORY_CLOSE_REQUEST_LIMIT = 45
STAGE_SNAPSHOT_A_LIMIT = 2500
STAGE_SNAPSHOT_BATCH_SIZE = 200
HK_CODE = re.compile(r"HK\.[0-9]{5}\Z")
OWNER = re.compile(r"[A-Za-z0-9._-]{1,80}\Z")


def _now() -> datetime:
    return datetime.now(ZONE)


def replay_asof(day: str, now: datetime) -> datetime:
    """An exact-date evidence boundary separate from the execution clock."""
    local = aware_timestamp(now.isoformat())
    end = datetime.combine(datetime.fromisoformat(day).date(), time.max, ZONE)
    if local.date() < end.date():
        raise ValueError("CAPTURE_FUTURE_TRADE_DATE")
    return min(local, end)


def role_cutoff(day: str, role: str) -> datetime | None:
    kind, slot = role.split("/")
    clock = STAGE_CLOCKS.get(slot) if kind == "stage" else None
    if role == "pool/d1":
        clock = "09:25"
    elif role == "review/close":
        clock = "21:15"
    elif kind in {"preopen", "research", "manager", "review"} and slot.isdecimal():
        clock = f"{slot[:2]}:{slot[2:]}"
    return datetime.fromisoformat(f"{day}T{clock}:00+08:00") if clock else None


def _reject_constant(value: str):
    raise ValueError("CAPTURE_JSON_NONFINITE")


def _unique_members(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("CAPTURE_JSON_DUPLICATE_KEY")
        result[key] = value
    return result


def _object(raw: bytes) -> dict:
    value = json.loads(raw, parse_constant=_reject_constant, object_pairs_hook=_unique_members)
    if not isinstance(value, dict):
        raise ValueError("CAPTURE_JSON_NOT_OBJECT")
    return value


def _read_local(root: Path, relative: str, digest: str) -> bytes:
    path = Path(relative)
    if (not path.parts or path.is_absolute() or ".." in path.parts or path.suffix != ".json"
            or len(path.parts) > 6 or not isinstance(digest, str) or not SHA256.fullmatch(digest)):
        raise ValueError("CAPTURE_REFERENCE_INVALID")
    # Open each ancestor relative to a verified directory descriptor. A renamed
    # path or symlink cannot redirect the eventual file read outside the root.
    opened = []
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(root.anchor, flags)
        opened.append(fd)
        for part in (*root.parts[1:], *path.parts[:-1]):
            fd = os.open(part, flags, dir_fd=fd)
            opened.append(fd)
        member = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(member, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MEMBER_LIMIT:
                raise ValueError("CAPTURE_MEMBER_INVALID_OR_TOO_LARGE")
            raw = handle.read(MEMBER_LIMIT + 1)
        if len(raw) > MEMBER_LIMIT or sha256(raw).hexdigest() != digest:
            raise ValueError("CAPTURE_MEMBER_DIGEST_MISMATCH")
        return raw
    finally:
        for fd in reversed(opened):
            os.close(fd)


def validate_capture_member(item: dict, day: str, role: str, observed_before: datetime) -> dict:
    if (trade_date(item.get("trade_date")) != day or item.get("role") != role
            or item.get("capture_mode") != REAL_CAPTURE or item.get("fixture", False) is not False
            or not safe_record(item)):
        raise ValueError("CAPTURE_MEMBER_BINDING_INVALID")
    if item.get("d1_preparation") is True:
        observed = aware_timestamp(item.get("observed_at"))
        inputs = item.get("native_d1_inputs")
        if (role != "pool/d1" or not isinstance(inputs, dict) or inputs.get("schema") != SOURCE_SCHEMA
                or not isinstance(inputs.get("calendars"), dict) or not inputs["calendars"]
                or item.get("pools") or observed.date().isoformat() >= day
                or observed.date().isoformat() not in
                    {prior_session(day, cal) for cal in inputs["calendars"].values()}):
            raise ValueError("D1_PREPARATION_CAPTURE_SCOPE_INVALID")
    else:
        observed = timestamp(item.get("observed_at"), day)
    try:
        source = datetime.fromisoformat(item["source_timestamp"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("CAPTURE_SOURCE_TIME_INVALID") from exc
    if (source.tzinfo is None or source > observed or observed > observed_before
            or source.astimezone(ZONE).date().isoformat() > day):
        raise ValueError("CAPTURE_SOURCE_TIME_INVALID")
    kind, _ = role.split("/")
    if cutoff := role_cutoff(day, role):
        if source > cutoff:
            raise ValueError("CAPTURE_SOURCE_AFTER_ROLE_CUTOFF")
        if kind == "stage":
            markets = item.get("markets")
            if not isinstance(markets, dict) or not markets:
                raise ValueError("CAPTURE_STAGE_CUTOFF_UNAVAILABLE")
            for market in markets.values():
                if not isinstance(market, dict):
                    raise ValueError("CAPTURE_STAGE_CUTOFF_UNAVAILABLE")
                bound = timestamp(market.get("cutoff_at"), day)
                if not source <= bound <= cutoff:
                    raise ValueError("CAPTURE_SOURCE_AFTER_MARKET_CUTOFF")
    return {"observed_at": item["observed_at"], "source_timestamp": item["source_timestamp"]}


def _member(raw: bytes, day: str, role: str, observed_before: datetime) -> dict:
    return validate_capture_member(_object(raw), day, role, observed_before)


def _staged(folder: Path, pin: str, day: str, before: datetime, allowed: frozenset, *,
            role_filter: frozenset | None = None, earliest: datetime | None = None) -> tuple[dict, dict]:
    index = _object(_read_local(folder, f"{pin}.json", pin))
    refs = index.get("sources")
    owner = index.get("capture_owner")
    if (index.get("schema") != STAGING_SCHEMA or trade_date(index.get("trade_date")) != day
            or index.get("capture_mode") != REAL_CAPTURE or index.get("fixture", False) is not False
            or not safe_record(index) or not isinstance(owner, str) or not OWNER.fullmatch(owner)
            or not isinstance(refs, dict) or not refs or not set(refs) <= allowed):
        raise ValueError("CAPTURE_STAGING_CONTRACT_INVALID")
    members, evidence, size = {}, {}, 0
    for role, ref in refs.items():
        if role_filter is not None and role not in role_filter:
            continue
        if not isinstance(ref, dict) or set(ref) != {"path", "sha256"} or not isinstance(ref["path"], str):
            raise ValueError("CAPTURE_REFERENCE_INVALID")
        raw = _read_local(folder, ref["path"], ref["sha256"])
        size += len(raw)
        if size > PACKAGE_LIMIT:
            raise ValueError("CAPTURE_PACKAGE_TOO_LARGE")
        evidence[role] = {**_member(raw, day, role, before), "sha256": ref["sha256"], "capture_owner": owner}
        age_floor = earliest
        # The provider completes after the current window cutoff and prepares the next slot.
        if age_floor is not None and owner == ZSXQ_CAPTURE_OWNER and role.startswith("research/"):
            age_floor -= timedelta(minutes=50)
        if age_floor is not None and aware_timestamp(evidence[role]["observed_at"]) < age_floor:
            raise ValueError("CAPTURE_MEMBER_PRECEDES_WINDOW")
        members[role] = raw
    return members, evidence


def _open_futu():
    from futu import OpenQuoteContext, ft_logger

    ft_logger.logger.consoleHandler.setLevel(logging.CRITICAL + 1)
    return OpenQuoteContext(host="127.0.0.1", port=11111)


def _futu_time(raw: object, day: str) -> datetime:
    if not isinstance(raw, str):
        raise ValueError("FUTU_NO_UPDATE_TIME")
    point = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZONE)
    if point.strftime("%Y-%m-%d %H:%M:%S") != raw or point.date().isoformat() != day:
        raise ValueError("FUTU_WRONG_UPDATE_DATE")
    return point


def _futu_number(value: object) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("FUTU_NONFINITE_QUOTE")
    return number


def futu_stage_role(start: datetime) -> str | None:
    day = start.date().isoformat()
    for stage in STAGE_CLOCKS:
        role = f"stage/{stage}"
        cutoff = role_cutoff(day, role)
        begin = stage.split("_")[-2] if stage.count("_") == 2 else "0915"
        open_at = timestamp(f"{day}T{begin[:2]}:{begin[2:]}:00+08:00", day)
        if max(open_at, cutoff - timedelta(minutes=15)) <= start <= cutoff:
            return role
    return None


def _futu_stage_row(row: dict, source: dict, market: str, day: str, lower: datetime, upper: datetime) -> dict:
    stamp = _futu_time(row.get("update_time"), day)
    if not lower <= stamp <= upper:
        raise ValueError("FUTU_STAGE_QUOTE_OUTSIDE_WINDOW")
    fields = ("last_price", "open_price", "high_price", "low_price", "prev_close_price")
    values = {key: _futu_number(row.get(key)) for key in fields}
    turnover = _futu_number(row.get("turnover"))
    if min(values.values()) <= 0 or turnover < 0 or not values["low_price"] <= values["last_price"] <= values["high_price"]:
        raise ValueError("FUTU_STAGE_QUOTE_VALUES_INVALID")
    pct = (values["last_price"] / values["prev_close_price"] - 1) * 100
    name = row.get("name")
    return {"symbol": source["symbol"], "name": name if isinstance(name, str) and name else source.get("name"), "market": market,
            "trade_date": day, "available_at": stamp.isoformat(), **values, "pct_chg": pct,
            "current_change_pct": pct, "turnover": turnover,
            "turnover_cny" if market == "A" else "turnover_hkd": turnover,
            "quote_source": "FUTU_OPENAPI_GET_MARKET_SNAPSHOT", "stage_window_complete": False, **SAFE}


def prepare_futu_stage_snapshot(cfg, start: datetime, role: str, *, clock=_now, open_quote=_open_futu) -> dict:
    """Stage a bounded, unadjusted quote observation for the existing native stage owner."""
    from v4_core.publications import NativePublications

    day = start.date().isoformat()
    base = {"role": role, "collector_invoked": False, "capture_performed": False,
            "new_capture_verified": False, "acquisition_mode": "FUTU_OPENAPI_GET_MARKET_SNAPSHOT",
            "history_requests": 0, **SAFE}
    try:
        require_capture_config(cfg, day, roles=frozenset({role}))
        if futu_stage_role(start) != role:
            raise ValueError("FUTU_STAGE_UNSCHEDULED_SCOPE")
        cutoff = role_cutoff(day, role)
        started = timestamp(clock().isoformat(), day)
        if not start <= started <= cutoff + timedelta(seconds=119):
            raise ValueError("FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW")
        lower = max(start - timedelta(seconds=120), cutoff - timedelta(minutes=15))
        publications = NativePublications(cfg.data_dir, cfg.logs_dir)
        pool = publications.read(day, "pool", "d1")
        if not pool:
            raise ValueError("FUTU_STAGE_D1_OWNER_POOL_UNAVAILABLE")
        groups = pool["payload"]["pools"]
        a_scope, source_only = {}, set()
        for group in groups.values():
            if group.get("market") != "A":
                continue
            for item in group["rows"]:
                code = item["symbol"]
                if item.get("stage_selection_eligible") is False or item.get("source_merge_role") == "SOURCE_ONLY":
                    source_only.add(code)
                else:
                    a_scope.setdefault(code, item)
        supplement = publications.read(day, "pool", "d1_stage7")
        supplement_body = supplement["payload"] if supplement else {}
        if (supplement_body.get("schema") == "v4.native_d1_stage7_supplement.v1"
                and supplement_body.get("trade_date") == day
                and supplement_body.get("base_publication_id") == pool["publication_id"]):
            source_only.update(item["symbol"] for item in supplement_body["pool"]["rows"])
        excluded_source_only = len(source_only - a_scope.keys())
        a_rows = list(a_scope.values())[:STAGE_SNAPSHOT_A_LIMIT]
        hk = groups.get("hk_connect_pool") or {}
        hk_binding = hk.get("source_binding") or {}
        hk_scope = {item["symbol"]: item for item in hk.get("rows", []) if item["symbol"].endswith(".HK")
                    and item.get("target_date") in {day, day.replace("-", "")}}
        hk_rows = (list(hk_scope.values()) if hk.get("status") == "READY" and not hk.get("cannot_confirm")
                   and hk_binding.get("role") == "HK_CONNECT_D1_TOP100_0_2" and len(hk_scope) == 100 else [])
        # A-share trading ended before the 15:55 Hong Kong window. The last
        # verified A-stage remains at 15:00 on its own publication.
        candidates = {"HK": hk_rows} if role == "stage/STAGE_1545_1555" else {"A": a_rows, "HK": hk_rows}
        totals = {"A": len(a_scope), "HK": len(hk_rows)}
        for market in candidates:
            candidates[market] = {f"{exchange}.{code}": item for item in candidates[market]
                                  for code, exchange in [item["symbol"].split(".")]
                                  if exchange in {"SH", "SZ", "HK"}}
        if not any(candidates.values()):
            raise ValueError("FUTU_STAGE_NO_ELIGIBLE_D1_CANDIDATES")
        base["collector_invoked"] = True
        ctx = open_quote()
        markets, counts, batches = {}, {}, []
        try:
            for market, wanted in candidates.items():
                rows, seen, rejected = [], set(), 0
                codes = list(wanted)
                for offset in range(0, len(codes), STAGE_SNAPSHOT_BATCH_SIZE):
                    batch = codes[offset:offset + STAGE_SNAPSHOT_BATCH_SIZE]
                    status, frame = ctx.get_market_snapshot(batch)
                    returned = frame.to_dict(orient="records") if status == 0 else []
                    batch_captured = timestamp(clock().isoformat(), day)
                    added = []
                    for row in returned:
                        code = row.get("code")
                        if code not in batch or code in seen:
                            continue
                        seen.add(code)
                        try:
                            added.append(_futu_stage_row(row, wanted[code], market, day, lower, min(cutoff, batch_captured)))
                        except (TypeError, ValueError, OverflowError):
                            rejected += 1
                    rows.extend(added)
                    batches.append({"market": market, "requested": len(batch), "returned": len(returned),
                                    "eligible": len(added), "provider_status": status,
                                    "recorded_at": batch_captured.isoformat(), "eligible_rows_sha256": sha256(json_bytes(added)).hexdigest()})
                counts[market] = {"eligible_d1_rows": totals[market], "requested": len(wanted),
                                  "same_window_verified": len(rows), "out_of_window_or_invalid": rejected}
                if rows:
                    gaps = ["FUTU_SNAPSHOT_ONLY_NO_MINUTE_OR_ORDERBOOK_PROOF"]
                    if market == "HK":
                        gaps.append("HK_SCOPE_IS_D1_MODEL_TOP100_NOT_HK_CONNECT_UNIVERSE")
                    if len(rows) != totals[market]:
                        gaps.append(f"FUTU_STAGE_WINDOW_COVERAGE:{len(rows)}/{totals[market]}")
                    markets[market] = {"status": "PARTIAL", "candidate_rows": rows, "gaps": gaps, **SAFE}
        finally:
            ctx.close()
        base["capture_performed"] = True
        if not markets:
            return {**base, "status": "CANNOT_CONFIRM", "reason": "FUTU_STAGE_NO_QUALIFIED_WINDOW_QUOTES",
                    "market_counts": counts, "batches": batches}
        observed = timestamp(clock().isoformat(), day)
        source_at = max((row["available_at"] for group in markets.values() for row in group["candidate_rows"]),
                        key=aware_timestamp)
        for group in markets.values():
            group["cutoff_at"] = source_at
        member = {"role": role, "trade_date": day, "capture_mode": REAL_CAPTURE, "markets": markets,
                  "observed_at": observed.isoformat(), "source_timestamp": source_at,
                  "upstream_evidence": {"acquisition_mode": base["acquisition_mode"], "batches": batches,
                                        "market_counts": counts, "d1_publication_id": pool["publication_id"],
                                        "a_source_only_excluded_count": excluded_source_only,
                                        "history_requests": 0}, **SAFE}
        validate_capture_member(member, day, role, observed)
        assert_disk_space(cfg.base_dir, cfg.min_free_gib)
        raw = json_bytes(member)
        source_sha = sha256(raw).hexdigest()
        index_raw = json_bytes({"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                                "capture_owner": FUTU_STAGE_CAPTURE_OWNER,
                                "sources": {role: {"path": f"{source_sha}.json", "sha256": source_sha}}, **SAFE})
        pin = sha256(index_raw).hexdigest()
        staged = cfg.data_dir / "native_inputs" / day / "staged"
        with writer_lease(staged, cfg.logs_dir, f"native-futu-stage-{day}-{role.split('/')[1]}"):
            for digest, content in ((source_sha, raw), (pin, index_raw)):
                target = staged / f"{digest}.json"
                if target.exists():
                    _read_local(staged, target.name, digest)
                else:
                    publish_bytes(target, content)
        return {**base, "status": "STAGED", "new_capture_verified": True, "stage_manifest_sha256": pin,
                "source_sha256": source_sha, "market_counts": counts, "snapshot_requests": len(batches),
                "a_source_only_excluded_count": excluded_source_only}
    except (OSError, TypeError, ValueError, KeyError, AttributeError, WriterBusy) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith(("FUTU_", "CAPTURE_")) else type(exc).__name__
        return {**base, "status": "CANNOT_CONFIRM", "reason": reason}


def _quote_coverage(universe_count: int, times: list[datetime | None], supplements: int = 0,
                    supplemented_early: int = 0) -> dict:
    older_updates = sum(point is not None and point.time() < CLOSING_SESSION_START for point in times)
    full_universe = len(times) == universe_count >= MIN_HK_UNIVERSE
    return {
        "universe_count": universe_count,
        "same_date_row_count": len(times),
        "same_date_coverage_status": "READY" if full_universe else "CANNOT_CONFIRM",
        "coverage_status": "READY" if full_universe and older_updates == supplemented_early else "CANNOT_CONFIRM",
        "pre_closing_session_row_count": older_updates,
        "daily_close_attested_count": supplements,
        "pre_closing_session_unattested_count": older_updates - supplemented_early,
    }


def _futu_history_close(ctx, day: str, requested: list[str], *, clock) -> tuple[dict, dict]:
    from futu import AuType, KLType, KL_FIELD

    if not requested:
        return {}, {"requested": 0, "attested": 0, "cannot_confirm": {}}
    code, quota = ctx.get_history_kl_quota(get_detail=False)
    gaps = {}
    if code != 0 or not isinstance(quota, (tuple, list)) or len(quota) < 2 or type(quota[1]) is not int:
        return {}, {"requested": 0, "attested": 0, "cannot_confirm": {"FUTU_HISTORY_QUOTA_UNAVAILABLE": len(requested)}}
    budget = max(0, min(HISTORY_CLOSE_REQUEST_LIMIT, quota[1], len(requested)))
    if budget < len(requested):
        gaps["FUTU_HISTORY_QUOTA_OR_RATE_BOUND"] = len(requested) - budget
    output = {}
    fields = [KL_FIELD.DATE_TIME, KL_FIELD.CLOSE, KL_FIELD.LAST_CLOSE, KL_FIELD.TRADE_VAL]
    for ticker in requested[:budget]:
        code, frame, next_page = ctx.request_history_kline(
            ticker, start=day, end=day, ktype=KLType.K_DAY, autype=AuType.NONE, fields=fields, max_count=1,
        )
        try:
            if code != 0 or next_page:
                raise ValueError("FUTU_HISTORY_REQUEST_UNAVAILABLE")
            records = frame.to_dict(orient="records")
            if len(records) != 1:
                raise ValueError("FUTU_HISTORY_DATE_UNAVAILABLE")
            row = records[0]
            if row.get("code") != ticker or row.get("time_key") != f"{day} 00:00:00":
                raise ValueError("FUTU_HISTORY_DATE_OR_SYMBOL_UNVERIFIED")
            close, prior, amount = (_futu_number(row[key]) for key in ("close", "last_close", "turnover"))
            if min(close, prior) <= 0 or amount < 0:
                raise ValueError("FUTU_HISTORY_VALUES_UNVERIFIED")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            reason = str(exc) if str(exc).startswith("FUTU_") else "FUTU_HISTORY_VALUES_UNVERIFIED"
            gaps[reason] = gaps.get(reason, 0) + 1
            continue
        values = {"code": ticker, "time_key": row["time_key"], "close": close, "pre_close": prior, "amount": amount}
        output[ticker] = {**values, "retrieved_at": clock().astimezone(ZONE).isoformat(),
                          "provider": "FUTU_REQUEST_HISTORY_KLINE", "ktype": "K_DAY", "autype": "NONE",
                          "row_sha256": sha256(json_bytes(values)).hexdigest()}
    return output, {"requested": budget, "attested": len(output), "cannot_confirm": gaps}


def _futu_close(day: str, *, open_quote=_open_futu, clock=_now, history=False) -> tuple[bytes, dict]:
    started = clock().astimezone(ZONE)
    if started.date().isoformat() != day or started.time() < CLOSE_CUTOFF:
        raise ValueError("FUTU_CLOSE_REQUIRES_CURRENT_DAY_AFTER_1610")
    ctx = open_quote()
    try:
        universe, quotes, valid = {}, {}, {}
        for plate in PLATES:
            code, frame = ctx.get_plate_stock(plate)
            if code != 0:
                raise ValueError("FUTU_HK_CONNECT_UNIVERSE_READ_FAILED")
            for row in frame.to_dict(orient="records"):
                ticker = row.get("code")
                if isinstance(ticker, str) and HK_CODE.fullmatch(ticker):
                    universe[ticker] = row.get("stock_name")
            if len(universe) > MAX_HK_UNIVERSE:
                raise ValueError("FUTU_HK_CONNECT_UNIVERSE_LIMIT")
        codes = sorted(universe)
        for start in range(0, len(codes), 200):
            batch = set(codes[start:start + 200])
            code, frame = ctx.get_market_snapshot(sorted(batch))
            if code != 0:
                raise ValueError("FUTU_HK_CONNECT_QUOTE_READ_FAILED")
            for row in frame.to_dict(orient="records"):
                ticker = row.get("code")
                if ticker in batch:
                    if ticker in quotes:
                        raise ValueError("FUTU_HK_CONNECT_DUPLICATE_QUOTE")
                    quotes[ticker] = row
        finished_snapshots = clock().astimezone(ZONE)
        for ticker, row in quotes.items():
            try:
                source_time = _futu_time(row.get("update_time"), day)
                close, previous, amount = (_futu_number(row.get(key))
                                           for key in ("last_price", "prev_close_price", "turnover"))
                if source_time <= finished_snapshots and min(close, previous) > 0 and amount >= 0:
                    valid[ticker] = (source_time, close, previous, amount)
            except (TypeError, ValueError, OverflowError):
                continue
        stale = [ticker for ticker in codes if ticker not in valid or valid[ticker][0].time() < CLOSING_SESSION_START]
        supplements, history_receipt = _futu_history_close(ctx, day, stale, clock=clock) if history else ({}, None)
    finally:
        ctx.close()
    finished = clock().astimezone(ZONE)
    timestamp(finished.isoformat(), day)
    if finished < started:
        raise ValueError("FUTU_CAPTURE_CLOCK_REVERSED")
    rows, times, supplemented_early = [], [], 0
    for ticker in sorted(valid.keys() | supplements.keys()):
        source_time, close, previous, amount = valid.get(ticker, (None, None, None, None))
        quote = quotes.get(ticker, {})
        name = quote.get("name") or universe[ticker]
        row = {"code": ticker, "name": name.strip() if isinstance(name, str) else None, "trade_date": day,
               "close": close, "pre_close": previous, "amount": amount,
               "update_time": quote["update_time"] if source_time else None}
        if evidence := supplements.get(ticker):
            row.update({key: evidence[key] for key in ("close", "pre_close", "amount")})
            row["daily_close_attestation"] = evidence
            supplemented_early += source_time is not None
        rows.append(row)
        times.append(source_time)
    observed_quote_times = [point for point in times if point is not None]
    if not observed_quote_times:
        raise ValueError("FUTU_HK_CONNECT_NO_VALID_SAME_DAY_QUOTES")
    coverage = _quote_coverage(len(universe), times, len(supplements), supplemented_early)
    if coverage["pre_closing_session_unattested_count"]:
        coverage["coverage_gap"] = "FUTU_HK_CLOSE_MEMBER_ATTESTATION_INCOMPLETE"
    details = {"daily_history_capture": history_receipt} if history else {}
    payload = {"trade_date": day, "role": "review/close", "observed_at": finished.isoformat(),
               "source_timestamp": max(observed_quote_times).isoformat(), "capture_mode": REAL_CAPTURE,
               "hk_close_observation": {"provider": "FUTU_OPENAPI", "market": "HK", "plates": list(PLATES),
                                        "query_started_at": started.isoformat(), "universe_codes": codes,
                                        "rows": rows, **coverage, **details}, **SAFE}
    return json_bytes(payload), {**coverage, "provider": "FUTU_OPENAPI", "observed_at": finished.isoformat(),
                                 "source_timestamp": max(observed_quote_times).isoformat(), **details}


def futu_close_review(day: str, source: dict) -> dict:
    """Reuse final HK quote evidence without inventing model or stage coverage."""
    close = source["hk_close_observation"]
    if not isinstance(close, dict):
        raise ValueError("FUTU_CLOSE_BINDING_INVALID")
    captured = timestamp(source.get("observed_at"), day)
    observed = timestamp(close.get("quote_observed_at", source.get("observed_at")), day)
    started = timestamp(close.get("query_started_at"), day)
    if (close.get("provider") != "FUTU_OPENAPI"
            or close.get("market") != "HK" or close.get("plates") != list(PLATES)
            or source.get("capture_mode") != REAL_CAPTURE or started.time() < CLOSE_CUTOFF
            or not started <= observed <= captured):
        raise ValueError("FUTU_CLOSE_BINDING_INVALID")
    universe, rows = close.get("universe_codes"), close.get("rows")
    if (not isinstance(universe, list) or len(universe) > MAX_HK_UNIVERSE
            or not all(isinstance(code, str) and HK_CODE.fullmatch(code) for code in universe)
            or not isinstance(rows, list) or len(universe) != len(set(universe))):
        raise ValueError("FUTU_CLOSE_UNIVERSE_INVALID")
    known, seen, ranked, times = set(universe), set(), [], []
    supplements = supplemented_early = 0
    for row in rows:
        code = row["code"]
        last, prior, amount = (_futu_number(row[key]) for key in ("close", "pre_close", "amount"))
        point = _futu_time(row["update_time"], day) if row.get("update_time") else None
        if evidence := row.get("daily_close_attestation"):
            values = {"code": code, "time_key": f"{day} 00:00:00", "close": last, "pre_close": prior, "amount": amount}
            if (not isinstance(evidence, dict) or evidence.get("provider") != "FUTU_REQUEST_HISTORY_KLINE"
                    or evidence.get("ktype") != "K_DAY" or evidence.get("autype") != "NONE"
                    or any(evidence.get(key) != value for key, value in values.items())
                    or evidence.get("row_sha256") != sha256(json_bytes(values)).hexdigest()
                    or not started <= timestamp(evidence.get("retrieved_at"), day) <= observed
                    or (point is not None and point.time() >= CLOSING_SESSION_START)):
                raise ValueError("FUTU_HISTORY_CLOSE_ATTESTATION_INVALID")
            supplements += 1
            supplemented_early += point is not None
        if point is None and not evidence:
            raise ValueError("FUTU_CLOSE_ROW_NO_SOURCE_TIME")
        if (code not in known or code in seen or trade_date(row["trade_date"]) != day
                or (point is not None and point > observed) or min(last, prior) <= 0 or amount < 0):
            raise ValueError("FUTU_CLOSE_ROW_BINDING_INVALID")
        seen.add(code)
        times.append(point)
        ranked.append({**row, "trade_date": day.replace("-", ""), "pct_chg_close": (last / prior - 1) * 100})
    observed_quote_times = [point for point in times if point is not None]
    source_time = timestamp(close.get("quote_source_timestamp", source.get("source_timestamp")), day)
    if not observed_quote_times or max(observed_quote_times) != source_time:
        raise ValueError("FUTU_CLOSE_SOURCE_TIME_BINDING_INVALID")
    if close.get("universe_count") != len(universe) or close.get("same_date_row_count") != len(rows):
        raise ValueError("FUTU_CLOSE_COVERAGE_BINDING_INVALID")
    coverage = _quote_coverage(len(universe), times, supplements, supplemented_early)
    top = None
    if coverage["coverage_status"] == "READY":
        ranked.sort(key=lambda row: (-row["pct_chg_close"], -row["amount"], row["code"]))
        top = [{**row, "rank": rank} for rank, row in enumerate(ranked[:20], 1)]
    gaps = ["HK_CLOSE_MODEL_POOL_UNAVAILABLE", "HK_CLOSE_STAGE_BINDINGS_UNAVAILABLE"]
    if coverage["same_date_coverage_status"] != "READY":
        gaps.append("HK_CLOSE_QUOTE_UNIVERSE_INCOMPLETE")
    if coverage["pre_closing_session_unattested_count"]:
        gaps.append("FUTU_HK_CLOSE_MEMBER_ATTESTATION_INCOMPLETE")
    return {"trade_date": day, "status": "PARTIAL", "market_reviews": {
        "HK": {"trade_date": day, "status": "PARTIAL", "model_selection_review": {
            "status": "CANNOT_CONFIRM", "close_top20": top, "cannot_confirm": gaps,
            "close_quote_evidence": {**coverage, "status": coverage["coverage_status"],
                                     "ranking_evidence_scope": "POST_CLOSE_FUTU_SNAPSHOT",
                                     "provider": close["provider"], "observed_at": observed.isoformat(),
                                     "source_timestamp": source_time.isoformat()},
        }}
    }, **SAFE}


def collect_native_inputs(cfg: V4Config, day: str, *, staged_pin=None, futu=False, futu_history=False, hkex=False,
                          hkex_issuers=(), hkex_max_documents=48, admit=False,
                          materialize=False, prepare_d1=False, clock=_now, open_quote=_open_futu,
                          staged_roles: frozenset | None = None, earliest_staged_at: datetime | None = None) -> dict:
    from v4_core.runner.workflow_owner import _DROP_CONTRACT, _INGRESS_ROLES, WorkflowOwner

    day = trade_date(day)
    require_capture_config(cfg, day, roles=_INGRESS_ROLES)
    acquire = staged_pin or futu or hkex
    if acquire and materialize and not admit:
        raise ValueError("CAPTURE_MATERIALIZE_REQUIRES_ADMISSION")
    if not acquire and (not materialize or admit):
        raise ValueError("CAPTURE_SOURCE_REQUIRED")
    before = aware_timestamp(clock().isoformat())
    if prepare_d1 and (not staged_pin or futu or hkex or not admit or not materialize or
                       before.date().isoformat() >= day):
        raise ValueError("D1_PREPARATION_REQUIRES_PRIOR_SESSION_STAGED_POOL")
    allowed_roles = frozenset({"pool/d1"}) if prepare_d1 else _INGRESS_ROLES
    asof = before if prepare_d1 else replay_asof(day, before)
    owner = WorkflowOwner(cfg)
    folder = owner.inputs / day
    if not acquire:
        return replay_native_inputs(cfg, day, executed_at=before)
    payloads, evidence, errors = {}, {}, {}
    if staged_pin:
        if not SHA256.fullmatch(staged_pin):
            raise ValueError("CAPTURE_STAGING_DIGEST_INVALID")
        payloads, evidence = _staged(folder / "staged", staged_pin, day, asof, allowed_roles,
                                     role_filter=staged_roles, earliest=earliest_staged_at)
    if futu:
        if "review/close" in payloads:
            raise ValueError("CAPTURE_CLOSE_SOURCE_AMBIGUOUS")
        try:
            raw, receipt = _futu_close(day, open_quote=open_quote, clock=clock, history=futu_history)
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            errors["futu_close"] = str(exc) if str(exc).startswith("FUTU_") else type(exc).__name__
        else:
            payloads["review/close"] = raw
            evidence["review/close"] = {**receipt, "sha256": sha256(raw).hexdigest()}
    if hkex:
        from v4_core.runner.hkex_capture import ROLE, capture_hkex

        if ROLE in payloads:
            raise ValueError("CAPTURE_HKEX_SOURCE_AMBIGUOUS")
        try:
            raw, receipt = capture_hkex(day, issuers=hkex_issuers, max_documents=hkex_max_documents, clock=clock)
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            errors["hkex_announcements"] = str(exc) if str(exc).startswith("HKEX_") else type(exc).__name__
        else:
            payloads[ROLE] = raw
            evidence[ROLE] = {**receipt, "sha256": sha256(raw).hexdigest()}
    needed = staged_roles if staged_roles is not None else allowed_roles - {
        role for role in allowed_roles if role.startswith("observation/")}
    result = {"trade_date": day, "status": "PARTIAL" if payloads else "CANNOT_CONFIRM",
              "capture_mode": REAL_CAPTURE, "sources": evidence, "errors": errors,
              "missing_roles": sorted(needed - payloads.keys()), "materialization": "NOT_RUN",
              "admission": "NOT_RUN", **SAFE}
    if not payloads:
        return result
    export_time = aware_timestamp(clock().isoformat())
    if prepare_d1:
        if export_time.date().isoformat() != before.date().isoformat():
            raise ValueError("D1_PREPARATION_EXECUTION_DATE_CHANGED")
    else:
        replay_asof(day, export_time)
    assert_disk_space(cfg.base_dir, cfg.min_free_gib)
    inbox = folder / "inbox"
    if inbox.resolve() != inbox or (inbox / ".r16-writer.lock").resolve() != inbox / ".r16-writer.lock":
        raise ValueError("CAPTURE_OUTPUT_ESCAPES_ROOT")
    with writer_lease(inbox, cfg.logs_dir, f"native-capture-{day}"):
        refs = {}
        for role, raw in payloads.items():
            digest = sha256(raw).hexdigest()
            relative = f"inbox/payloads/{digest}.json"
            target = folder / relative
            if target.resolve() != target:
                raise ValueError("CAPTURE_OUTPUT_ESCAPES_ROOT")
            if target.exists():
                _read_local(folder, relative, digest)
            else:
                publish_bytes(target, raw)
            refs[role] = {"path": relative, "sha256": digest}
        if any(aware_timestamp(value["observed_at"]) > export_time for value in evidence.values()):
            raise ValueError("CAPTURE_OUTPUT_TIME_IN_FUTURE")
        manifest = json_bytes({"schema": _DROP_CONTRACT, "trade_date": day,
                               "capture_owner": "v4_core.native_capture", "exported_at": export_time.isoformat(),
                               "sources": refs, **SAFE})
        digest = sha256(manifest).hexdigest()
        drop = inbox / f"{digest}.json"
        if drop.resolve() != drop:
            raise ValueError("CAPTURE_OUTPUT_ESCAPES_ROOT")
        if drop.exists():
            _read_local(inbox, drop.name, digest)
        else:
            publish_bytes(drop, manifest)
    result["drop_sha256"] = digest
    result["exported_at"] = export_time.isoformat()
    if admit:
        result["admission"] = owner.admit_input_drop(day, digest, asof=export_time, prepare_d1=prepare_d1)
    if prepare_d1:
        result["materialization"] = owner.prepare_d1(day, asof=export_time)
        result["status"] = result["materialization"]["status"]
        result["execution_mode"] = PREPARED_MODE
    elif materialize:
        replay = replay_native_inputs(cfg, day, executed_at=clock())
        result["materialization"] = replay["materialization"]
        result["missing_roles"] = replay["missing_roles"]
        result["role_states"] = replay["role_states"]
        result["execution_mode"] = replay["execution_mode"]
    return result


def collect_window_inputs(cfg: V4Config, start: datetime, observed: datetime, *, staged_pin: str | None = None) -> dict:
    """Admit already collected, exact-window evidence from the existing staged intake."""
    from v4_core.runner.workflow_owner import _INGRESS_ROLES, role_window

    day, window = start.date().isoformat(), start.strftime("%H%M")
    roles = frozenset(role for role in _INGRESS_ROLES if role_window(role) == window
                      and role != "pool/d1" and not role.startswith("observation/"))
    base = {"collector_invoked": bool(roles), "capture_performed": False, "new_capture_verified": False,
            "trade_date": day, "window": f"{window[:2]}:{window[2:]}", "expected_roles": sorted(roles), **SAFE}
    if not roles:
        return {**base, "status": "NO_ELIGIBLE_CAPTURE_ROLES"}
    try:
        require_capture_config(cfg, day, roles=roles)
        if staged_pin is None:
            folder = cfg.data_dir / "native_inputs" / day / "staged"
            pins = []
            if folder.is_dir():
                for checked, path in enumerate(folder.iterdir(), start=1):
                    if checked > 512:
                        raise ValueError("CAPTURE_WINDOW_INDEX_SEARCH_LIMIT")
                    if (path.suffix != ".json" or not SHA256.fullmatch(path.stem) or path.is_symlink()
                            or not path.is_file() or path.stat().st_size > 64 * 1024):
                        continue
                    try:
                        index = _object(_read_local(folder, path.name, path.stem))
                    except (OSError, ValueError):
                        continue
                    if (index.get("schema") == STAGING_SCHEMA and isinstance(index.get("sources"), dict)
                            and roles.intersection(index["sources"])):
                        pins.append(path.stem)
            if len(pins) > 1:
                raise ValueError("CAPTURE_WINDOW_STAGED_SOURCE_AMBIGUOUS")
            staged_pin = next(iter(pins), None)
        if staged_pin is None:
            return {**base, "status": "CANNOT_CONFIRM", "reason": "CAPTURE_WINDOW_OWNER_DROP_UNAVAILABLE"}
        intake = collect_native_inputs(cfg, day, staged_pin=staged_pin, staged_roles=roles, admit=True,
                                       earliest_staged_at=start - timedelta(minutes=15), clock=lambda: observed)
    except (OSError, ValueError, WriterBusy) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch(r"[A-Z][A-Z0-9_]{3,95}", str(exc)) else type(exc).__name__
        return {**base, "status": "CANNOT_CONFIRM", "reason": reason}
    if intake["admission"] == "NOT_RUN":
        return {**base, "status": "CANNOT_CONFIRM", "reason": "CAPTURE_WINDOW_OWNER_ROLES_ABSENT"}
    return {**base, "status": "PARTIAL" if intake["missing_roles"] else "READY", "acquisition_mode": "OWNER_DROP_ADMISSION",
            "new_capture_verified": True, "stage_manifest_sha256": staged_pin, "sources": intake["sources"],
            "admission": intake["admission"], "missing_roles": intake["missing_roles"]}


def replay_native_inputs(cfg: V4Config, day: str, *, executed_at: datetime,
                         roles: frozenset[str] | None = None) -> dict:
    """Replay only digest-admitted observations without acquiring live data."""
    from v4_core.runner.workflow_owner import _INGRESS_ROLES, _STAGE_DERIVED_ROLES, WorkflowOwner

    day = trade_date(day)
    require_capture_config(cfg, day, roles=_INGRESS_ROLES)
    asof = replay_asof(day, executed_at)
    owner = WorkflowOwner(cfg)
    admitted = owner._manifest(day)
    if not admitted or not set(admitted) <= _INGRESS_ROLES:
        raise ValueError("CAPTURE_REPLAY_REQUIRES_ADMITTED_INPUTS")
    if roles is not None and (not roles or not roles <= _INGRESS_ROLES):
        raise ValueError("CAPTURE_REPLAY_ROLE_UNKNOWN")
    expected = roles if roles is not None else frozenset(
        role for role in _INGRESS_ROLES if not role.startswith("observation/")
    )
    selected = expected if roles is not None else expected | admitted.keys()
    evidence = {}
    for role in sorted(admitted.keys() & selected):
        ref = admitted[role]
        if ref.get("path") != f"inbox/payloads/{ref.get('sha256')}.json":
            raise ValueError("CAPTURE_REPLAY_INPUT_NOT_ADMITTED")
        source, digest = owner._source(day, role, ref, asof)
        evidence[role] = {**validate_capture_member(source, day, role, asof), "sha256": digest}
    derived = (selected & _STAGE_DERIVED_ROLES) - admitted.keys()
    materialized = owner.run_date(day, asof=asof, mode="BACKFILL", roles=frozenset(evidence) | derived,
                                  executed_at=executed_at, derive_missing=True)
    products = {f"{item['kind']}/{item['slot']}": item for item in materialized["publications"]}
    states = {}
    for role in sorted(selected):
        if role not in evidence and role not in products:
            states[role] = {"status": "MISSING_NATIVE_INPUT"}
            if reason := materialized["cannot_confirm"].get(role):
                states[role]["reason"] = reason
        elif role not in products:
            states[role] = {"status": "CANNOT_CONFIRM", "reason": materialized["cannot_confirm"].get(
                role, "WORKFLOW_SLOT_NOT_DUE")}
        else:
            item = products[role]
            record = owner.publications.read(day, item["kind"], item["slot"], publication_id=item["publication_id"])
            states[role] = {"status": owner.product_status(record),
                            "publication_id": item["publication_id"], "execution_mode": record["execution_mode"]}
            if role in derived and record["payload"].get("data_origin") == "NATIVE_STAGE_PUBLICATION":
                states[role]["data_origin"] = record["payload"]["data_origin"]
                states[role]["source_binding"] = record["payload"]["source_binding"]
    missing = sorted(expected - (evidence.keys() | products.keys()))
    complete = bool(expected) and all(states[role]["status"] in {"READY", "READY_EMPTY"} for role in expected)
    return {"trade_date": day, "status": "READY" if complete else "PARTIAL" if products else "CANNOT_CONFIRM",
            "capture_mode": REAL_CAPTURE, "execution_mode": "BACKFILL",
            "executed_at": aware_timestamp(executed_at.isoformat()).isoformat(), "evidence_asof": asof.isoformat(),
            "sources": evidence, "errors": {}, "missing_roles": missing, "role_states": states,
            "admission": "EXISTING_VERIFIED", "materialization": materialized, **SAFE}
