"""Admit exact trusted StageCenter A-share minute rows into the native D-1 scope."""
import csv
from datetime import date, datetime, timedelta
from hashlib import sha256
import io
import json
from math import isfinite
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo

SCHEMA = "v4.r21_stage_a_shared_minute.v1"
ZONE = ZoneInfo("Asia/Shanghai")
SAFE = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
SHA = re.compile(r"[0-9a-f]{64}")
CODE = re.compile(r"(SH|SZ|BJ)\.([0-9]{6})")
STAGES = frozenset({"STAGE_0930_0935", "STAGE_0935_0940", "STAGE_0940_0945", "STAGE_0945_1030",
                    "STAGE_1300_1315", "STAGE_1445_1500"})
MAX_ARTIFACT = 2 * 1024 * 1024
MAX_PACKET = 4 * 1024 * 1024
SOURCE_WAIT = timedelta(seconds=118)
NATIVE_CLAIM = timedelta(seconds=119)


def _require(condition, label):
    if not condition:
        raise ValueError(f"STAGE_A_HANDOFF_{label}")


def _sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _safe(value):
    return all(value.get(field) is False for field in SAFE)


def _time(value, *, row=False):
    point = datetime.fromisoformat(value)
    if row and point.utcoffset() is None:
        return point.replace(tzinfo=ZONE)
    _require(point.utcoffset() is not None, "TIMING_INVALID")
    return point.astimezone(ZONE)


def _window(day, stage):
    _require(date.fromisoformat(day).isoformat() == day and stage in STAGES, "SCOPE_INVALID")
    hour_minute = stage.removeprefix("STAGE_").split("_")
    return tuple(_time(f"{day}T{clock[:2]}:{clock[2:]}:00+08:00") for clock in hour_minute)


def relative_path(day, stage):
    _window(day, stage)
    return f"registered_stage_a/{day}/{stage}.json"


def _market_rows(raw, day, lower, upper, *, partial):
    expected = (upper - lower) // timedelta(minutes=1)
    compact = day.replace("-", "")
    rows, seen, rejected = [], set(), 0
    for item in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")):
        try:
            identity = CODE.fullmatch(item["code"])
            _require(identity and item["trade_date"] == compact and item["temporal_cutoff_safe"] == "True",
                     "ROW_PIT_UNVERIFIED")
            first, last, stamp = (_time(item[field], row=True) for field in ("window_start", "window_end", "update_time"))
            actual = int(item["bar_count"])
            complete = last == upper and actual == expected
            right_open = partial and last == upper - timedelta(minutes=1) and actual == expected - 1
            _require(first == lower + timedelta(minutes=1) and last == stamp and (complete or right_open),
                     "ROW_PIT_UNVERIFIED")
            exchange, code = identity.groups()
            code = f"{code}.{exchange}"
            fields = ("last_price", "open_price", "high_price", "low_price")
            prices = {field: float(item[field]) for field in fields}
            _require(all(isfinite(value) and value > 0 for value in prices.values())
                     and prices["low_price"] <= min(prices["open_price"], prices["last_price"])
                     <= max(prices["open_price"], prices["last_price"]) <= prices["high_price"], "ROW_VALUES_INVALID")
            volume = float(item["volume"])
            _require(isfinite(volume) and volume >= 0, "ROW_VALUES_INVALID")
            turnover = float(item["turnover"]) if item.get("turnover") else None
            _require(turnover is None or isfinite(turnover) and turnover >= 0, "ROW_VALUES_INVALID")
        except (KeyError, TypeError, ValueError):
            if not partial:
                raise
            rejected += 1
            continue
        _require(code not in seen, "DUPLICATE_SYMBOL")
        seen.add(code)
        rows.append({"symbol": code, "market": "A", "trade_date": day,
                     "available_at": stamp.isoformat(), **prices, "volume": volume,
                     **({"turnover": turnover} if turnover is not None and turnover > 0 else {}),
                     "quote_source": "STAGECENTER_PYTDX_HQ", "stage_window_complete": complete,
                     "source_bar_count": actual, "expected_bar_count": expected, **SAFE})
    return rows, rejected


