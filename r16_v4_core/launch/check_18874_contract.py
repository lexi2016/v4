#!/usr/bin/env python3
"""Read-only loopback contract gate for the 18874 post-close observation windows."""

import argparse
from collections import Counter
from datetime import date, datetime, time
import json
import math
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo


BASE = "http://127.0.0.1:18874"
WINDOWS = ("16:05", "19:15", "21:30")
SYMBOLS = ("600004.SH", "600060.SH", "600827.SH")
SLOTS = tuple(f"{hour:02d}00" for hour in range(10, 18))
SUBPOOLS = (
    "a_d1_fupan_watchlist_pool", "a_share_research_recommendation_pool", "a_share_bridge_pool",
    "a_share_quant_pool", "a_share_trend_pool", "a_share_video_pool",
)
SAFETY = {"RESEARCH_ONLY": True, "orders_sent": False, "production_allowed": False, "buy_gate_updated": False}
IDENTITY_PATH = "/api/v4/runtime-graph/frontend-build"
MAX_RESPONSE_BYTES = 12 * 1024 * 1024


def bound_url(url):
    parts = urlsplit(url)
    return (parts.scheme, parts.netloc) == ("http", "127.0.0.1:18874") and not parts.fragment


class LocalRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        if not bound_url(new_url):
            raise HTTPError(request.full_url, code, "REDIRECT_OUTSIDE_ISOLATED_18874", headers, fp)
        return super().redirect_request(request, fp, code, message, headers, new_url)


def fetch(opener, path, *, json_body=False):
    url = BASE + path
    if not path.startswith("/") or not bound_url(url):
        raise ValueError("ISOLATED_PROBE_PATH_INVALID")
    try:
        with opener.open(Request(url, method="GET"), timeout=8) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                return response.status, {}, "RESPONSE_EXCEEDS_12_MIB"
            if json_body:
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    return response.status, {}, "JSON_OBJECT_REQUIRED"
                return response.status, payload, None
            return response.status, {}, None
    except HTTPError as error:
        error.close()
        return error.code, {}, error.reason if error.reason == "REDIRECT_OUTSIDE_ISOLATED_18874" else None
    except (OSError, ValueError) as error:
        return None, {}, type(error).__name__


def endpoint_plan(day, next_day):
    compact = day.replace("-", "")
    api = "/api/v4"
    lane = f"{api}/research/lane?research_date={compact}"
    tasks = f"{api}/tasks/status?date={compact}"
    pool = f"{api}/preselection-pools?date={next_day.replace('-', '')}&limit=200"
    workbench = f"{api}/research/workbench/days/{day}"
    manager = f"{api}/manager-workbench"
    manager_day = f"{manager}/days/{compact}"
    graph = f"{api}/runtime-graph/status?date={compact}"
    research_day = f"{api}/research/day?archive_date={compact}"
    announcements = f"{api}/workflows/announcements?date={compact}&limit=5"
    scores = [f"{workbench}/single-research/{symbol}" for symbol in SYMBOLS]
    f10 = [f"{workbench}/f10/{symbol}" for symbol in SYMBOLS]
    chart = [f"{workbench}/formula-daily-k/{symbol}?limit={limit}"
             for symbol in SYMBOLS for limit in (60, 120)]
    stages = ("0925", "0930_0935", "0935_0940", "0940_0945", "0945_1030", "1300_1315", "1445_1500", "1545_1555")
    plan = (
        "/", f"{api}/meta/stages", lane, f"{api}/research/us-market?research_date={compact}",
        *(f"{api}/workbench/stage?date={compact}&stage=STAGE_{stage}&limit=20&market={market}"
          for stage in stages for market in ("A", "HK")),
        graph, f"{api}/research/a-share/daily-product?date={compact}", tasks, pool, workbench,
        f"{workbench}/perfect-pattern", f"{workbench}/top200", *chart[:2], f"{workbench}/charts", *chart[2:],
        *f10, *scores, f"{workbench}/events?once=true", f"{workbench}/context", f"{workbench}/observations",
        research_day, f"{api}/research/stock-clues?research_date={compact}&limit=3",
        *(f"{api}/research/hourly?archive_date={compact}&slot={slot}" for slot in SLOTS),
        f"{api}/research/machine-cards?research_date={compact}", f"{api}/research/pdf-queue?date={compact}",
        f"{api}/research/wechat/materials?date={compact}&limit=3",
        f"{api}/research/wechat/materials/mentions?date={compact}&limit=3",
        f"{manager_day}?limit=1", f"{manager_day}?phase=PREOPEN&limit=1", f"{manager_day}?phase=INTRADAY&limit=1",
        f"{manager}/announcement-flash", f"{manager}/announcement-flash?target_date={compact}", announcements,
        f"{manager}/stocks/HK.02272?date={compact}", f"{manager}/history?date={compact}",
        f"{manager}/reviews/{compact}", f"{manager}/mapping-catalog?limit=3",
        f"/daily-research-command/?date={compact}", f"{api}/review?date={compact}",
        f"{api}/research/a-share/top200-hit?date={compact}", f"{api}/operations/sop",
        f"{api}/operations/sop?doc=stage-selection", f"{api}/operations/sop?doc=repair-20261028-29",
        "/v45/selection/", "/v45/research/", "/v45/review/", "/preview/research-lane.html", "/research-panel/",
    )
    return plan, {"pool": pool, "workbench": workbench, "day": research_day, "announcements": announcements,
                  "chart": chart, "score": scores, "f10": f10}


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def same_day(value, expected):
    return isinstance(value, str) and value.replace("-", "") == expected.replace("-", "")


