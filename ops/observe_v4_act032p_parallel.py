"""Read-only, date-locked 8873/18874 availability evidence for 2026-12-03."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from time import monotonic
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")
DAY = "2026-12-03"
SIGNAL = "20261203"
NEXT_SESSION = "20261204"
EXPECTED_US_SESSION = "20261202"
WINDOWS = ("06:30", "13:00", "13:15", "15:30", "15:40", "15:55", "16:00", "16:10", "21:15", "21:22")
PORTS = (8873, 18874)
MAX_BYTES = 2_000_000
TIMEOUT_SECONDS = 8
IDENTITY_ROUTE = "/api/v4/runtime-graph/frontend-build"
RESEARCH_BOUNDARY = {
    "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
    "orders_sent": False, "production_switch": "NO_GO",
}
ACTIONS = {
    "us_close": ("research_date", "target_date", "target_trade_date"),
    "stage": ("trade_date", "date", "target_date"),
    "daily_product": ("data_date", "date", "trade_date"),
    "top200": ("source_date", "data_date"),
    "d1": ("selected_date", "requested_date", "trade_date", "date"),
    "tasks": ("business_date", "date", "trade_date"),
}
COMPARABLE_COUNTS = {
    "stage": ("selected_a_rows", "selected_hk_rows", "selected_total_rows"),
    "top200": ("top200_count",),
    "d1": ("unified_row_count", "a_all_pool_row_count", "a_source_only_row_count"),
}
SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,150}\Z")


def clock():
    return datetime.now(BEIJING)


def admitted_window(start):
    if start.tzinfo is None:
        return None
    start = start.astimezone(BEIJING)
    if start.date().isoformat() != DAY:
        return None
    for slot in WINDOWS:
        hour, minute = map(int, slot.split(":"))
        scheduled = start.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if timedelta(0) <= start - scheduled < timedelta(seconds=90):
            return slot
    return None


def request_plan(slot, baseline=False):
    day = EXPECTED_US_SESSION if baseline else SIGNAL
    next_session = SIGNAL if baseline else NEXT_SESSION
    iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    plan = {"tasks": (f"/api/v4/tasks/status?date={day}", day)}
    if slot == "06:30" or baseline:
        plan["us_close"] = (f"/api/v4/research/us-market?research_date={day}", day)
        plan["d1"] = (f"/api/v4/preselection-pools?date={day}&limit=10", day)
    if slot.startswith("13:") or baseline:
        plan["stage"] = (f"/api/v4/workbench/stage?date={day}&stage=STAGE_1300_1315&limit=20", day)
    if slot.startswith(("15:", "16:")) or baseline:
        plan["daily_product"] = (f"/api/v4/research/a-share/daily-product?date={day}&symbol=603345.SH", day)
        plan["top200"] = (f"/api/v4/research/workbench/days/{iso}/top200", day)
    if slot.startswith("21:") or baseline:
        plan["d1"] = (f"/api/v4/preselection-pools?date={next_session}&limit=10", next_session)
    return plan


def read_json(port, route):
    start = monotonic()
    evidence = {"route": route, "http_status": None, "observed_at": clock().isoformat()}
    connection = HTTPConnection("127.0.0.1", port, timeout=TIMEOUT_SECONDS)
    try:
        connection.request("GET", route, headers={"Accept": "application/json", "Connection": "close"})
        response = connection.getresponse()
        evidence["http_status"] = response.status
        if response.status != 200:
            evidence["transport"] = "HTTP_NON_200"
            return evidence, None
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            evidence["transport"] = "BODY_LIMIT"
            return evidence, None
        evidence.update(body_bytes=len(data), body_sha256=sha256(data).hexdigest())
        document = json.loads(data)
        if type(document) is not dict:
            evidence["transport"] = "JSON_NOT_OBJECT"
            return evidence, None
        evidence["transport"] = "OK"
        return evidence, document
    except (OSError, HTTPException, UnicodeError, ValueError, RecursionError) as error:
        evidence.update(transport="READ_FAILED", error_type=type(error).__name__)
        return evidence, None
    finally:
        evidence["elapsed_ms"] = round((monotonic() - start) * 1000, 1)
        connection.close()


def token(value):
    return value if isinstance(value, str) and SAFE_TOKEN.fullmatch(value) else None


def compact_date(value):
    if type(value) not in (int, str):
        return None
    value = str(value)
    return value.replace("-", "") if re.fullmatch(r"[0-9]{4}-?[0-9]{2}-?[0-9]{2}", value) else None


def number(value):
    return value if type(value) is int and value >= 0 else None


def rows_length(value):
    return len(value) if isinstance(value, list) else None


def rows_signature(rows):
    if not isinstance(rows, list):
        return None
    symbols = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        symbol = token(row.get("symbol") or row.get("code") or row.get("ts_code"))
        if not symbol:
            return None
        symbols.append(symbol.upper())
    return sha256("\n".join(sorted(set(symbols))).encode()).hexdigest()


def safety_state(body):
    if any(body.get(k) != RESEARCH_BOUNDARY[k] for k in RESEARCH_BOUNDARY if k in body):
        return "FLAG_MISMATCH"
    required = ("production_allowed", "buy_gate_updated", "orders_sent")
    return "VERIFIED_FALSE_FLAGS" if all(body.get(k) is False for k in required) else "NOT_EXPOSED"


def payload_identity(body):
    keys = (
        "api_release_id", "api_manifest_sha256", "candidate_commit_sha", "release_manifest_sha256",
        "bundle_sha256", "publication_id", "run_id", "source_generation", "source_sha256",
        "input_sha256", "product_version", "stage_id",
    )
    matched = {key: value for key in keys if (value := token(body.get(key)))}
    if type(body.get("pid")) is int:
        matched["pid"] = body["pid"]
    return matched


def task_status(body, slot):
    nodes = body.get("timeline_nodes")
    if not isinstance(nodes, list):
        return None
    # Both runtime schemas expose a visible schedule. Legacy values omit colons.
    minute = slot.replace(":", "")
    matched = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        schedule = node.get("schedule_time") or node.get("planned_time")
        if not isinstance(schedule, str) or not re.fullmatch(r"[0-9:/]{1,120}", schedule):
            continue
        if minute not in schedule.replace(":", "").split("/"):
            continue
        matched.append({key: value for key in (
            "node_id", "slot_id", "status", "run_id", "result_code", "finished_at"
        ) if (value := token(node.get(key)))})
    return matched


def facts(name, body, expected_date, slot):
    date_fields = {
        key: value for key in ACTIONS[name] if (value := compact_date(body.get(key))) is not None
    }
    date_status = (
        "UNKNOWN" if not date_fields else
        "MATCH" if set(date_fields.values()) == {expected_date} else "MISMATCH"
    )
    status = token(body.get("status") or body.get("data_status"))
    result = {
        "date_expected": expected_date, "date_fields": date_fields, "date_status": date_status,
        "payload_status": status, "identity": payload_identity(body), "safety": safety_state(body),
        "source_missing_notice_count": rows_length(body.get("cannot_confirm")), "rows": {},
    }
    for key in COMPARABLE_COUNTS.get(name, ()):
        result["rows"][key] = number(body.get(key))
    for key in ("rows", "items", "unified_rows", "a_all_pool_rows", "quotes", "proxy_quotes", "top200"):
        if key in body:
            result["rows"][f"{key}_returned"] = rows_length(body[key])
    if name == "top200":
        result["rows"]["top200_count"] = rows_length(body.get("top200"))
        result["symbol_set_sha256"] = rows_signature(body.get("top200"))
    if name == "daily_product" and isinstance(body.get("row"), dict):
        result["rows"]["rows_returned"] = 1
    if name == "us_close":
        result["us_session_date"] = compact_date(body.get("us_session_date"))
        expected_close = "20261201" if expected_date == EXPECTED_US_SESSION else EXPECTED_US_SESSION
        result["expected_us_session_date"] = expected_close
        result["us_session_status"] = (
            "UNKNOWN" if result["us_session_date"] is None else
            "MATCH" if result["us_session_date"] == expected_close else "MISMATCH"
        )
    if name == "tasks":
        compared_slot = "21:15" if slot == "21:22" else slot
        result["slot_nodes"] = task_status(body, compared_slot)
        runtime = body.get("runtime_identity")
        if isinstance(runtime, dict):
            result["reported_runtime_identity"] = payload_identity(runtime)
    if name == "stage":
        result["market_status"] = {}
        summaries = body.get("market_summaries")
        if isinstance(summaries, dict):
            for market in ("A", "HK"):
                summary = summaries.get(market)
                if isinstance(summary, dict):
                    result["market_status"][market] = token(summary.get("status"))
    result["zero_count_fields"] = sorted(key for key, value in result["rows"].items() if value == 0)
    result["unknown_count_fields"] = sorted(key for key, value in result["rows"].items() if value is None)
    return result


def collect_route(port, route, expected_date, name, slot, reader):
    if port == 8873 and name == "d1":
        # This legacy GET may create an import lock while recovering a pool.
        return {
            "route": route, "http_status": None, "observed_at": clock().isoformat(),
            "transport": "NOT_RUN", "reason": "LEGACY_D1_GET_MAY_WRITE_IMPORT_LOCK",
            "date_expected": expected_date, "date_status": "UNKNOWN", "rows": {},
        }
    transport, body = reader(port, route)
    if body is None:
        return {**transport, "date_expected": expected_date, "date_status": "UNKNOWN", "rows": {}}
    return {**transport, **facts(name, body, expected_date, slot)}


def serving_identity(port, reader):
    transport, body = reader(port, IDENTITY_ROUTE)
    identity = payload_identity(body or {})
    transport["identity"] = identity
    transport["status"] = (
        "OBSERVED" if transport["transport"] == "OK" and identity.get("api_release_id") else "UNKNOWN"
    )
    transport["safety"] = safety_state(body or {})
    if port == 18874 and identity.get("candidate_commit_sha"):
        transport["candidate_role"] = (
            "REQUESTED_CANDIDATE" if identity["candidate_commit_sha"].startswith("17f7dfe5e405")
            else "DIFFERENT_SERVING_CANDIDATE"
        )
    return transport


def collect_port(port, plan, slot, reader):
    # Independent work is bounded across ports, avoiding serial-window skew.
    before = serving_identity(port, reader)
    samples = {
        name: collect_route(port, route, expected, name, slot, reader)
        for name, (route, expected) in plan.items()
    }
    after = serving_identity(port, reader)
    same = "UNKNOWN"
    if before["status"] == after["status"] == "OBSERVED":
        same = "MATCH" if before["identity"] == after["identity"] else "MISMATCH"
    return {
        "runtime_before": before, "runtime_after": after, "runtime_identity_consistency": same,
        "http_or_transport_errors": sum(
            row["transport"] not in {"OK", "NOT_RUN"} for row in (*samples.values(), before, after)
        ),
        "intentional_skipped_routes": [name for name, row in samples.items() if row["transport"] == "NOT_RUN"],
        "samples": samples,
    }


def compare_tracks(left, right):
    comparison = {}
    identity_ok = all(track["runtime_identity_consistency"] == "MATCH" for track in (left, right))
    for kind, lrow in left["samples"].items():
        rrow = right["samples"][kind]
        state = "UNKNOWN"
        counts = {}
        if identity_ok and lrow["date_status"] == rrow["date_status"] == "MATCH":
            state = "SAME_REQUESTED_DATE"
            for key in COMPARABLE_COUNTS.get(kind, ()):
                left_count = lrow["rows"].get(key)
                right_count = rrow["rows"].get(key)
                if left_count is None or right_count is None:
                    counts[key] = "UNKNOWN"
                else:
                    counts[key] = "MATCH" if left_count == right_count else "MISMATCH"
        record = {"date_consistency": state, "metric_count_consistency": counts}
        if kind == "top200" and counts.get("top200_count") == "MATCH" and lrow["rows"]["top200_count"] > 0:
            lhs = lrow.get("symbol_set_sha256")
            rhs = rrow.get("symbol_set_sha256")
            record["top200_membership_consistency"] = (
                "UNKNOWN" if not lhs or not rhs else "MATCH" if lhs == rhs else "MISMATCH"
            )
        comparison[kind] = record
    return comparison


def collect(slot, start, baseline=False, reader=read_json):
    plan = request_plan(slot, baseline)
    with ThreadPoolExecutor(max_workers=2) as worker:
        futures = {port: worker.submit(collect_port, port, plan, slot, reader) for port in PORTS}
        left, right = [futures[port].result() for port in PORTS]
    return {
        "schema": "v4.act032p.parallel_read_only_observation.v1", "scheduled_day": DAY,
        "slot": slot, "started_at": start.isoformat(), "finished_at": clock().isoformat(),
        "mode": "CONTROLLED_BASELINE" if baseline else "TIME_WINDOW_OBSERVATION",
        "native_execution_certified": False, "ports": {"8873": left, "18874": right},
        "comparison": compare_tracks(left, right), "observer_futu_calls": 0,
        "observer_chrome_direct_starts": 0, **RESEARCH_BOUNDARY,
    }


def atomic_new_json(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
        try:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
            os.link(handle.name, path)
            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            Path(handle.name).unlink(missing_ok=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="pre-created private ledger directory")
    parser.add_argument("--baseline", action="store_true", help="explicit 12/02 controlled readback")
    args = parser.parse_args()
    start = clock()
    slot = "baseline" if args.baseline else admitted_window(start)
    if slot is None:
        print(json.dumps({"status": "NOT_RUN", "reason": "OUTSIDE_EXACT_BEIJING_WINDOW", "time": start.isoformat()}))
        return
    os.umask(0o077)
    root = args.output
    if not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir() or root.stat().st_mode & 0o077:
        parser.error("output must be an existing private absolute directory without symlinks")
    target = root / f"{slot.replace(':', '')}.json"
    if target.is_symlink() or (target.exists() and not target.is_file()):
        parser.error("unexpected ledger destination type")
    status = "WRITTEN"
    if target.exists():
        status = "ALREADY_PRESENT"
    else:
        try:
            atomic_new_json(target, collect(slot, start, args.baseline))
        except FileExistsError:
            status = "ALREADY_PRESENT"
    print(json.dumps({"status": status, "receipt": str(target)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