def _verify(packet, day, stage, owner_manifest_sha, now):
    lower, upper = _window(day, stage)
    compact = day.replace("-", "")
    dispatch, raw = packet["owner_dispatch"], packet["raw_receipt"]
    artifact = packet["artifact_raw"].encode()
    _require(packet.get("schema") == SCHEMA and packet.get("trade_date") == day and packet.get("stage_id") == stage
             and _sha(owner_manifest_sha) and packet.get("owner_manifest_sha256") == owner_manifest_sha
             and _safe(packet) and packet.get("RESEARCH_ONLY") is True, "SCOPE_INVALID")
    _require(_safe(dispatch) and dispatch.get("RESEARCH_ONLY") is True
             and dispatch["schema_version"] == "stage_center.runner.receipt.v1" and dispatch["runner"] == "stage_center"
             and dispatch["trade_date"] == compact and dispatch["stage_id"] == stage
             and dispatch["dispatch_mode"] == "NATURAL" and dispatch.get("write_performed") is True
             and bool(dispatch["bundle_id"]) and _sha(packet.get("owner_dispatch_sha256")), "DISPATCH_INVALID")
    provided = _time(packet["provided_at"])
    _require(upper <= _time(dispatch["recorded_at"]) <= provided <= now < upper + NATIVE_CLAIM,
             "TIMING_INVALID")
    timing = dispatch["end_to_end_deadline"]
    wake = timing["original_wake"]
    a_raw = _time(timing["a_raw_available_at"])
    _require(timing["final_receipt"]["receipt_durable"] is True
             and wake.get("evaluated_at_is_synthetic") is False and wake.get("trade_date") == compact
             and upper <= _time(wake["wall_time_utc"]) <= a_raw <= _time(dispatch["recorded_at"]),
             "DISPATCH_PIT_UNVERIFIED")
    partial = raw["status"] == "PARTIAL_WITH_ROWS"
    declared_cutoff = _time(f"{day}T{raw['cutoff_at']}+08:00")
    allowance = 5 if upper.strftime("%H%M") in {"0935", "0940", "0945"} else 0
    _require(_safe(raw) and raw["trade_date"] == compact and raw["stage_id"] == stage
             and raw["market"] == "A_SHARE" and raw["role"] == stage.replace("STAGE_", "A_SHARE_1MIN_STAGE_", 1)
             and raw["owner"] == "stage_center" and raw["source_id"] == "pytdx_hq"
             and ((partial and raw["temporal_cutoff_safe"] is False)
                  or (raw["status"] == "READY" and raw["temporal_cutoff_safe"] is True))
             and upper <= declared_cutoff <= upper + timedelta(seconds=allowance) and bool(raw["run_id"])
             and _sha(raw["manifest_sha256"]) and _sha(packet.get("raw_receipt_sha256")),
             "RAW_PIT_UNVERIFIED")
    _require(0 < len(artifact) <= MAX_ARTIFACT and sha256(artifact).hexdigest() == raw["artifact_sha256"]
             and packet["bundle_binding"]["artifact_sha256"] == raw["artifact_sha256"]
             and packet["bundle_binding"]["raw_receipt_sha256"] == packet["raw_receipt_sha256"]
             and packet["bundle_binding"]["run_id"] == raw["run_id"]
             and _sha(packet["bundle_binding"]["bundle_receipt_sha256"]),
             "ARTIFACT_SHA_MISMATCH")
    rows, rejected = _market_rows(artifact, day, lower, upper, partial=partial)
    _require(0 < len(rows) <= len(rows) + rejected == raw["row_count"] <= raw["requested_rows"] <= 2500,
             "COUNT_INVALID")
    if not partial:
        _require(len(rows) == raw["requested_rows"] and timing["deadline_met"] is True
                 and timing["natural_verified"] is True, "RAW_READY_TIMING_UNVERIFIED")
    return rows, {"raw_artifact_sha256": raw["artifact_sha256"], "raw_receipt_sha256": packet["raw_receipt_sha256"],
                  "manifest_sha256": raw["manifest_sha256"], "dispatch_sha256": packet["owner_dispatch_sha256"],
                  "raw_run_id": raw["run_id"], "source_owner_manifest_sha256": owner_manifest_sha,
                  "bundle_id": dispatch["bundle_id"], "capture_through": upper.isoformat(),
                  "bundle_receipt_sha256": packet["bundle_binding"]["bundle_receipt_sha256"],
                  "source_declared_cutoff": declared_cutoff.isoformat(), "raw_available_at": a_raw.isoformat(),
                  "shared_aggregate_pit": raw["temporal_cutoff_safe"], "rejected_rows": rejected,
                  "shared_requested_rows": raw["requested_rows"], "shared_raw_rows": raw["row_count"],
                  "delivered_at": provided.isoformat()}


