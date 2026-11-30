"""Bounded acquisition for the existing native workflow owner."""
from __future__ import annotations

from datetime import datetime, time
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
from v4_core.contracts.workflows import SAFE, SHA256, STAGE_CLOCKS, ZONE, safe_record, timestamp
from v4_core.runner.native_capture_scope import require_capture_config
from v4_core.runner.state import json_bytes, publish_bytes, writer_lease

STAGING_SCHEMA = "v4.native_capture_staging.v1"
REAL_CAPTURE = "REAL_OBSERVATION"
PLATES = ("HK.GangGuTong", "HK.LIST1922")
CLOSE_CUTOFF = time(16, 10)
CLOSING_SESSION_START = time(16, 0)
MEMBER_LIMIT = 8 * 1024 * 1024
PACKAGE_LIMIT = 64 * 1024 * 1024
MAX_HK_UNIVERSE = 1800
MIN_HK_UNIVERSE = 600
HK_CODE = re.compile(r"HK\.[0-9]{5}\Z")
OWNER = re.compile(r"[A-Za-z0-9._-]{1,80}\Z")


def _now() -> datetime:
    return datetime.now(ZONE)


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
    observed = timestamp(item.get("observed_at"), day)
    try:
        source = datetime.fromisoformat(item["source_timestamp"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("CAPTURE_SOURCE_TIME_INVALID") from exc
    if (source.tzinfo is None or source > observed or observed > observed_before
            or source.astimezone(ZONE).date().isoformat() > day):
        raise ValueError("CAPTURE_SOURCE_TIME_INVALID")
    kind, slot = role.split("/")
    cutoff_clock = STAGE_CLOCKS.get(slot) if kind == "stage" else None
    if role == "pool/d1":
        cutoff_clock = "09:25"
    elif role == "review/close":
        cutoff_clock = "21:15"
    elif kind in {"preopen", "research", "manager", "review"} and slot.isdecimal():
        cutoff_clock = f"{slot[:2]}:{slot[2:]}"
    if cutoff_clock:
        cutoff = datetime.fromisoformat(f"{day}T{cutoff_clock}:00+08:00")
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


def _staged(folder: Path, pin: str, day: str, before: datetime, allowed: frozenset) -> tuple[dict, dict]:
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
        if not isinstance(ref, dict) or set(ref) != {"path", "sha256"} or not isinstance(ref["path"], str):
            raise ValueError("CAPTURE_REFERENCE_INVALID")
        raw = _read_local(folder, ref["path"], ref["sha256"])
        size += len(raw)
        if size > PACKAGE_LIMIT:
            raise ValueError("CAPTURE_PACKAGE_TOO_LARGE")
        evidence[role] = {**_member(raw, day, role, before), "sha256": ref["sha256"], "capture_owner": owner}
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


def _quote_coverage(universe_count: int, times: list[datetime]) -> dict:
    older_updates = sum(point.time() < CLOSING_SESSION_START for point in times)
    full_universe = len(times) == universe_count >= MIN_HK_UNIVERSE
    return {
        "universe_count": universe_count,
        "same_date_row_count": len(times),
        "same_date_coverage_status": "READY" if full_universe else "CANNOT_CONFIRM",
        "coverage_status": "READY" if full_universe and not older_updates else "CANNOT_CONFIRM",
        "pre_closing_session_row_count": older_updates,
    }


def _futu_close(day: str, *, open_quote=_open_futu, clock=_now) -> tuple[bytes, dict]:
    started = clock().astimezone(ZONE)
    if started.date().isoformat() != day or started.time() < CLOSE_CUTOFF:
        raise ValueError("FUTU_CLOSE_REQUIRES_CURRENT_DAY_AFTER_1610")
    ctx = open_quote()
    try:
        universe, quotes = {}, {}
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
    finally:
        ctx.close()
    finished = clock().astimezone(ZONE)
    timestamp(finished.isoformat(), day)
    if finished < started:
        raise ValueError("FUTU_CAPTURE_CLOCK_REVERSED")
    rows, times = [], []
    for ticker, row in sorted(quotes.items()):
        try:
            source_time = _futu_time(row.get("update_time"), day)
            close, previous, amount = (_futu_number(row.get(key)) for key in ("last_price", "prev_close_price", "turnover"))
            if source_time > finished or min(close, previous) <= 0 or amount < 0:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        times.append(source_time)
        name = row.get("name") or universe[ticker]
        rows.append({"code": ticker, "name": name.strip() if isinstance(name, str) else None,
                     "trade_date": day, "close": close, "pre_close": previous, "amount": amount,
                     "update_time": row["update_time"]})
    if not times:
        raise ValueError("FUTU_HK_CONNECT_NO_VALID_SAME_DAY_QUOTES")
    coverage = _quote_coverage(len(universe), times)
    if coverage["pre_closing_session_row_count"]:
        coverage["coverage_gap"] = "FUTU_HK_CLOSE_MEMBER_ATTESTATION_INCOMPLETE"
    payload = {"trade_date": day, "role": "review/close", "observed_at": finished.isoformat(),
               "source_timestamp": max(times).isoformat(), "capture_mode": REAL_CAPTURE,
               "hk_close_observation": {"provider": "FUTU_OPENAPI", "market": "HK", "plates": list(PLATES),
                                        "query_started_at": started.isoformat(), "universe_codes": codes,
                                        "rows": rows, **coverage}, **SAFE}
    return json_bytes(payload), {**coverage, "provider": "FUTU_OPENAPI", "observed_at": finished.isoformat(),
                                 "source_timestamp": max(times).isoformat()}


def futu_close_review(day: str, source: dict) -> dict:
    """Reuse final HK quote evidence without inventing model or stage coverage."""
    close = source["hk_close_observation"]
    if not isinstance(close, dict):
        raise ValueError("FUTU_CLOSE_BINDING_INVALID")
    observed = timestamp(source.get("observed_at"), day)
    started = timestamp(close.get("query_started_at"), day)
    if (close.get("provider") != "FUTU_OPENAPI"
            or close.get("market") != "HK" or close.get("plates") != list(PLATES)
            or source.get("capture_mode") != REAL_CAPTURE or started.time() < CLOSE_CUTOFF
            or not started <= observed):
        raise ValueError("FUTU_CLOSE_BINDING_INVALID")
    universe, rows = close.get("universe_codes"), close.get("rows")
    if (not isinstance(universe, list) or len(universe) > MAX_HK_UNIVERSE
            or not all(isinstance(code, str) and HK_CODE.fullmatch(code) for code in universe)
            or not isinstance(rows, list) or len(universe) != len(set(universe))):
        raise ValueError("FUTU_CLOSE_UNIVERSE_INVALID")
    known, seen, ranked, times = set(universe), set(), [], []
    for row in rows:
        code = row["code"]
        last, prior, amount = (_futu_number(row[key]) for key in ("close", "pre_close", "amount"))
        point = _futu_time(row.get("update_time"), day)
        if (code not in known or code in seen or trade_date(row["trade_date"]) != day
                or point > observed or min(last, prior) <= 0 or amount < 0):
            raise ValueError("FUTU_CLOSE_ROW_BINDING_INVALID")
        seen.add(code)
        times.append(point)
        ranked.append({**row, "trade_date": day.replace("-", ""), "pct_chg_close": (last / prior - 1) * 100})
    if not times or max(times) != timestamp(source.get("source_timestamp"), day):
        raise ValueError("FUTU_CLOSE_SOURCE_TIME_BINDING_INVALID")
    if close.get("universe_count") != len(universe) or close.get("same_date_row_count") != len(rows):
        raise ValueError("FUTU_CLOSE_COVERAGE_BINDING_INVALID")
    coverage = _quote_coverage(len(universe), times)
    top = None
    if coverage["coverage_status"] == "READY":
        ranked.sort(key=lambda row: (-row["pct_chg_close"], -row["amount"], row["code"]))
        top = [{**row, "rank": rank} for rank, row in enumerate(ranked[:20], 1)]
    gaps = ["HK_CLOSE_MODEL_POOL_UNAVAILABLE", "HK_CLOSE_STAGE_BINDINGS_UNAVAILABLE"]
    if coverage["same_date_coverage_status"] != "READY":
        gaps.append("HK_CLOSE_QUOTE_UNIVERSE_INCOMPLETE")
    if coverage["pre_closing_session_row_count"]:
        gaps.append("FUTU_HK_CLOSE_MEMBER_ATTESTATION_INCOMPLETE")
    return {"trade_date": day, "status": "PARTIAL", "market_reviews": {
        "HK": {"trade_date": day, "status": "PARTIAL", "model_selection_review": {
            "status": "CANNOT_CONFIRM", "close_top20": top, "cannot_confirm": gaps,
            "close_quote_evidence": {**coverage, "status": coverage["coverage_status"],
                                     "provider": close["provider"], "observed_at": source["observed_at"],
                                     "source_timestamp": source["source_timestamp"]},
        }}
    }, **SAFE}


def collect_native_inputs(cfg: V4Config, day: str, *, staged_pin=None, futu=False, admit=False,
                          materialize=False, clock=_now, open_quote=_open_futu) -> dict:
    from v4_core.runner.workflow_owner import _DROP_CONTRACT, _INGRESS_ROLES, WorkflowOwner

    day = trade_date(day)
    require_capture_config(cfg, day, roles=_INGRESS_ROLES)
    acquire = staged_pin or futu
    if acquire and materialize and not admit:
        raise ValueError("CAPTURE_MATERIALIZE_REQUIRES_ADMISSION")
    if not acquire and (not materialize or admit):
        raise ValueError("CAPTURE_SOURCE_REQUIRED")
    before = clock().astimezone(ZONE)
    timestamp(before.isoformat(), day)
    owner = WorkflowOwner(cfg)
    folder = owner.inputs / day
    needed = {role for role in _INGRESS_ROLES if not role.startswith("observation/")}
    if not acquire:
        admitted = owner._manifest(day)
        if not admitted or not set(admitted) <= _INGRESS_ROLES:
            raise ValueError("CAPTURE_REPLAY_REQUIRES_ADMITTED_INPUTS")
        evidence = {}
        for role, ref in admitted.items():
            source, digest = owner._source(day, role, ref, before)
            if ref.get("path") != f"inbox/payloads/{digest}.json":
                raise ValueError("CAPTURE_REPLAY_INPUT_NOT_ADMITTED")
            evidence[role] = {**_member(json_bytes(source), day, role, before), "sha256": digest}
        return {"trade_date": day, "status": "PARTIAL", "capture_mode": REAL_CAPTURE,
                "sources": evidence, "errors": {}, "missing_roles": sorted(needed - evidence.keys()),
                "admission": "EXISTING_VERIFIED", "materialization": owner.run_date(day, asof=before, mode="BACKFILL"),
                **SAFE}
    payloads, evidence, errors = {}, {}, {}
    if staged_pin:
        if not SHA256.fullmatch(staged_pin):
            raise ValueError("CAPTURE_STAGING_DIGEST_INVALID")
        payloads, evidence = _staged(folder / "staged", staged_pin, day, before, _INGRESS_ROLES)
    if futu:
        if "review/close" in payloads:
            raise ValueError("CAPTURE_CLOSE_SOURCE_AMBIGUOUS")
        try:
            raw, receipt = _futu_close(day, open_quote=open_quote, clock=clock)
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            errors["futu_close"] = str(exc) if str(exc).startswith("FUTU_") else type(exc).__name__
        else:
            payloads["review/close"] = raw
            evidence["review/close"] = {**receipt, "sha256": sha256(raw).hexdigest()}
    result = {"trade_date": day, "status": "PARTIAL" if payloads else "CANNOT_CONFIRM",
              "capture_mode": REAL_CAPTURE, "sources": evidence, "errors": errors,
              "missing_roles": sorted(needed - payloads.keys()), "materialization": "NOT_RUN",
              "admission": "NOT_RUN", **SAFE}
    if not payloads:
        return result
    export_time = clock().astimezone(ZONE)
    timestamp(export_time.isoformat(), day)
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
        if any(timestamp(value["observed_at"], day) > export_time for value in evidence.values()):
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
        result["admission"] = owner.admit_input_drop(day, digest, asof=export_time)
    if materialize:
        result["materialization"] = owner.run_date(day, asof=clock().astimezone(ZONE), mode="BACKFILL")
    return result
