"""Run the pinned B1-49 R1 execution bridge on the frozen Mac research inputs."""

from __future__ import annotations

import argparse
from base64 import b64encode
from collections import Counter, defaultdict
import csv
from datetime import datetime, time
import errno
import gzip
from hashlib import file_digest, sha256
import importlib.util
from itertools import product
import json
import math
import os
from pathlib import Path
import socket
import sys
import time as clock
from unittest.mock import patch
from zoneinfo import ZoneInfo

import numpy as np

import b1_48_eval as legacy
import b1_49_eval as pinned


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence"
OUTPUT = ROOT / "output"
PACKAGE = ROOT / "incoming/package/B1_49_R1_20261204"
PRIOR_HISTORY = Path.home() / "Desktop/待删除文件夹/B1_49_20261204/evidence/B1_49_HISTORY.json"
PRIOR_BYTES = 1817681
PRIOR_SHA = "9b576ebde00cdc85342b46a24c9075e34d15a624a26369d1c7c793ea3c6ac002"
FIRST, LAST, SESSIONS = 20230103, 20261201, 947
WORKERS = 18
STRICT_ARMS = ("A4_EXEC_BRIDGE", *pinned.ARMS[1:])
FILES = (
    "B1_49_R1_MAC_REPLAY_VERDICT_20261205.json",
    "B1_49_R1_MAC_A4_ARCHIVE_LOT_PNL_20261205.csv.gz",
    "B1_49_R1_MAC_A4_ARCHIVE_DAILY_ATTRIB_20261205.csv.gz",
    "B1_49_R1_MAC_REPLAY_BRIEF_20261205.md",
)
FLAGS = {"FIT": 0, "LIMIT_UP_HOLD_PROFIT": "OFF", "TDX_WORK": "FORBIDDEN",
         "RESEARCH_ONLY": True, "orders_sent": False, "production_allowed": False,
         "promotion_allowed": False, "original_conclusion": "NO_DYNAMIC_PROMOTION"}
NAV_TOLERANCE = 2e-6
MARKET_TZ = ZoneInfo("Asia/Shanghai")