def safety(payload):
    return all(payload.get(key) is value for key, value in SAFETY.items())


def obj(value):
    return value if isinstance(value, dict) else {}


def records(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def research_check(payload, day):
    ready = [entry["slot"] for entry in records(payload.get("slot_matrix"))
             if entry.get("status") == "READY" and isinstance(entry.get("slot"), str)
             and type(entry.get("exact_rows")) is int and entry["exact_rows"] > 0
             and all(digest(entry.get(key)) for key in ("artifact_sha256", "receipt_sha256", "source_input_sha256"))]
    pass_ = (safety(payload) and same_day(payload.get("archive_date"), day)
             and digest(payload.get("publication_id")) and tuple(sorted(ready)) == SLOTS)
    return {"pass": pass_, "ready_slots": ready, "source_state": payload.get("status")}


def pools_check(payload, day, next_day):
    groups = {group.get("pool_id"): group for group in records(payload.get("pools"))
              if isinstance(group.get("pool_id"), str)}
    checked = {}
    for key in SUBPOOLS:
        group = groups.get(key, {})
        binding = obj(group.get("source_binding"))
        count = group.get("pool_size")
        state = group.get("status", "MISSING")
        populated = (state in ("READY", "READY_WITH_ROWS") and type(count) is int and count > 0)
        empty = state in ("READY_EMPTY", "EMPTY_VERIFIED") and type(count) is int and count == 0 and group.get("rows") == []
        bound = (group.get("market") == "A" and same_day(binding.get("signal_date"), day)
                 and all(digest(binding.get(field)) for field in ("source_sha256", "manifest_sha256", "receipt_sha256")))
        checked[key] = {"pass": bound and (populated or empty), "source_state": state, "pool_size": count}
    passed = (safety(payload) and same_day(payload.get("trade_date"), next_day)
              and digest(payload.get("publication_id")) and all(value["pass"] for value in checked.values()))
    return {"pass": passed, "verified_pools": sum(item["pass"] for item in checked.values()), "pools": checked}


def chart_check(payload, symbol, day, generation, size):
    rows = records(payload.get("rows"))
    marks = obj(payload.get("original_marks"))
    lines = obj(marks.get("lines"))
    chart_day = rows[-1].get("trade_date") if rows else None
    chart_ready = (payload.get("status") in ("READY", "PARTIAL_TRUNCATED_NON_POSITIVE_QFQ")
                   and len(rows) == size and same_day(chart_day, day))
    def series_ready(name):
        series = records(lines.get(name))
        return len(series) == size and same_day(series[-1].get("trade_date"), day) and series[-1].get("y") is not None
    identity = all(marks.get(key) == payload.get(key) for key in ("generation", "input_sha256", "symbol", "source_date"))
    lines_ready = (identity and marks.get("status") == "READY"
                   and all(digest(marks.get(key)) for key in ("formula_sha256", "engine_sha256", "source_sha256", "chart_rows_sha256"))
                   and all(series_ready(name) for name in ("白线", "黄线")))
    return (safety(payload) and payload.get("symbol") == symbol and payload.get("generation") == generation
            and same_day(payload.get("source_date"), day) and chart_ready and lines_ready)


def stock_checks(payloads, keys, day):
    workbench = payloads.get(keys["workbench"], {})
    generation = workbench.get("generation")
    stocks = {}
    for i, symbol in enumerate(SYMBOLS):
        short = payloads.get(keys["chart"][2*i], {})
        long = payloads.get(keys["chart"][2*i+1], {})
        f10 = payloads.get(keys["f10"][i], {})
        score = payloads.get(keys["score"][i], {})
        short_ok = chart_check(short, symbol, day, generation, 60)
        long_ok = chart_check(long, symbol, day, generation, 120)
        def bound(product):
            return (safety(product) and product.get("generation") == generation and product.get("symbol") == symbol
                    and same_day(product.get("source_date"), day))
        capture = obj(f10.get("f10")).get("captured_at")
        try:
            at = datetime.fromisoformat(capture)
            captured_today = (at.tzinfo is not None and at.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() == day)
        except (TypeError, ValueError):
            captured_today = False
        f10_ok = (bound(f10) and f10.get("status") == "OBSERVED" and same_day(f10.get("data_date"), day)
                  and captured_today and digest(obj(f10.get("receipt")).get("sha256")))
        value = obj(obj(score.get("row")).get("hold_score")).get("kb_hold_score")
        score_ok = (bound(score) and score.get("status") == "MATERIALIZED" and type(value) in (int, float)
                    and math.isfinite(value) and 0 <= value <= 5 and digest(score.get("score_row_sha256")))
        stocks[symbol] = {"chart_60_and_white_yellow": short_ok, "chart_120_and_white_yellow": long_ok,
                          "same_day_f10": f10_ok, "score": value, "score_verified": score_ok,
                          "pass": short_ok and long_ok and f10_ok and score_ok}
    return {"pass": digest(generation) and all(value["pass"] for value in stocks.values()), "stocks": stocks}


def runtime_ok(data):
    return (safety(data) and data.get("production_switch") == "NO_GO" and data.get("status") == "VERIFIED"
            and data.get("serving_role") in ("ISOLATED_READ_ONLY_ARCHIVE_18874", "LIVE_READONLY_18874")
            and type(data.get("pid")) is int and data["pid"] > 1
            and digest(data.get("release_manifest_sha256")))


def darwin_rss_bytes(pid):
    # sys/resource.h, struct rusage_info_v0. Unlike executing the setuid ps
    # helper, this read-only libproc lookup works under the gate sandbox.
    import ctypes

    class RusageV0(ctypes.Structure):
        _fields_ = [("uuid", ctypes.c_uint8 * 16), *[(name, ctypes.c_uint64) for name in (
            "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size",
            "resident_size", "phys_footprint", "proc_start_abstime", "proc_exit_abstime",
        )]]

    proc_pid_rusage = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_pid_rusage
    proc_pid_rusage.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
    proc_pid_rusage.restype = ctypes.c_int
    usage = RusageV0()
    if proc_pid_rusage(pid, 0, ctypes.byref(usage)) != 0 or not usage.resident_size:
        raise OSError(ctypes.get_errno(), "18874 resident memory lookup failed")
    return usage.resident_size


def rss_mib(runtime):
    if not runtime_ok(runtime):
        return None
    try:
        if sys.platform == "darwin":
            return round(darwin_rss_bytes(runtime["pid"]) / (1024 * 1024), 2)
        rss = subprocess.check_output(("/bin/ps", "-p", str(runtime["pid"]), "-o", "rss="), text=True, timeout=4)
        return round(int(rss.strip()) / 1024, 2)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def apply_window_expectations(checks, window):
    """Retain the observed failure while marking a deliverable not yet due."""
    pending = set()
    if window == "16:05":
        pending.update(("research_day_8_slots", "announcement_200", "six_source_pools"))
    if window == "19:15":
        pending.add("six_source_pools")
    http = checks["http_79"]
    if (window != "21:30" and not http["publication_pin_available"]
            and http["count"] == 78 and http["status_counts"] == {"200": 78} and not http["errors"]):
        pending.add("http_79")
    for key, result in checks.items():
        result["window_state"] = "PASS" if result["pass"] else "PENDING_NOT_DUE" if key in pending else "CANNOT_CONFIRM"
    states = {check["window_state"] for check in checks.values()}
    if "CANNOT_CONFIRM" in states:
        return "CANNOT_CONFIRM"
    return "PENDING_NOT_DUE" if "PENDING_NOT_DUE" in states else "PASS"


def run(day, next_day, *, window, rss_limit, dry_run):
    opener = build_opener(ProxyHandler({}), LocalRedirects())
    _, before, _ = fetch(opener, IDENTITY_PATH, json_body=True)
    before_rss = rss_mib(before)
    plan, keys = endpoint_plan(day, next_day)
    retain = {value for value in keys.values() if isinstance(value, str)}
    retain.update(path for group in keys.values() if isinstance(group, list) for path in group)
    observations = []
    payloads = {}

    def probe(path):
        code, payload, error = fetch(opener, path, json_body=path in retain)
        observations.append({"path": path, "status": code, **({"error": error} if error else {})})
        if payload:
            payloads[path] = payload

    for path in plan:
        probe(path)
    pool_data = payloads.get(keys["pool"], {})
    pin = pool_data.get("publication_id")
    if digest(pin):
        probe(f"/api/v4/manager-workbench/announcement-flash?publication_id={pin}")

    _, after, _ = fetch(opener, IDENTITY_PATH, json_body=True)
    after_rss = rss_mib(after)
    same_worker = (runtime_ok(before) and runtime_ok(after) and before["pid"] == after["pid"]
                   and isinstance(before.get("process_started_at"), str)
                   and before["process_started_at"] == after.get("process_started_at")
                   and before["release_manifest_sha256"] == after["release_manifest_sha256"])
    http = Counter(str(item["status"]) for item in observations)
    announcement = payloads.get(keys["announcements"], {})
    checks = {
        "research_day_8_slots": research_check(payloads.get(keys["day"], {}), day),
        "announcement_200": {"pass": safety(announcement) and same_day(announcement.get("trade_date"), day)
                              and digest(announcement.get("product_sha256")),
                             "source_state": announcement.get("status"), "published_bodies": announcement.get("count")},
        "six_source_pools": pools_check(pool_data, day, next_day),
        "three_exact_stocks": stock_checks(payloads, keys, day),
        "http_79": {"pass": len(observations) == http["200"] == 79 and not any(item.get("error") for item in observations),
                    "count": len(observations), "status_counts": dict(http), "publication_pin_available": digest(pin),
                    "errors": sum(bool(item.get("error")) for item in observations)},
        "18874_rss": {"pass": same_worker and before_rss is not None and after_rss is not None
                      and max(before_rss, after_rss) <= rss_limit,
                      "before_mib": before_rss, "after_mib": after_rss, "limit_mib": rss_limit, "same_worker": same_worker},
    }
    return {"schema": "v4.18874.post_close_contract_gate.v1", "business_date": day, "next_session": next_day,
            "window_bjt": window, "mode": "DRY_RUN" if dry_run else "SCHEDULED_OBSERVATION",
            "observed_at_bjt": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
            "status": apply_window_expectations(checks, window),
            "checks": checks, "observations": observations, "production_switch": "NO_GO",
            "release_manifest_sha256": after.get("release_manifest_sha256") if same_worker else None,
            "runtime_identity_gets": 2, "futu_history_calls": 0, **SAFETY}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="Shanghai business date")
    parser.add_argument("--next-session", required=True, type=date.fromisoformat, help="Bound next market session")
    parser.add_argument("--window", required=True, choices=WINDOWS)
    parser.add_argument("--rss-limit-mib", type=float, default=320)
    parser.add_argument("--dry-run", action="store_true", help="Read the live API outside the natural window")
    args = parser.parse_args()
    if args.next_session <= args.date or not math.isfinite(args.rss_limit_mib) or not 0 < args.rss_limit_mib <= 1024:
        parser.error("bad next session or 18874 RSS limit")
    if not args.dry_run:
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        target = datetime.combine(args.date, time.fromisoformat(args.window), tzinfo=now.tzinfo)
        if now.date() != args.date or not 0 <= (now - target).total_seconds() < 600:
            print(json.dumps({"status": "SKIPPED", "reason": "OUTSIDE_EXACT_CONTRACT_WINDOW",
                              "date": args.date.isoformat(), "window_bjt": args.window, **SAFETY}))
            return 0
    report = run(args.date.isoformat(), args.next_session.isoformat(), window=args.window,
                 rss_limit=args.rss_limit_mib, dry_run=args.dry_run)
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    return 0 if report["status"] in ("PASS", "PENDING_NOT_DUE") else 2


if __name__ == "__main__":
    raise SystemExit(main())