def build_stage_packet(dispatch, raw, original_dispatch_sha, raw_receipt_sha, artifact, bundle, bundle_sha, *,
                       day, stage, owner_manifest_sha, now):
    # Keep signed identity and timing fields only; the original receipt stays with its producer.
    _window(day, stage)
    timing = dispatch["end_to_end_deadline"]
    original = {key: dispatch[key] for key in ("trade_date", "stage_id", "runner", "schema_version", "dispatch_mode",
                "recorded_at", "RESEARCH_ONLY", "write_performed", "bundle_id", *SAFE)}
    _require(_safe(bundle) and bundle["owner"] == "stage_center" and bundle["trade_date"] == day.replace("-", "")
             and bundle["stage_id"] == stage and bundle["bundle_id"] == dispatch["bundle_id"], "BUNDLE_IDENTITY_INVALID")
    binding = bundle["markets"]["A_SHARE"]
    _require(binding["manifest_sha256"] == raw["manifest_sha256"], "BUNDLE_MANIFEST_UNBOUND")
    original["end_to_end_deadline"] = {key: timing[key] for key in ("deadline_met", "natural_verified")}
    original["end_to_end_deadline"]["final_receipt"] = {"receipt_durable": timing["final_receipt"]["receipt_durable"]}
    events = timing["events"]
    wakes = [event for event in events if event.get("phase") == "SCHEDULER_WAKE"]
    raw_events = [event for event in events if event.get("phase") == "RAW_PUBLISH_COMPLETED"
                  and event.get("market") == "A_SHARE"]
    _require(len(wakes) == len(raw_events) == 1, "ORIGINAL_TIMING_TRACE_UNBOUND")
    original["end_to_end_deadline"]["original_wake"] = {
        name: wakes[0][name] for name in ("trade_date", "evaluated_at_is_synthetic", "wall_time_utc")}
    original["end_to_end_deadline"]["a_raw_available_at"] = raw_events[0]["wall_time_utc"]
    raw_keys = ("trade_date", "stage_id", "market", "run_id", "role", "owner", "source_id", "status", "requested_rows",
                "row_count", "cutoff_at", "temporal_cutoff_safe", "artifact_sha256", "manifest_sha256", *SAFE)
    packet = {"schema": SCHEMA, "trade_date": day, "stage_id": stage, "RESEARCH_ONLY": True, **SAFE,
              "owner_manifest_sha256": owner_manifest_sha, "provided_at": now.isoformat(), "owner_dispatch": original,
              "owner_dispatch_sha256": original_dispatch_sha, "raw_receipt_sha256": raw_receipt_sha,
               "raw_receipt": {key: raw[key] for key in raw_keys}, "artifact_raw": artifact.decode("utf-8"),
              "bundle_binding": {"artifact_sha256": binding["artifact_sha256"], "run_id": binding["run_id"],
                                 "raw_receipt_sha256": binding["receipt_sha256"], "bundle_receipt_sha256": bundle_sha}}
    _verify(packet, day, stage, owner_manifest_sha, now)
    return packet


def stage_group_for_d1(packet, *, day, stage, owner_manifest_sha, now, d1):
    accepted, proof = _verify(packet, day, stage, owner_manifest_sha, now)
    rows = []
    for value in accepted:
        original = d1.get(value["symbol"])
        if original:
            rows.append({**value, "name": original.get("name"), "pool_score": original.get("pool_score"),
                         "pool_rank": original.get("pool_rank")})
    if not rows:
        raise ValueError("STAGE_A_HANDOFF_D1_OVERLAP_EMPTY")
    gaps = [] if len(rows) == len(d1) else [f"STAGE_A_HANDOFF_NATIVE_D1_COVERAGE:{len(rows)}/{len(d1)}"]
    if not proof["shared_aggregate_pit"]:
        gaps.append("STAGE_A_HANDOFF_SHARED_AGGREGATE_PARTIAL")
    return {"status": "PARTIAL_WITH_ROWS" if gaps else "READY", "candidate_rows": rows,
            "cutoff_at": proof["capture_through"], "gaps": gaps, **SAFE}, proof


def read_packet(root, day, stage):
    path = Path(root) / relative_path(day, stage)
    _require(path.resolve() == path, "MAILBOX_PATH_INVALID")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                 and not info.st_mode & 0o022 and info.st_size <= MAX_PACKET, "MAILBOX_PATH_INVALID")
        raw = handle.read(MAX_PACKET + 1)
    _require(0 < len(raw) <= MAX_PACKET, "MAILBOX_PATH_INVALID")
    return json.loads(raw)


def owner_pin(day, stage):
    if stage not in STAGES or not (setting := os.environ.get("V4_R21_STAGE_A_SCOPE")):
        return None
    scope = json.loads(setting)
    validate_registration(scope)
    return scope["owner_manifest_sha256"] if stage in scope["stages"] and _window(day, stage)[1] > _time(scope["effective_at"]) else None


def validate_registration(scope):
    _require(isinstance(scope, dict) and set(scope) == {"stages", "owner_manifest_sha256", "effective_at"}
             and _sha(scope["owner_manifest_sha256"]) and isinstance(scope["stages"], list)
             and 0 < len(scope["stages"]) == len(set(scope["stages"])) and set(scope["stages"]) <= STAGES,
             "REGISTRATION_INVALID")
    _time(scope["effective_at"])


def await_stage_group(root, day, stage, pin, d1, clock):
    """Collect the existing HK snapshot first, then wait inside the native lease."""
    from time import monotonic, sleep

    _, upper = _window(day, stage)
    end = upper + SOURCE_WAIT
    budget = max(0, min(SOURCE_WAIT.total_seconds(), (end - clock()).total_seconds()))
    deadline = monotonic() + budget
    while (now := clock()) < end and (remaining := deadline - monotonic()) > 0:
        try:
            packet = read_packet(root, day, stage)
        except FileNotFoundError:
            sleep(min(0.1, remaining))
            continue
        return stage_group_for_d1(packet, day=day, stage=stage, owner_manifest_sha=pin, now=clock(), d1=d1)
    raise LookupError("STAGE_A_HANDOFF_OWNER_RECEIPT_UNAVAILABLE_IN_WINDOW")
