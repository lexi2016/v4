"""Continue a pinned W2 Track B book by one isolated quote-proxy session."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from dataclasses import dataclass
from fractions import Fraction
from hashlib import file_digest
import json
import math
from pathlib import Path
import re
import sys

import numpy as np
import pyarrow.parquet as pq


RUN = Path(__file__).resolve().parent
W2 = Path("/Users/lexi/Desktop/待删除文件夹/V4_W2_R10_FINAL_INTEGRATION_20261207")
HISTORICAL = RUN.parent / "V4_POOL_20Y_PROP_QFQ_20261207"
DAY_IN = RUN / "day_20261207"
BOOK_OUT = RUN / "book_20261207"
DAY = "2026-12-07"
ANCHOR = "2026-12-04"
TRACK_B_FIRST = "2022-01-01"
ARM = "V4_DUALCORE"
COST_BP = 60
W2_POLICY = "8b7afc48237cdc8542870398a0cdb361a8f3fc22daebe0434ca8af98945cdc84"
W2_PRE_DRAW = "0fdd7fe5c2ee961e0458d9062bb4a442f070e8f005db2cbf92688cdb615df000"
W2_REPLAY = "dd30a1dd6aa94c66d48be5d8a62ab0a677af5d04b2be81d1998557e07c978abd"
BASE = "W3_R05_1207_PROP_QFQ_BASE.parquet"
ROUTE = "W3_R05_1207_BREADTH_AND_REGIME.csv"
BRIDGE = "W3_R05_QFQ_SCALE_BRIDGE.csv"
DATA = "W3_R05_1207_DATA_RECEIPT.json"
B1_SCORES = "W3_R05_1207_B160_FROZEN_SCORES.csv"
B1_INTENT = "W3_R05_1207_B160_INTENT.json"
PFT_SCORES = "W3_R05_1207_OLD28_FROZEN_SCORES.csv"
PFT_INTENT = "W3_R05_1207_PFT_CARRY_FORWARD_INTENT.json"
PLAN = "W3_R05_1208_DUALCORE_RESEARCH_INTENT.json"
FROZEN_PFT_GATE_SHA = "f57c32b3c02b9521ca88b9dca2ba50c09e491389c48e855bd4e39cd7a572c41f"
LOT_HORIZON = {"B1": 10, "PFT": 5}
ANCHOR_VALUES = {
    "nav": 1.3778407777908472,
    "cash": 0.42467412370370505,
    "holdings_value": 0.9531666540871422,
    "pft_weight": 0.42981852470081783,
}
SAFETY = {
    "RESEARCH_ONLY": True, "FIT": 0, "orders_sent": False,
    "production_allowed": False, "buy_gate_updated": False,
    "port_accesses": {"8873": 0, "18874": 0}, "B2_run_count": 0,
}
PRICE_COLUMNS = ("trade_date", "ts_code", "open", "close", "raw_open", "raw_high",
                 "raw_low", "raw_close", "volume", "qfq_relative_factor")
REPLAY_FILES = ("W2_DAILY_LEDGER.csv", "W2_TARGETS.csv", "W2_LOT_EVENTS.csv")
LOT_FIELDS = ("leg", "signal_date", "entry_date", "code", "holding_sessions", "due_date_if_observed",
              "sessions_until_due", "shares", "entry_notional", "entry_fee", "w2_scale_close_mark",
              "current_close_quote_observed", "current_open_proxy_tradable", "market_value")
SHA = re.compile(r"[0-9a-f]{64}")


def sha(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def pin(path, identity):
    expected = identity if isinstance(identity, str) else identity["sha256"]
    if not SHA.fullmatch(expected) or path.is_symlink() or not path.is_file():
        raise ValueError(f"Invalid pinned source: {path.name}")
    if not isinstance(identity, str) and path.stat().st_size != identity["bytes"]:
        raise ValueError(f"Pinned source length mismatch: {path.name}")
    if sha(path) != expected:
        raise ValueError(f"Pinned source SHA mismatch: {path.name}")


def identity(path):
    return {"bytes": path.stat().st_size, "sha256": sha(path)}


def read_json(path):
    return json.loads(path.read_bytes())


def no_network():
    def deny(event, _args):
        if event.startswith("socket."):
            raise PermissionError("W3 book is a network-denied offline replay")
    sys.addaudithook(deny)


def require_close(actual, expected, name):
    if not math.isclose(float(actual), float(expected), rel_tol=1e-12, abs_tol=1e-12):
        raise ArithmeticError(f"{name} differs: {actual} vs {expected}")


def safety(receipt):
    for key in ("RESEARCH_ONLY", "FIT", "orders_sent", "production_allowed",
                "buy_gate_updated", "port_accesses"):
        if type(receipt.get(key)) is not type(SAFETY[key]) or receipt[key] != SAFETY[key]:
            raise ValueError(f"Missing or inconsistent safety attestation: {key}")


def load_runtime():
    policy_file = W2 / "W2_R10_POLICY_LOCK.json"
    manifest_file = W2 / "PRE_DRAW_MANIFEST_LOCK.json"
    pin(policy_file, W2_POLICY)
    pin(manifest_file, W2_PRE_DRAW)
    policy = read_json(policy_file)
    manifest = read_json(manifest_file)
    safety(policy["safety"])
    if manifest.get("policy_lock_sha256") != W2_POLICY or ARM not in manifest["required_arms"]:
        raise ValueError("W2 manifest does not bind the requested book and policy")
    parser_inputs = (
        "w2_freeze_targets.py", "w2_inputs.py", "w2_develop.py", "w2_factors.py",
        "w2_book.py", "wave1_netting.py", "wave1_transition.py",
        "frozen/W2_FROZEN_SIGNALS.parquet", "frozen/W2_CALENDAR.csv",
        "frozen/W2_INTENT_RECEIPT.json",
    )
    for relative in parser_inputs:
        pin(W2 / relative, manifest["files"][relative])
    replay = W2 / "replay" / "TRACK_B"
    replay_receipt = replay / "W2_REPLAY_RECEIPT.json"
    pin(replay_receipt, W2_REPLAY)
    trace = read_json(replay_receipt)
    safety(trace["safety"])
    if (trace.get("book_scope") != "TRACK_B" or trace.get("status") != "REPLAY_COMPLETE"
            or trace.get("policy_lock_sha256") != W2_POLICY
            or trace.get("pre_draw_manifest_sha256") != W2_PRE_DRAW):
        raise ValueError("W2 Track B archive does not match the locked simulation")
    for name in REPLAY_FILES:
        pin(replay / name, trace["files"][f"replay/TRACK_B/{name}"])

    # The archived module's relative default Source is obsolete after its move.
    # Only redirect the path within this process. The frozen loader keeps its
    # own signed checks and the absolute old-generation custody keys.
    sys.path.insert(0, str(W2))
    try:
        import w2_book
        import w2_freeze_targets
        import w2_inputs
    finally:
        sys.path.pop(0)
    path_source = HISTORICAL.resolve(strict=True)
    if HISTORICAL.is_symlink() or path_source != HISTORICAL:
        raise ValueError("Historical folder is not the canonical old generation")
    w2_inputs.SOURCE = path_source
    checked, alpha, _factors, arms = w2_freeze_targets._policy(W2_POLICY)
    if checked != policy or ARM not in arms:
        raise ValueError("W2 modules did not reproduce the verified policy")
    return w2_book, w2_freeze_targets, w2_inputs, policy, alpha, replay


def load_day():
    receipt_path = DAY_IN / DATA
    receipt_sha_before = sha(receipt_path)
    receipt = read_json(receipt_path)
    safety(receipt)
    if (receipt.get("date") != DAY or not receipt.get("old_generation")
            or not receipt.get("new_generation")
            or receipt.get("all_current_days_factor_is_one") is not True):
        raise ValueError("Unbound new append generation, date, or price basis")
    for item in (BASE, ROUTE, BRIDGE):
        pin(DAY_IN / item, receipt["files"][item])
    with (DAY_IN / ROUTE).open(newline="", encoding="utf-8-sig") as stream:
        routes = list(csv.DictReader(stream))
    if len(routes) != 1 or routes[0]["trade_date"] != DAY or routes[0]["market_regime"] not in {
            "R1", "R2", "R3", "R4", "R5"}:
        raise ValueError("Missing signed one-session market regime")
    with (DAY_IN / BRIDGE).open(newline="", encoding="utf-8-sig") as stream:
        bridge = load_bridge(csv.DictReader(stream))
    quotes = pq.read_table(DAY_IN / BASE, columns=list(PRICE_COLUMNS)).to_pylist()
    if len(quotes) != receipt["base_rows"] or sha(receipt_path) != receipt_sha_before:
        raise ValueError("Recomputed one-day source count or receipt hash differs")
    return quotes, bridge, int(routes[0]["market_regime"][1:]), receipt, receipt_sha_before


def load_bridge(rows):
    result = {}
    for row in rows:
        code = row["ts_code"]
        ratio = float(row["old_history_to_new_scale"])
        if (not code or code in result or row["effective_date"] != DAY
                or not math.isfinite(ratio) or ratio <= 0 or float(row["new_qfq_factor_today"]) != 1):
            raise ValueError(f"Invalid same-day adjustment bridge: {code}")
        result[code] = ratio
    return result


@dataclass(frozen=True)
class ExecutionTape:
    days: np.ndarray
    codes: np.ndarray
    regimes: np.ndarray
    confirmed: np.ndarray
    op: np.ndarray
    cl: np.ndarray
    tradable: np.ndarray
    up: np.ndarray
    down: np.ndarray


def append_execution_day(tape, quotes, bridge, regime, confirming):
    if (str(tape.days[-1]) != ANCHOR or not 1 <= regime <= 5
            or tape.cl.shape != tape.op.shape
            or tape.cl.shape != (len(tape.days), len(tape.codes))):
        raise ValueError("Expected unchanged W2 Tape at the final 12/04 session")
    code_map = {str(code): i for i, code in enumerate(tape.codes)}
    n = len(code_map)
    p_open = np.full(n, np.nan)
    p_close = np.full(n, np.nan)
    tradable = np.zeros(n, dtype=bool)
    up = np.zeros(n, dtype=bool)
    down = np.zeros(n, dtype=bool)
    valid = np.isfinite(tape.cl)
    reverse = valid[::-1].argmax(axis=0)
    last = tape.cl[len(tape.cl) - 1 - reverse, np.arange(n)]
    seen = set()
    bridge_applied = set()
    for row in quotes:
        code = row["ts_code"]
        if not code or code in seen or str(row["trade_date"]) != DAY:
            raise ValueError("New tape contains wrong session, blank code or duplicate")
        seen.add(code)
        if float(row["qfq_relative_factor"]) != 1:
            raise ValueError(f"Unexpected unanchored new-day quote: {code}")
        idx = code_map.get(code)
        if idx is None:
            continue
        numerator = bridge.get(code, 1.0)
        if code in bridge:
            bridge_applied.add(code)
        p_open[idx] = float(row["open"]) / numerator
        p_close[idx] = float(row["close"]) / numerator
        tradable[idx] = bool(row["volume"] > 0 and p_open[idx] > 0 and np.isfinite(p_open[idx]))
        raw = row["raw_open"]
        if raw > 0 and raw == row["raw_high"] == row["raw_low"] == row["raw_close"]:
            movement = p_close[idx] - last[idx]
            up[idx] = movement > 1e-12
            down[idx] = movement < -1e-12
    regimes = np.append(tape.regimes, regime)
    confirmed = confirming(regimes)
    if not np.array_equal(confirmed[:-1], tape.confirmed):
        raise ValueError("Regime extension changed historical confirmations")
    result = ExecutionTape(
        np.append(tape.days, np.datetime64(DAY)), tape.codes, regimes, confirmed,
        np.vstack((tape.op, p_open)), np.vstack((tape.cl, p_close)),
        np.vstack((tape.tradable, tradable)), np.vstack((tape.up, up)), np.vstack((tape.down, down)),
    )
    join = {
        "new_quote_codes": len(seen), "codes_in_w2_tape": len(seen.intersection(code_map)),
        "new_codes_outside_w2_tape": len(seen.difference(code_map)),
        "bridge_codes_available_in_w2_tape": sorted(bridge_applied),
        "bridge_codes_not_mapped_on_new_day": sorted(set(bridge).difference(bridge_applied)),
    }
    return result, join


def existing_csv(path, day_field=None, day=None):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            if (row["arm"] == ARM and row["cost_bp"] == str(COST_BP)
                    and (day_field is None or row[day_field] == day)):
                yield row


def reconstruct_positions(events, tape, observed):
    sessions = {str(day): d for d, day in enumerate(tape.days)}
    indexes = {str(code): c for c, code in enumerate(tape.codes)}
    obs = sessions[observed]
    rows = []
    for lot in events:
        entry, exit_date = lot.get("entry_date"), lot.get("exit_date")
        if not entry or entry > observed or (exit_date and exit_date <= observed):
            continue
        code = indexes[lot["code"]]
        entry_index = sessions[entry]
        due_index = entry_index + lot["holding_sessions"]
        entry_price = Fraction(str(float(tape.op[entry_index, code])))
        shares = lot["entry_notional"] / entry_price
        mark = entry_price
        for date_index in range(entry_index, obs + 1):
            for prices in (tape.op, tape.cl):
                quote = float(prices[date_index, code])
                if math.isfinite(quote) and quote > 0:
                    mark = Fraction(str(quote))
        rows.append({
            "leg": lot["leg"], "signal_date": lot["signal_date"], "entry_date": entry, "code": lot["code"],
            "holding_sessions": lot["holding_sessions"],
            "due_date_if_observed": str(tape.days[due_index]) if due_index < len(tape.days) else None,
            "sessions_until_due": due_index - obs,
            "shares": shares, "entry_notional": lot["entry_notional"], "entry_fee": lot["entry_fee"],
            "w2_scale_close_mark": mark,
            "current_close_quote_observed": bool(np.isfinite(tape.cl[obs, code]) and tape.cl[obs, code] > 0),
            "current_open_proxy_tradable": bool(tape.tradable[obs, code]),
            "market_value": shares * mark,
        })
    return sorted(rows, key=lambda row: (row["leg"], row["entry_date"], row["code"]))


def verify_position_value(positions, daily, name):
    value = sum(row["market_value"] for row in positions)
    pft_value = sum(row["market_value"] for row in positions if row["leg"] == "PFT")
    require_close(value, daily["holdings_value"], f"{name} lot market value")
    require_close(float(pft_value) / daily["nav"], daily["pft_weight"], f"{name} lot PFT weight")


def lot_key(row):
    return tuple(row[field] for field in ("leg", "signal_date", "entry_date", "code"))


def verify_anchor(book, tape, prior):
    row = book.daily[-2]
    if row["trade_date"] != ANCHOR or len(book.daily) != 1193:
        raise ValueError("W3 must continue the exact 1,192-session old Track B book")
    signed = list(existing_csv(prior / REPLAY_FILES[0], "trade_date", ANCHOR))
    if len(signed) != 1:
        raise ValueError("Expected precisely one signed last-session ledger row")
    for key, expected in ANCHOR_VALUES.items():
        require_close(signed[0][key], expected, f"signed anchor {key}")
        require_close(row[key], signed[0][key], f"replayed anchor {key}")
    old_positions = reconstruct_positions(book.lots, tape, ANCHOR)
    archived = {lot_key(lot): lot for lot in existing_csv(prior / REPLAY_FILES[2])
                if lot["status"] == "RIGHT_CENSORED_EXIT" and lot["entry_date"]}
    if len(old_positions) != 75 or len(archived) != 75 or {lot_key(lot) for lot in old_positions} != set(archived):
        raise ValueError("Historical 75 exact lots failed to reproduce")
    for lot in old_positions:
        signed = archived[lot_key(lot)]
        for name in ("entry_notional", "entry_fee"):
            require_close(lot[name], signed[name], f"anchor lot {name}")
    verify_position_value(old_positions, row, ANCHOR)
    signed_pending = {lot["leg"]: json.loads(lot["ordered_pick_codes"])
                      for lot in existing_csv(prior / REPLAY_FILES[1], "signal_date", ANCHOR)}
    observed_pending = {item["leg"]: json.loads(item["ordered_pick_codes"])
                        for item in book.targets if item["signal_date"] == ANCHOR
                        and item["scheduled_entry"] == DAY}
    if signed_pending != observed_pending or {k: len(v) for k, v in observed_pending.items()} != {"B1": 5, "PFT": 5}:
        raise ValueError("W2 pending 5+5 target assignment failed exact reproduction")
    due = {lot_key(lot) for lot in old_positions if lot["sessions_until_due"] <= 1}
    due_counts = {leg: sum(key[0] == leg for key in due) for leg in LOT_HORIZON}
    if due_counts != {"B1": 5, "PFT": 5}:
        raise ValueError(f"W2 expected 5+5 lots scheduled to exit on or before 12/07, got {due_counts}")
    return old_positions, observed_pending, due


def validate_day_flows(daily, previous, events, old_due):
    sells = [event for event in events if event.get("exit_date") == DAY]
    buys = [event for event in events if event.get("entry_date") == DAY]
    attempts = [event for event in events if event["signal_date"] == ANCHOR
                and event["scheduled_entry"] == DAY]
    if {leg: sum(e["leg"] == leg for e in attempts) for leg in LOT_HORIZON} != {"B1": 5, "PFT": 5}:
        raise ValueError("One-session replay lost an issued 12/04 attempt")
    closed = {lot_key(event) for event in sells}
    if not closed.issubset(old_due):
        raise ValueError("Unexpired W2 lots must not exit during the append")
    if {lot_key(event) for event in buys} != {lot_key(event) for event in attempts if event.get("entry_date")}:
        raise ValueError("New-day fills fall outside the 12/04 released order list")
    gross_buy = sum((event["entry_notional"] for event in buys), Fraction(0))
    gross_sell = sum((event["exit_notional"] for event in sells), Fraction(0))
    buy_fee = sum((event["entry_fee"] for event in buys), Fraction(0))
    sell_fee = sum((event["exit_fee"] for event in sells), Fraction(0))
    net_buy = daily["buy_notional"]
    net_sell = daily["sell_notional"]
    fee = daily["fee"]
    require_close(buy_fee + sell_fee, fee, "reconciled fee allocation")
    require_close(fee, (net_buy + net_sell) * COST_BP / 20_000, "external only one-way fee")
    by_code_leg = defaultdict(Fraction)
    raw_entries, raw_exits = defaultdict(Fraction), defaultdict(Fraction)
    for event in buys:
        by_code_leg[event["code"], event["leg"]] += event["entry_notional"]
        raw_entries[event["code"]] += event["entry_notional"]
    for event in sells:
        by_code_leg[event["code"], event["leg"]] -= event["exit_notional"]
        raw_exits[event["code"]] += event["exit_notional"]
    leg_buy, leg_sell = defaultdict(Fraction), defaultdict(Fraction)
    for (code, _leg), delta in by_code_leg.items():
        if delta > 0:
            leg_buy[code] += delta
        elif delta < 0:
            leg_sell[code] -= delta
    gross_leg_buy, gross_leg_sell = sum(leg_buy.values()), sum(leg_sell.values())
    require_close(daily["gross_fee"], (gross_leg_buy + gross_leg_sell) * Fraction(COST_BP, 20_000),
                  "W2 gross fees after netting within each leg")
    require_close(float(gross_leg_buy) - net_buy, float(gross_leg_sell) - net_sell,
                  "matched internal cross-leg notional")
    require_close(daily["fee_savings"], daily["gross_fee"] - fee, "cross-leg fee savings")
    require_close(daily["cash"], previous["cash"] + net_sell - net_buy - fee, "cash delta from net fills")
    require_close(daily["nav"], daily["cash"] + daily["holdings_value"], "end-of-day NAV identity")
    if daily["accounting_error"] >= 1e-9:
        raise ArithmeticError("Exact W2 accounting exceeds declared tolerance")

    stock_crosses = []
    for code in sorted(set(raw_entries).intersection(raw_exits)):
        matched = min(leg_buy[code], leg_sell[code])
        rolled_within_legs = min(raw_entries[code], raw_exits[code]) - matched
        stock_crosses.append({"code": code, "gross_lot_buy": float(raw_entries[code]),
                              "gross_lot_sell": float(raw_exits[code]),
                              "netted_within_legs_notional": float(rolled_within_legs),
                              "crossed_notional": float(matched),
                              "cross_leg_fee_saved": float(matched * Fraction(COST_BP, 10_000))})
    require_close(sum(e["crossed_notional"] for e in stock_crosses), float(gross_leg_buy) - net_buy,
                  "same-code cross-leg netting details")
    require_close(sum(e["netted_within_legs_notional"] for e in stock_crosses), gross_buy - gross_leg_buy,
                  "same-code lot rollovers within a leg")
    return {
        "expected_due_by_leg": {leg: sum(key[0] == leg for key in old_due) for leg in LOT_HORIZON},
        "actual_exits_by_leg": {leg: sum(e["leg"] == leg for e in sells) for leg in LOT_HORIZON},
        "actual_entries_by_leg": {leg: sum(e["leg"] == leg for e in buys) for leg in LOT_HORIZON},
        "remaining_due_lots": [dict(zip(("leg", "signal_date", "entry_date", "code"), key, strict=True))
                                for key in sorted(old_due - closed)],
        "entry_outcomes": {leg: {status: sum(e["leg"] == leg and status == e["status"] for e in attempts)
                                 for status in sorted({e["status"] for e in attempts if e["leg"] == leg})}
                           for leg in LOT_HORIZON},
        "gross_entry_notional": float(gross_buy), "gross_exit_proceeds": float(gross_sell),
        "net_exit_proceeds_after_allocated_fee": float(gross_sell - sell_fee),
        "net_external_buys": net_buy, "net_external_sells": net_sell, "actual_fee": fee,
        "gross_buy_after_netting_within_legs": float(gross_leg_buy),
        "gross_sell_after_netting_within_legs": float(gross_leg_sell),
        "netting_within_legs_notional": sum(e["netted_within_legs_notional"] for e in stock_crosses),
        "netting_fee_saved": daily["fee_savings"], "netting_saved_bp": daily["fee_savings_bp"],
        "same_code_netting_details": stock_crosses,
        "cash_delta": daily["cash"] - previous["cash"],
        "close_nav_change": daily["nav"] / previous["nav"] - 1,
        "cash_and_holdings_accounting_error": daily["accounting_error"],
    }



def pick_b1(ranked, positions, next_slot, tape, begin, max_seats):
    dates = {str(day): i for i, day in enumerate(tape.days)}
    b1 = [lot for lot in positions if lot["leg"] == "B1"]
    owned = {lot["code"] for lot in b1}
    relevant = [lot for lot in b1
                if (dates[lot["entry_date"]] - begin) % LOT_HORIZON["B1"] == next_slot]
    retained = [lot for lot in relevant if lot["sessions_until_due"] > 1]
    capacity = max_seats - len(retained)
    if not 0 <= capacity <= max_seats:
        raise ValueError("Current B1 terminal holdings exceed W2 slot capacity")
    return {
        "B1_held_codes_at_1207_close": sorted(owned),
        "next_slot_index_zero_based": next_slot,
        "slot_lots_due_next_or_overdue": [lot["code"] for lot in relevant if lot not in retained],
        "slot_retained_over_next_session": [lot["code"] for lot in retained],
        "slot_capacity_before_open_execution": capacity,
        "excluded_currently_held_candidates_in_score_order": [code for code in ranked if code in owned],
        "ordered_candidate_codes": [code for code in ranked if code not in owned][:capacity],
    }


def exact_rank(value):
    rank = float(value)
    if not math.isfinite(rank) or rank <= 0 or not rank.is_integer():
        raise ValueError("B1 entry rank must be a positive integer")
    return int(rank)


def next_b1_intent(tape, positions, start, engine, alpha, daily, data_sha):
    folder = RUN / "strategy_20261207"
    receipt_file = folder / B1_INTENT
    if not receipt_file.exists():
        return {"status": "B1_SCORE_RECEIPT_NOT_AVAILABLE"}
    receipt_sha = sha(receipt_file)
    receipt = read_json(receipt_file)
    safety(receipt)
    confirmed = int(tape.confirmed[-1])
    route = int(tape.regimes[-1])
    tier = engine.TIER[confirmed - 1]
    pft_active_under_old_rule = route == 1
    if (receipt.get("status") != "B160_FROZEN_RESEARCH_INTENT_FORMED"
            or receipt.get("signal_date") != DAY or receipt.get("intended_trade_date") != "2026-12-08"
            or receipt.get("append_receipt_sha256") != data_sha
            or receipt.get("market_regime") != f"R{route}"
            or receipt.get("confirmed_regime") != f"R{confirmed}"
            or receipt.get("holding_sessions") != LOT_HORIZON["B1"]
            or receipt.get("tier_fraction") != float(tier)):
        raise ValueError("B1 frozen scores do not bind the same session, route, or B1 TIER")
    scores = folder / B1_SCORES
    pin(scores, receipt["scores_sha256"])
    eligible = []
    codes = set()
    with scores.open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            code = row["ts_code"]
            if not code or code in codes or row["trade_date"] != DAY:
                raise ValueError("B1 frozen score history contains duplicate or mixed-date keys")
            codes.add(code)
            if row["edge_eligible"] == "True":
                if float(row["edge_rank_pct"]) > .8 or not math.isfinite(float(row["raw_score"])):
                    raise ValueError("B1 ranked shortlist violated the locked EDGE or score rule")
                eligible.append((exact_rank(row["b160_entry_rank"]), code))
            elif row["edge_eligible"] != "False" or row["b160_entry_rank"]:
                raise ValueError("B1 inactive or unscored row enters the candidate list")
    ranked = [code for _, code in sorted(eligible)]
    if (len(codes) != receipt["score_rows"] or len(ranked) != receipt["edge_eligible"]
            or sorted(rank for rank, _ in eligible) != list(range(1, len(eligible) + 1))
            or ranked[:engine.CODES_PER_SLOT] != receipt["entry_candidates_top5"]):
        raise ValueError("B1 frozen score order or original candidate count mismatch")
    if sha(receipt_file) != receipt_sha:
        raise ValueError("B1 signal receipt changed during ranked candidate selection")
    possible = ranked if tier else []
    slot = (len(tape.days) - start) % LOT_HORIZON["B1"]
    picked = pick_b1(possible, positions, slot, tape, start, engine.CODES_PER_SLOT)
    ticket = ((1 - alpha) if pft_active_under_old_rule else Fraction(1))
    ticket *= tier / LOT_HORIZON["B1"] / engine.CODES_PER_SLOT
    return {
        "status": "B1_INTEGRATED_RESEARCH_INTENT_FORMED",
        "intended_trade_date": receipt["intended_trade_date"],
        "B1_standalone_frozen_TOP5": receipt["entry_candidates_top5"],
        "B1_input_signal_receipt_sha256": receipt_sha,
        "B1_input_scores_sha256": receipt["scores_sha256"],
        "target_weight_per_ticket": float(ticket),
        "target_quote_proxy_cash_per_ticket_before_next_open_limits": float(ticket) * daily["nav"],
        "selection_basis": "W2 dynamic B1 TIER, unchanged EDGE eligible rank, exclude all held B1 codes "
                           "on the signal close. W2 next H10 sleeve can allocate at most five minus held "
                           "non-expiring lots. Eligibility at 12/08 open and fills remain unknown.",
        "PFT_companion_rank": "NOT_SUPPLIED",
    } | picked


def csv_number(value):
    return float(value) if isinstance(value, Fraction) else value


def emit_csv(path, fields, rows):
    with path.open("x", encoding="utf-8", newline="") as buffer:
        writer = csv.DictWriter(buffer, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: csv_number(row.get(field)) for field in fields})


def emit_json(path, payload):
    with path.open("x", encoding="utf-8") as buffer:
        json.dump(payload, buffer, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
        buffer.write("\n")


def run():
    no_network()
    if BOOK_OUT.exists() or BOOK_OUT.is_symlink():
        raise ValueError(f"Book output already exists and cannot be overwritten: {BOOK_OUT}")
    engine, frozen, inputs, policy, alpha, signed_replay = load_runtime()
    quotes, bridge, regime, data_receipt, data_sha = load_day()
    tape = inputs.load_frozen(policy, include_signal_inputs=False)
    start, hist_stop = frozen._range(tape, engine.SCOPE_B)
    # Read all arm entries for archival schema validation; run only the requested arm.
    required_arms = tuple(read_json(W2 / "PRE_DRAW_MANIFEST_LOCK.json")["required_arms"])
    intents = frozen._read_plans(tape, required_arms, start, hist_stop)[ARM]
    confirming = sys.modules["w2_pinned_b160_engine"].confirm_states
    continued, join = append_execution_day(tape, quotes, bridge, regime, confirming)
    del tape
    # The engine acts on the previous session's pending orders. This placeholder
    # is consumed only after 12/07 accounting. It asserts no real signal and is
    # never emitted, used to compute 12/08 trades, or delivered as a held target.
    intents[hist_stop] = {leg: engine.Intent((), Fraction(0), False) for leg in engine.legs_for(ARM)}
    book = engine.simulate(continued, ARM, alpha, COST_BP, start, hist_stop + 1,
                           scope=engine.SCOPE_B, intents=intents, keep_events=True)
    old_positions, pending, old_due = verify_anchor(book, continued, signed_replay)
    daily = book.daily[-1]
    positions = reconstruct_positions(book.lots, continued, DAY)
    verify_position_value(positions, daily, DAY)
    flows = validate_day_flows(daily, book.daily[-2], book.lots, old_due)
    b1_signal = next_b1_intent(continued, positions, start, engine, alpha, daily, data_sha)
    selected = [row for row in book.lots
                if row.get("scheduled_entry") == DAY or row.get("exit_date") == DAY
                or (row.get("entry_date") and lot_key(row) in old_due)]
    rejected = sorted({row["code"] for row in selected
                       if row["status"] == "REJECTED_BUY_MISSING_OR_SUSPENDED"})
    carried = sorted({row["code"] for row in positions if not row["current_close_quote_observed"]})
    if daily["trade_date"] != DAY or sha(DAY_IN / DATA) != data_sha:
        raise ValueError("Final physical date or signed data receipt drift")
    for name in (BASE, ROUTE, BRIDGE):
        pin(DAY_IN / name, data_receipt["files"][name])

    BOOK_OUT.mkdir()
    names = {
        "W3_R05_1207_V4_DUALCORE_BOOK.csv": (engine.DAILY_FIELDS, book.daily[-2:]),
        "W3_R05_1207_V4_DUALCORE_HELD_LOTS.csv": (LOT_FIELDS, positions),
        "W3_R05_1207_V4_DUALCORE_EXECUTION_EVENTS.csv": (engine.LOT_FIELDS, selected),
    }
    for name, (fields, rows) in names.items():
        emit_csv(BOOK_OUT / name, fields, rows)
    emit_json(BOOK_OUT / "W3_R05_1207_BOOK_RECEIPT.json", {
        **SAFETY,
        "status": "BOOK_CONTINUATION_COMPLETE_PENDING_INDEPENDENT_REVIEW",
        "date": DAY, "scope": "W2 Track B 60bp V4_DUALCORE close-to-close book continuation",
        "W2_policy_sha256": W2_POLICY, "W2_pre_draw_sha256": W2_PRE_DRAW,
        "W2_track_b_replay_receipt_sha256": W2_REPLAY,
        "W3_data_receipt_sha256": data_sha,
        "W3_data_files": {name: data_receipt["files"][name] for name in (BASE, ROUTE, BRIDGE)},
        "old_generation": data_receipt["old_generation"],
        "new_generation": data_receipt["new_generation"],
        "prior_replay_sessions": len(book.daily) - 1, "alpha": float(alpha),
        "prior_daily": book.daily[-2], "current_daily": daily,
        "prior_held_lot_count": len(old_positions),
        "current_held_lot_count": len(positions),
        "current_held_lot_count_by_leg": {leg: sum(row["leg"] == leg for row in positions)
                                          for leg in LOT_HORIZON},
        "anchor_frozen_pending_5_plus_5": pending,
        "current_execution_flows": flows,
        "current_market_regime": f"R{regime}", "current_B1_confirmed_regime": f"R{continued.confirmed[-1]}",
        "new_price_join": join,
        "missing_or_suspended_entry_proxy_codes": rejected,
        "open_positions_carried_prior_or_open_marks_when_close_quote_missing": carried,
        "current_model_signals": "NOT_CONSUMED_BY_1207_SETTLEMENT",
        "dec_08_integrated_B1_intent": b1_signal,
        "dec_08_full_dualcore_pending_intents": "NOT_ISSUED_WITHOUT_NEW_PFT_RANK",
        "execution_basis": "W2 share units. New open/close are divided by each signed old-history-to-new "
                           "scale bridge. W2 suspended/unfillable proxy handling precedes cash and same-code "
                           "settlement. Old positions are not rescaled. Quote proxies are historical research.",
        "files": {name: identity(BOOK_OUT / name) for name in names},
    })
    print(json.dumps({"status": "BOOK_CONTINUATION_COMPLETE", "path": str(BOOK_OUT),
                      "date": DAY, "nav": daily["nav"], "held_lots": len(positions)}, ensure_ascii=False))



def slot_from_sessions_until_due(positions, leg, horizon, prior_sessions, seat_limit, ranked, exclude_owned):
    eligible = [row for row in positions if row["leg"] == leg]
    owned = {row["code"] for row in eligible}
    relevant = [row for row in eligible if int(row["sessions_until_due"]) % horizon == 1]
    retained = [row["code"] for row in relevant if int(row["sessions_until_due"]) > 1]
    due = [row["code"] for row in relevant if int(row["sessions_until_due"]) <= 1]
    capacity = seat_limit - len(retained)
    if not 0 <= capacity <= seat_limit or len(ranked) != len(set(ranked)):
        raise ValueError(f"Unusable {leg} slot or duplicate frozen ranked codes")
    picks = [code for code in ranked if not exclude_owned or code not in owned][:capacity]
    return {
        "next_slot_index_zero_based": prior_sessions % horizon,
        "slots_available_before_next_open": capacity,
        "due_or_overdue_in_next_slot": due,
        "retained_not_due_in_next_slot": retained,
        "candidate_codes": picks,
        "selected_codes_already_held_in_same_leg_other_cohorts": sorted(set(picks).intersection(owned)),
    }


def load_pft_rank(book):
    folder = RUN / "strategy_20261207"
    pft_receipt_path = folder / PFT_INTENT
    pft_receipt_sha = sha(pft_receipt_path)
    pft = read_json(pft_receipt_path)
    safety(pft)
    if (pft.get("status") != "PFT_OLD28_FROZEN_RESEARCH_INTENT_FORMED"
            or pft.get("model") != "OLD28" or pft.get("leg") != "PFT-FINAL"
            or pft.get("track") != "MAIN" or pft.get("market_regime") != "R1"
            or pft.get("execution_route") != "OLD28_R1" or pft.get("frozen_stock_guard") != "UNFILTERED"
            or pft.get("frozen_pft_final_gate") != "R1_PLUS_R2_LOW_BREADTH"
            or pft.get("signal_date") != DAY or pft.get("intended_trade_date") != "2026-12-08"
            or pft.get("holding_sessions") != 5
            or pft.get("shareholder_count_basis") != "ASOF_20261204_WEEKEND_CARRY_FORWARD_DISCLOSED"
            or pft.get("holder_disclosure_date_cutoff") != "strictly before D"
            or pft.get("holder_vintage_last_requested_date") != ANCHOR
            or pft["input_pins"].get(str(DAY_IN / DATA)) != book["W3_data_receipt_sha256"]):
        raise ValueError("Unmatched OLD28 carry-forward source, date, gate, or causal holder vintage")
    gate = W2.parent / "PFT_FINAL_01_20261207" / "model" / "PFT_FINAL_GATE_LOCK.json"
    if pft["input_pins"].get(str(gate)) != FROZEN_PFT_GATE_SHA:
        raise ValueError("OLD28 carry-forward does not bind original market/stock gate")
    pin(gate, FROZEN_PFT_GATE_SHA)
    pft_scores = folder / PFT_SCORES
    pin(pft_scores, pft["score_sha256"])
    ranked, seen = [], set()
    with pft_scores.open(newline="", encoding="utf-8-sig") as buffer:
        for row in csv.DictReader(buffer):
            code = row["ts_code"]
            if (row["trade_date"] != DAY or row["market_regime"] != "R1" or not code
                    or code in seen or not math.isfinite(float(row["raw_score"]))):
                raise ValueError("Unusable OLD28 daily candidate")
            seen.add(code)
            if row["stock_guard_pass"] != "True":
                raise ValueError("OLD28 unfiltered frozen input does not cover clean frozen ranking")
            ranked.append((exact_rank(row["rank_in_pool"]), code))
    order = sorted(ranked)
    codes = [code for _, code in order]
    if ([rank for rank, _ in order] != list(range(1, len(order) + 1))
            or len(order) != pft["score_rows"] or codes[:5] != pft["entry_candidates_top5"]
            or sha(pft_receipt_path) != pft_receipt_sha):
        raise ValueError("OLD28 full frozen ranking or Top5 differs from scored receipt")
    return codes, pft, pft_receipt_sha


def compose_1208(expected_book_sha):
    no_network()
    book_file = BOOK_OUT / "W3_R05_1207_BOOK_RECEIPT.json"
    pin(book_file, expected_book_sha)
    book = read_json(book_file)
    safety(book)
    if (book.get("date") != DAY or book.get("status") != "BOOK_CONTINUATION_COMPLETE_PENDING_INDEPENDENT_REVIEW"
            or book.get("W2_policy_sha256") != W2_POLICY
            or book.get("W2_track_b_replay_receipt_sha256") != W2_REPLAY
            or book.get("current_market_regime") != "R1" or book.get("current_B1_confirmed_regime") != "R1"):
        raise ValueError("The 12/07 body of the research account is unverified or out of scope")
    policy_file = W2 / "W2_R10_POLICY_LOCK.json"
    pin(policy_file, W2_POLICY)
    alpha = Fraction(str(read_json(policy_file)["alpha"]))
    if alpha != Fraction(str(book["alpha"])):
        raise ValueError("Integrated budget does not match the W2 locked alpha")
    positions_name = "W3_R05_1207_V4_DUALCORE_HELD_LOTS.csv"
    positions_path = BOOK_OUT / positions_name
    pin(positions_path, book["files"][positions_name])
    with positions_path.open(newline="", encoding="utf-8-sig") as stream:
        positions = list(csv.DictReader(stream))
    if len(positions) != book["current_held_lot_count"]:
        raise ValueError("Held-lot source does not match the booked count")
    close_nav = book["current_daily"]["nav"]
    prior_sessions = book["prior_replay_sessions"] + 1
    b1 = book["dec_08_integrated_B1_intent"]
    strategy_folder = RUN / "strategy_20261207"
    pin(strategy_folder / B1_INTENT, b1["B1_input_signal_receipt_sha256"])
    pin(strategy_folder / B1_SCORES, b1["B1_input_scores_sha256"])
    b1_slot = slot_from_sessions_until_due(positions, "B1", 10, prior_sessions, 5,
                                          b1["ordered_candidate_codes"], True)
    if (b1["status"] != "B1_INTEGRATED_RESEARCH_INTENT_FORMED"
            or b1_slot["candidate_codes"] != b1["ordered_candidate_codes"]
            or b1_slot["next_slot_index_zero_based"] != b1["next_slot_index_zero_based"]
            or b1_slot["slots_available_before_next_open"] != b1["slot_capacity_before_open_execution"]):
        raise ValueError("Reconstructed H10 next sleeve did not preserve the validated B1 research intent")
    rank, pft, pft_receipt_sha = load_pft_rank(book)
    pft_slot = slot_from_sessions_until_due(positions, "PFT", 5, prior_sessions, 5, rank, False)
    b1_ticket = (1 - alpha) / 10 / 5
    pft_ticket = alpha / 5 / 5
    require_close(float(b1_ticket), b1["target_weight_per_ticket"], "B1 dynamic R1 ticket")
    for output, horizon, ticket in ((b1_slot, 10, b1_ticket), (pft_slot, 5, pft_ticket)):
        output["holding_sessions"] = horizon
        output["target_weight_per_ticket"] = float(ticket)
        output["target_budget_per_ticket_in_close_NAV_units"] = close_nav * float(ticket)
        output["planned_total_weight"] = len(output["candidate_codes"]) * float(ticket)
    target = BOOK_OUT / PLAN
    emit_json(target, {
        **SAFETY,
        "status": "DUALCORE_RESEARCH_INTENT_FORMED_PENDING_INDEPENDENT_REVIEW",
        "signal_date": DAY, "planned_trade_date": "2026-12-08", "arm": ARM,
        "market_regime": book["current_market_regime"], "alpha": float(alpha),
        "close_nav_before_new_intent": close_nav,
        "W2_policy_sha256": W2_POLICY, "book_receipt_sha256": expected_book_sha,
        "held_lots_sha256": book["files"][positions_name]["sha256"],
        "new_input_pins": {
            "B1_INTENT": b1["B1_input_signal_receipt_sha256"], "B1_SCORES": b1["B1_input_scores_sha256"],
            "PFT_CARRY_FORWARD_INTENT": pft_receipt_sha, "PFT_SCORES": pft["score_sha256"],
        },
        "legs": {"B1": b1_slot, "PFT": pft_slot},
        "existing_pft_position_dedup_rule": "Do not exclude otherwise eligible PFT codes held in earlier staggered cohorts.",
        "existing_b1_position_dedup_rule": "Exclude all B1 holdings known on the signal close.",
        "slot_capacity_rule": "W2 5 seats minus old positions in that sleeve with expiry after next open. "
                              "At next open unresolved due lots may prevent executing the planned target.",
        "pft_holder_basis": pft["shareholder_count_basis"],
        "pft_holder_disclosure_date_cutoff": pft["holder_disclosure_date_cutoff"],
        "new_session_execution": "NOT_RUN",
    })
    print(json.dumps({"path": str(target), "sha256": sha(target),
                      "B1_rows": len(b1_slot["candidate_codes"]),
                      "PFT_rows": len(pft_slot["candidate_codes"])}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compose-1208", metavar="BOOK_RECEIPT_SHA256")
    args = parser.parse_args()
    if args.compose_1208:
        compose_1208(args.compose_1208)
    else:
        run()


if __name__ == "__main__":
    main()