def _json_bytes(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def _digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _log(phase, **facts):
    print(_json_bytes({"phase": phase, **facts}).decode().rstrip(), flush=True)


def _read_pinned(path, expected_bytes, expected_sha):
    data = path.read_bytes()
    if len(data) != expected_bytes or sha256(data).hexdigest() != expected_sha:
        raise RuntimeError(f"B149R1_PIN_CHANGED:{path}")
    return json.loads(data)


def _runtime():
    if not sys.dont_write_bytecode or os.cpu_count() != WORKERS:
        raise RuntimeError("B149R1_RUNTIME_CONTRACT")
    if Path(os.environ.get("TMPDIR", "/")).resolve() != ROOT / "tmp":
        raise RuntimeError("B149R1_TEMP_OUTSIDE_SCOPE")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            raw = probe.connect_ex(("127.0.0.1", 9))
        except OSError as exc:
            raw = exc.errno
    if raw not in (errno.EPERM, errno.EACCES):
        raise RuntimeError(f"B149R1_OFFLINE_OS_NOT_DENIED:{raw}")

    def forbid_network(event, _args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                     "socket.gethostbyname_ex", "socket.sendto"}:
            raise PermissionError("B149R1_OFFLINE_NETWORK_FORBIDDEN")

    sys.addaudithook(forbid_network)
    scope_raw = (EVIDENCE / "SCOPE.json").read_bytes()
    scope_sha = sha256(scope_raw).hexdigest()
    scope = json.loads(scope_raw)
    if (scope_sha != os.environ.get("B149R1_SCOPE_SHA256")
            or Path(scope["allowed_root"]) != ROOT
            or _digest(EVIDENCE / "offline_history.sb") != scope["profile_sha256"]
            or scope["paths"]["package"] != str(PACKAGE)
            or scope["paths"]["prior_history"] != str(PRIOR_HISTORY)
            or scope["baseline_history_sha256"] != PRIOR_SHA):
        raise RuntimeError("B149R1_FROZEN_SCOPE_OR_PROFILE_MISMATCH")
    if scope["hard_locks"] != {"FIT": 0, "NO_DYNAMIC_PROMOTION": "FROZEN_CARRIED_FORWARD",
                              "RESEARCH_ONLY": True, "TDX_WORK": "FORBIDDEN", "limit_up_take_profit": "OFF",
                              "orders_sent": False, "parameter_threshold_mutations": 0, "production_allowed": False}:
        raise RuntimeError("B149R1_FROZEN_REDLINE_MISMATCH")
    return {"pid": os.getpid(), "python": sys.executable, "worker_count": WORKERS,
            "network_connect_errno": raw, "socket_audit": "ACTIVE", "scope_sha256": scope_sha,
            "sandbox_sha256": scope["profile_sha256"], "execution_lineage_sha256": scope["execution_lineage_sha256"]}


def _pit_module():
    relative = "pit/pit_identity.py"
    pins = json.loads((PACKAGE / "PACKAGE_MANIFEST.json").read_bytes())
    spec = [row for row in pins["files"] if row["path"] == relative]
    path = PACKAGE / relative
    if len(spec) != 1 or path.stat().st_size != spec[0]["bytes"] or _digest(path) != spec[0]["sha256"]:
        raise RuntimeError("B149R1_PIT_MODULE_BYTE_MISMATCH")
    loader = importlib.util.spec_from_file_location("b149r1_signed_pit_identity", path)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return module, spec[0]["sha256"]


def _board(symbol):
    if symbol.endswith(".BJ"):
        return "BSE"
    if symbol.endswith(".SZ"):
        return "CHINEXT" if symbol.startswith(("300", "301")) else "SZ_MAIN"
    if symbol.endswith(".SH"):
        return "STAR" if symbol.startswith(("688", "689")) else "SH_MAIN"
    raise RuntimeError(f"B149R1_BAD_MARKET_CODE:{symbol}")


def _date_clock(date, value):
    return datetime.combine(datetime.strptime(str(date), "%Y%m%d").date(), value, tzinfo=MARKET_TZ)


def _prospective_axis(data, original, grid, policy, stress, days):
    """Pre-cash candidate axis. Order-level eligibility and holdings are unresolved."""
    index = defaultdict(list)
    for pos, signal in enumerate(days[:-1]):
        execute = int(days[pos + 1])
        for arm in STRICT_ARMS:
            if arm == "A4_EXEC_BRIDGE":
                active = int(data["market"][signal, 2] >= legacy.BEAR)
                ranks = ((active, original[pos]),)
                slots = 2 if stress[pos] else 5
            else:
                today = grid[pinned._variant(arm)][pos]
                engines = (0, 1) if arm == pinned.ARMS[1] else (int(policy.state[signal]),)
                if any(engine not in (0, 1) for engine in engines):
                    raise RuntimeError("B149R1_ENGINE_AXIS_UNKNOWN")
                ranks = ((engine, today[engine]) for engine in engines)
                slots = 5
            for engine, rank in ranks:
                for priority, row in enumerate(rank.picks[:slots], start=1):
                    if int(data["signal"][row]) != int(signal):
                        raise RuntimeError("B149R1_CANDIDATE_SIGNALS_DRIFT")
                    code = int(data["code"][row])
                    index[(execute, code)].append((arm, engine, priority))
    return index


def _identity(data, days, axis):
    module, source_sha = _pit_module()
    calendar = data["calendar"]
    keys = sorted(axis)
    freezes = {int(i): _date_clock(calendar[i], time(9, 20)) for i in days[1:]}
    auctions = {int(i): _date_clock(calendar[i], time(9, 25)) for i in days[1:]}
    queries = []
    for execute, code in keys:
        symbol = str(data["codes"][code])
        queries.append({"symbol": symbol, "market_board": _board(symbol),
                        "trade_date": auctions[execute].date().isoformat(),
                        "decision_cutoff_at": freezes[execute].isoformat(),
                        "execution_at": auctions[execute].isoformat()})
    if not queries:
        raise RuntimeError("B149R1_MISSING_RANK_CANDIDATE_AXIS")
    qfile = {"schema_version": module.QUERY_SCHEMA, "queries": queries, "trusted_source_hashes": [],
             "research_only": True, "fit": 0, "orders_sent": False, "production_allowed": False}
    bundle = {"schema_version": module.SCHEMA, "content_kind": "IDENTITY_EVENTS_ONLY",
              "events": [], "coverage": []}
    summaries, condensed = {}, {}
    for mode in module.MODES:
        got = module.materialize(bundle, qfile, mode)
        rows = got.pop("rows")
        assert len(rows) == len(keys) and got["evidence_bound_rows"] == 0
        summaries[mode] = {**got, "reason_counts": dict(Counter(row["reason"] for row in rows))}
        condensed[mode] = [[row["st_state"], row["is_st"], row["reason"], row["status"]] for row in rows]
    facts = []
    for pos, ((execute, code), query) in enumerate(zip(keys, queries, strict=True)):
        facts.append([int(calendar[execute - 1]), int(calendar[execute]), query["symbol"],
                      query["market_board"], axis[(execute, code)], *[condensed[m][pos] for m in module.MODES]])
    raw = _json_bytes(facts)
    return {"pit_identity_sha256": source_sha, "bound_foundation": "EMPTY_REQUIRES_PINNED_PUBLICATION_AND_COVERAGE",
            "scheduled_times_basis": "HYPOTHETICAL_DECISION_QUERY_09:20_EXECUTION_QUERY_09:25_CN",
            "modes": summaries, "candidate_queries": len(queries),
            "arm_memberships": sum(len(v) for v in axis.values()),
            "detail": {"columns": ["signal_date", "execution_query_date", "symbol", "market_board",
                                   "memberships_arm_engine_rank", *module.MODES],
                       "mode_value_columns": ["st_state", "is_st", "reason", "status"],
                       "encoding": "base64(gzip(utf8-json))", "sha256_uncompressed": sha256(raw).hexdigest(),
                       "encoded": b64encode(gzip.compress(raw, compresslevel=6, mtime=0)).decode()}}


def _strict_attempts(data, prediction, extra, days, grid, policy, original):
    from b1_49_exec_bridge import ExecutionBundle, ExecutionEvidenceMissing

    # True selects the kernel's preregistered price-taking simulation mode. No
    # actual opening auction price, capacity, timestamp or order is asserted.
    info = ExecutionBundle(rules={}, opening={}, raw_close={}, freeze_time={}, auction_cutoff={},
                           evidence_id="R1_FROZEN_INPUT_COVERAGE_DIAGNOSTIC_EMPTY_SIGNED_EXECUTION_FACTS",
                           price_taking_assumption=True)
    attempts = []
    with (patch.object(pinned, "market_policy", return_value=policy),
          patch.object(pinned, "ranking_grid", return_value=(grid, None)),
          patch.object(legacy, "rank_days", return_value=original)):
        for arm, horizon, fee in product(STRICT_ARMS, pinned.HORIZONS, pinned.FEES):
            try:
                pinned.replay_execution_bridge(data, prediction, extra, days, arm, horizon, fee,
                                               execution_bundle=info)
            except ExecutionEvidenceMissing as exc:
                if exc.audit["nav_publishable"] or exc.audit["filled_quantity"] is not None:
                    raise RuntimeError("B149R1_UNKNOWN_EXHIBITS_CONTRADICTORY_EXECUTION_STATE") from exc
                attempts.append({"arm": arm, "horizon": horizon, "fee_bp": fee,
                                 "first_signal_date": int(data["calendar"][days[0]]),
                                 "first_execution_query_date": int(data["calendar"][days[1]]),
                                 **exc.audit, "returned_nav": None, "returned_lot_pnl": None})
            else:
                raise RuntimeError("B149R1_EMPTY_SIGNED_EXECUTION_BUNDLE_PUBLISHED_NAV")
    return attempts


def _baseline_parity(book, baselines, key, expected_dates):
    metrics = {"returns": book["daily"], "two_way_turnover": (book["buy"] + book["sell"]) / book["nav"],
               "fee_nav_burden": book["paid"] / book["nav"]}
    comparison = {}
    for name, prior, index, arm in baselines:
        axis = prior["return_axis"]
        if axis["date"] != expected_dates or axis["arm"][index] != arm:
            raise RuntimeError(f"B149R1_SIGNED_ACCOUNT_AXIS_CHANGED:{name}")
        streams = prior["daily_streams"][key]
        comparison[name] = {}
        for field, values in metrics.items():
            reference = pinned.decompress(streams[field])[:, index]
            if values.tobytes() != reference.tobytes():
                raise RuntimeError(f"B149R1_ARCHIVE_STREAM_DRIFT:{name}:{key}:{field}")
            comparison[name][field] = {"bit_exact": True, "sessions": len(values), "max_abs_error": 0.}
    return comparison


def _archive_book(data, prediction, extra, days, horizon, fee, reference):
    lot_constructor, settle = legacy.Lot, legacy._settlement
    holdings, exits = [], {}

    def make_lot(*args, **kwargs):
        lot = lot_constructor(*args, **kwargs)
        holdings.append(lot)
        return lot

    def capture_settlement(inputs, lot, price, day, cutoff, side):
        outcome = settle(inputs, lot, price, day, cutoff, side)
        key = (lot.signal_idx, lot.code)
        if key in exits:
            raise RuntimeError("B149R1_DUPLICATE_ARCHIVE_EXIT")
        exits[key] = (day, price, *outcome)
        return outcome

    with (patch.object(legacy, "Lot", make_lot), patch.object(legacy, "_settlement", capture_settlement),
          patch.object(legacy, "rank_days", return_value=reference)):
        account = pinned.replay_execution_bridge(data, prediction, extra, days, "A4_ARCHIVE", horizon, fee,
                                                 execution_bundle=None)
    if len(holdings) != len(account["successful"]) or len(exits) != len(account["recorded"]):
        raise RuntimeError("B149R1_ARCHIVE_LEDGER_CAPTURE_MISMATCH")
    return account, holdings, exits


def _state(data, day):
    breadth = float(data["market"][day, 2])
    if not math.isfinite(breadth):
        return ""
    return "ICE" if breadth < .20 else "BEAR_EX_ICE" if breadth < .35 else "NON_BEAR"


def _attribute(data, days, account, holdings, exits, horizon, fee, lots, marks):
    calendar = data["calendar"]
    start, end = int(days[0]), int(days[-1])
    funnel = np.zeros((5, len(days)))
    pnl_by_state = defaultdict(lambda: {"per_lot_day_rows": 0, "net_pnl": 0., "fees": 0.})
    marked_rows, seen = 0, set()
    for lot in holdings:
        signal, entry, key = lot.signal_idx, lot.entry_idx, (lot.signal_idx, lot.code)
        if key in seen or not start < entry <= end:
            raise RuntimeError("B149R1_ARCHIVE_LOT_AXIS")
        seen.add(key)
        symbol = str(data["codes"][lot.code])
        lot_id = f"H{horizon}:{fee}:{int(calendar[signal])}:{symbol}"
        exit_info = exits.get(key)
        exit_day, exit_price, received, sale, sell_fee, record = exit_info or (None, None, 0., 0., 0., None)
        buy_fee = lot.budget - lot.principal
        last_mark, gross_total, net_total = lot.principal, 0., 0.
        signal_state = _state(data, signal)
        basis = ""
        # At exit the gross sale replaces that session's close valuation; an
        # unobserved close for an open lot carries its last legacy mark.
        for date_idx in range(entry, (exit_day if exit_day is not None else end) + 1):
            local = date_idx - start
            is_entry, is_exit = date_idx == entry, date_idx == exit_day
            if is_exit:
                now = sale
                basis = "OPEN" if lot.wait_open else "CLOSE"
            else:
                closing = float(data["market_close"][lot.code, date_idx])
                factor = legacy._price_factor(data, lot.code, date_idx, lot.entry, closing)
                now = last_mark if factor is None else lot.principal * factor
                basis = "CARRY_LAST_MARK" if factor is None else "CLOSE_MARK"
            day_fee = (buy_fee if is_entry else 0.) + (sell_fee if is_exit else 0.)
            gross = now - last_mark
            net = gross - day_fee
            invested = 0. if is_exit else now
            pnl_by_state[_state(data, date_idx)]["net_pnl"] += net
            pnl_by_state[_state(data, date_idx)]["fees"] += day_fee
            pnl_by_state[_state(data, date_idx)]["per_lot_day_rows"] += 1
            marks.writerow((lot_id, horizon, fee, symbol, int(calendar[signal]), int(calendar[date_idx]),
                            signal_state, _state(data, date_idx),
                            "EXIT" if is_exit else "ENTRY" if is_entry else "HOLD",
                            basis, last_mark, now, invested, gross, day_fee, net,
                            float(account["nav"][local - 1]), net / account["nav"][local - 1]))
            funnel[:, local] += (net, day_fee, lot.principal if is_entry else 0., sale if is_exit else 0., invested)
            last_mark, gross_total, net_total = now, gross_total + gross, net_total + net
            marked_rows += 1
        expected = received - lot.budget if exit_info else last_mark - lot.budget
        if abs(net_total - expected) > NAV_TOLERANCE:
            raise RuntimeError("B149R1_ARCHIVE_LOT_PNL_NOT_CONSERVED")
        lots.writerow((lot_id, horizon, fee, symbol, int(calendar[signal]), int(calendar[entry]), signal_state,
                       lot.entry, lot.principal, lot.budget, buy_fee,
                       int(calendar[exit_day]) if exit_info else "", exit_price, basis,
                       lot.close_reason, lot.retained_sessions, sell_fee, sale if exit_info else "",
                       received if exit_info else "", "SETTLED_LEGACY" if exit_info else "MARKED_OPEN_LEGACY",
                       gross_total, net_total, net_total / lot.budget,
                       net_total if exit_info else "", net_total if not exit_info else "",
                       record[6] if record else "", last_mark, expected,
                       int(calendar[end]), "A4_ARCHIVE"))
    nav = account["nav"]
    fees, buys, sells, invested = funnel[1:]
    modeled_cash = legacy.INITIAL + np.cumsum(sells - buys - fees)
    prior_nav = np.r_[legacy.INITIAL, nav[:-1]]
    checks = {"daily_net_pnl_vs_nav_change": (funnel[0], nav - prior_nav),
              "daily_fees": (fees, account["paid"]), "daily_buy_principal": (buys, account["buy"]),
              "daily_gross_sale": (sells, account["sell"]), "cash_plus_marked_holdings": (modeled_cash + invested, nav)}
    errors = {key: float(np.max(np.abs(a - b))) for key, (a, b) in checks.items()}
    if any(err > NAV_TOLERANCE for err in errors.values()):
        raise RuntimeError(f"B149R1_ARCHIVE_DAILY_PNL_NOT_CONSERVED:{errors}")
    return {"economic_lots": len(holdings), "settled_lots": len(exits),
            "marked_open_lots": len(holdings) - len(exits), "per_lot_day_rows": marked_rows,
            "sum_net_pnl": float(funnel[0].sum()), "fees": float(fees.sum()),
            "end_nav": float(nav[-1]), "nav_pnl_residual_max_cny": errors,
            "market_state_by_pnl_day": dict(pnl_by_state)}


LOT_HEADER = (
    "lot_id", "exit_h", "fee_bp", "symbol", "signal_date", "entry_date", "signal_state",
    "entry_legacy_price", "buy_principal_cny", "cash_spent_cny", "buy_fee_cny", "exit_date",
    "exit_legacy_price", "last_valuation_basis", "exit_or_pending_reason", "retained_sessions",
    "sell_fee_cny", "gross_sale_cny", "net_sale_cny", "lot_status", "gross_pnl_cny",
    "net_pnl_cny", "net_return_on_cash", "realized_net_pnl_cny", "marked_open_unrealized_net_cny",
    "legacy_cohort_benchmark_return", "terminal_legacy_gross_mark_cny", "net_pnl_reconciliation_target_cny",
    "valuation_end_date", "execution_arm",
)
DAY_HEADER = (
    "lot_id", "exit_h", "fee_bp", "symbol", "signal_date", "valuation_date", "signal_state",
    "valuation_state", "lot_day_phase", "valuation_basis", "prior_gross_mark_cny",
    "current_gross_mark_or_sale_cny", "closing_open_exposure_cny", "gross_pnl_cny",
    "fees_cny", "net_pnl_cny", "prior_account_nav_cny", "contribution_to_account_daily_return",
)


def _brief(verdict):
    primary = verdict["a4_archive"]["light_H5_40bp"]["metrics"]["OOS_2023_2026"]
    nav = verdict["a4_archive"]["light_H5_40bp"]["attribution"]
    identity = verdict["pit_identity"]
    blockers = Counter(row["reason"] for row in verdict["r1_trials"])
    lines = [
        "# B1-49-R1 Mac 真实历史回放",
        "",
        "A4_ARCHIVE 完成真实历史复现。R1 统一执行核的 24 个组合均因缺少已验签的历史执行证据停在 UNKNOWN。",
        f"轻盘 T+5、40bp 的 A4_ARCHIVE 全窗净年化 {primary['cagr']:+.2%}、最大回撤 {primary['maxdd']:+.2%}。",
        "原 B1-49 NO_DYNAMIC_PROMOTION 保留。FIT=0，涨停持盈 OFF，TDX_WORK=FORBIDDEN。",
        "",
        "## 数据与执行覆盖",
        "",
        f"2023-01-03 至 2026-12-01 共 947 个历史交易日。四种期限成本组合的十二条逐日序列与两份冻结基线逐字节相同。",
        f"两种 PIT 口径各核 {identity['candidate_queries']:,} 条候选证券与拟执行日期，均保留 UNKNOWN。",
        f"实际统一核拒绝原因计数 `{dict(blockers)}`。",
        "信号当时可用时间、日内竞价来源与容量、撤单身份、历史 PIT 资格与价格带、持仓公司行动库存证据分别登记。",
        "",
        "## 逐持仓归因",
        "",
        f"A4_ARCHIVE 轻盘 T+5 40bp 含 {nav['economic_lots']:,} 笔持仓和 {nav['per_lot_day_rows']:,} 条逐持仓日记录。",
        "旧账两份表分别保存不同费用期限组合的完整 lot 与逐日名义贡献。退出、费用、信号市况和损益发生市况均可追溯。",
        "现金、收盘持仓估值、净损益和逐日账户 NAV 对齐。严格 R1 的 NAV、持仓损益与成交量字段保留空值。",
    ]
    return ("\n".join(lines) + "\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lineage-receipt", required=True, type=Path)
    parser.add_argument("--lineage-sha256", required=True)
    args = parser.parse_args()
    runtime = _runtime()
    lineage = args.lineage_receipt.resolve(strict=True)
    lineage_sha = args.lineage_sha256
    if (lineage != EVIDENCE / "EXECUTION_LINEAGE_RECEIPT.json"
            or lineage_sha != runtime["execution_lineage_sha256"] or _digest(lineage) != lineage_sha):
        raise RuntimeError("B149R1_UNPINNED_LINEAGE_EVIDENCE")
    lineage_findings = json.loads(lineage.read_bytes())
    unavailable = ("auction_order_capacity_attested_rows", "historical_pit_event_with_coverage_rows",
                   "historical_signal_known_at_attested_rows", "opening_auction_0925_verified_rows",
                   "order_specific_cancel_receipt_count")
    if (any(lineage_findings[key] != 0 for key in unavailable)
            or lineage_findings["complete_native_pit_rule_and_inventory_transition_bundle"] is not False):
        raise RuntimeError("B149R1_LINEAGE_CANNOT_BE_REPRESENTED_AS_ABSENT")
    if any(OUTPUT.iterdir()):
        raise RuntimeError("B149R1_OUTPUT_ALREADY_PRESENT")
    started = clock.monotonic()
    _log("B149R1_RUNTIME_VERIFIED", **runtime)
    from b1_49_inputs import load_inputs

    baseline = _read_pinned(PRIOR_HISTORY, PRIOR_BYTES, PRIOR_SHA)
    if baseline["actual_FIT"] != 0 or baseline["ablation"]["status"] != "NO_DYNAMIC_PROMOTION":
        raise RuntimeError("B149R1_ORIGINAL_CONCLUSION_OR_FIT_CHANGED")
    source = load_inputs("history", workers=WORKERS)
    data, prediction, extra = (source[key] for key in ("data", "predictions", "extra"))
    receipt = source["receipt"]
    if receipt["fit_calls"] != 0 or receipt["predictions_exact_baseline_hashes_verified"] != 16:
        raise RuntimeError("B149R1_FROZEN_SCORE_VERIFICATION_FAILED")
    calendar = data["calendar"]
    days = np.flatnonzero((calendar >= FIRST) & (calendar <= LAST))
    if len(days) != SESSIONS or int(calendar[days[0]]) != FIRST or int(calendar[-1]) != LAST:
        raise RuntimeError("B149R1_FROZEN_CALENDAR_CHANGED")
    _log("B149R1_SIGNED_SCORES_READY", fits=0, frozen_predictions=16, candidate_rows=len(data["signal"]),
         history_sessions=len(calendar), oos_sessions=len(days))
    policy = pinned.market_policy(data, extra)
    grid, _ = pinned.ranking_grid(data, prediction, extra, days)
    reference = legacy.rank_days(data, prediction, days, True)
    stress = legacy.stress_mask(data, days)
    axis = _prospective_axis(data, reference, grid, policy, stress, days)
    identity = _identity(data, days, axis)
    if identity["pit_identity_sha256"] != lineage_findings["pit_identity_sha256"]:
        raise RuntimeError("B149R1_LINEAGE_PIT_SOURCE_MISMATCH")
    strict = _strict_attempts(data, prediction, extra, days, grid, policy, reference)
    _log("B149R1_COMMON_EXECUTION_COMPLETED", combinations=len(strict),
         blockers=dict(Counter(r["reason"] for r in strict)), candidates=len(axis))
    mirrors = (("B1_49", baseline, 0, "A4"), ("B1_48", source["baseline_history"], 4, legacy.ARMS[4]))
    archive = {}
    masks = legacy.slice_masks(data, days)
    with (gzip.open(OUTPUT / FILES[1], "xt", encoding="utf-8", newline="", compresslevel=6) as lot_stream,
          gzip.open(OUTPUT / FILES[2], "xt", encoding="utf-8", newline="", compresslevel=6) as day_stream):
        lots, marks = csv.writer(lot_stream, lineterminator="\n"), csv.writer(day_stream, lineterminator="\n")
        lots.writerow(LOT_HEADER)
        marks.writerow(DAY_HEADER)
        for horizon, fee in product(pinned.HORIZONS, pinned.FEES):
            key = f"light_H{horizon}_{fee}bp"
            book, holdings, exits = _archive_book(data, prediction, extra, days, horizon, fee, reference)
            parity = _baseline_parity(book, mirrors, key, calendar[days].tolist())
            attribution = _attribute(data, days, book, holdings, exits, horizon, fee, lots, marks)
            metrics = {window: legacy.metrics(book, mask, data["amount20"]) for window, mask in masks.items()}
            archive[key] = {"bit_parity": parity, "attribution": attribution, "metrics": metrics,
                            "ledger": book["ledger"]}
            _log("B149R1_A4_ARCHIVE_RECONCILED", family=key, lots=attribution["economic_lots"],
                 per_lot_days=attribution["per_lot_day_rows"])
    verdict = {
        "status": "PARTIAL_A4_ARCHIVE_REPRODUCED_R1_EXECUTION_UNKNOWN", **FLAGS,
        "scope": {"source_commit": "78620b655787925f0e206a4ab6e35706351ce148",
                  "first": FIRST, "last": LAST, "sessions": SESSIONS, "horizons": list(pinned.HORIZONS),
                  "fees_bp": list(pinned.FEES), "legacy_financial_values": "LEGACY_RESEARCH_VALUATION_NOT_EXECUTION_FACT",
                  "identity_query_schedule": "HYPOTHETICAL_09:20_CN_DECISION_09:25_CN_AUCTION_QUERY_ONLY",
                  "r1_assumption": "PREREGISTERED_PRICE_TAKING_SIMULATION_CONDITIONAL; ZERO ATTESTED OPENING FILLS"},
        "baseline_b149": {"bytes": PRIOR_BYTES, "sha256": PRIOR_SHA},
        "source": receipt, "lineage_receipt": {"path": lineage.name, "sha256": lineage_sha,
                                               "findings": lineage_findings},
        "pit_identity": identity, "r1_trials": strict, "r1_publishable_models": 0,
        "missing_execution_facts": {
            "signal_asof_collection": "UNKNOWN", "pit_ST_and_executable_eligibility": "UNKNOWN",
            "verified_raw_preopen_price_band_and_share_rules": "UNKNOWN",
            "signed_09_25_event_price_and_capacity": "UNKNOWN",
            "terminal_cancellation_and_fill_identity": "UNKNOWN",
            "held_inventory_corporate_action_ledger": "UNKNOWN",
        },
        "a4_archive": archive, "runtime": {**runtime, "duration_s": clock.monotonic() - started},
    }
    (OUTPUT / FILES[0]).write_bytes(_json_bytes(verdict))
    (OUTPUT / FILES[3]).write_bytes(_brief(verdict))
    originals = []
    for name in FILES:
        path = OUTPUT / name
        if not 0 < path.stat().st_size <= 8_500_000:
            raise RuntimeError(f"B149R1_ORIGINAL_SIZE_LIMIT:{name}:{path.stat().st_size}")
        originals.append({"name": name, "bytes": path.stat().st_size, "sha256": _digest(path)})
    manifest = {"status": verdict["status"], "count": len(originals), "originals": originals}
    with (EVIDENCE / "B1_49_R1_MAC_PREUPLOAD_MANIFEST.json").open("xb") as report:
        report.write(_json_bytes(manifest))
    _log("B149R1_ORIGINALS_READY", count=len(originals), strict_status="UNKNOWN", fit=0)


if __name__ == "__main__":
    main()
