"""Export signed ACT084 evidence and stress fixed notionals holistically, without market access."""
import argparse
from collections import Counter
from decimal import Decimal
import gzip
import json
from math import fsum, isclose
from pathlib import Path

from prepare_act086 import FLAGS, PINS, file_pin, read, upstream, write

CORE = "MODE_A_CORE"
STRICT = "MODE_A_STRICT_B2"
EXIT = "EXIT_1_T10"
BOOKS = ((CORE, EXIT), (STRICT, EXIT), (STRICT, "EXIT_2_T10"))
TIERS = {"S0": ("0.0005", "0.0015"), "S1": ("0.0015", "0.0025"), "S2": ("0.0025", "0.0035")}
TOL = 0.000001
INITIAL = 1_000_000
SSE_2026 = "https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml"
SZSE_2026 = "https://www.szse.cn/lawrules/rule/trade/current/t20260424_620190.html"
SZSE_2023_LOT = "https://www.szse.cn/www/investor/institute/rules/t20230706_601604.html"
SZSE_2020_LIMIT = "https://www.szse.cn/aboutus/trends/conference/t20200821_580925.html"
SSE_AUCTION = "https://one.sse.com.cn/onething/gptz/"


def same(x, y):
    return abs(x-y) < TOL


def max_drawdown(rows, start=INITIAL):
    peak_value = start
    peak_date = None
    low = {"drawdown": 0.0, "peak_date": None, "trough_date": None}
    for row in rows:
        current = row["NAV"]
        if current > peak_value:
            peak_value, peak_date = current, row["date"]
        elif current == peak_value and peak_date is None:
            peak_date = row["date"]
        dd = current / peak_value - 1
        if dd < low["drawdown"]:
            low = {"drawdown": dd, "peak_date": peak_date, "trough_date": row["date"],
                   "peak_NAV_cny": peak_value, "trough_NAV_cny": current}
    low["initial_open_anchor_cny"] = start
    return low


def check_book(book):
    """Check ordered original events and valuation identities; no strategy or price replay."""
    days, curve, events = (book[k] for k in ("dates", "curve", "events"))
    assert len(days) == len(curve) == 1214 and days == sorted(set(days))
    assert days[0] == 20190102 and days[-1] == 20231229
    cash = INITIAL
    held = {}
    offset = 0
    counts = Counter()
    for d, row in enumerate(curve):
        assert row["idx"] == d and row["date"] == days[d] and row["events_begin"] == offset
        assert row["events_end"] >= offset
        phase = -1
        prior_nav = curve[d-1]["NAV"] if d else INITIAL
        for e in events[offset:row["events_end"]]:
            assert e["day"] == d
            op = e["op"]
            counts[op] += 1
            if op in {"BUY", "SELL", "SKIP_BUY", "DEFER_SELL"}:
                order = 2 if e["phase"] == "close" else int(op in {"BUY", "SKIP_BUY"})
                assert phase <= order
                phase = order
            if op == "BUY":
                assert e["signal"] == d-1 and e["code"] not in held
                assert any(x[1] == e["code"] and x[2] == e["mask"] for x in curve[d-1]["orders_for_next_open"])
                held[e["code"]] = (e["qty"], d)
                cash -= e["gross"] + e["fee"]
                assert same(e["target_notional"], row["target_opening_NAV"]/10)
                assert same(e["gross"], min(e["target_notional"], (cash+e["gross"]+e["fee"])/1.0005))
                counts["buys_where_prior_close_NAV_differs"] += not same(e["target_notional"], prior_nav/10)
                counts["buys_where_same_close_NAV_differs"] += not same(e["target_notional"], row["NAV"]/10)
            elif op == "SELL":
                qty, bought = held.pop(e["code"])
                assert same(qty, e["qty"]) and bought < d
                cash += e["gross"] - e["fee"]
                if e["reason"] == "R2_HIGH_FORCE_EXIT":
                    assert e["phase"] == "open" and e["observed"] < d and e["due"] <= d
            if op in {"BUY", "SELL"}:
                assert same(e["cash_after"], cash) and same(e["price"] * e["qty"], e["gross"])
        assert set(held) == set(row["positions"])
        assert all(same(held[c][0], p["qty"]) and held[c][1] == p["bought"] for c, p in row["positions"].items())
        assert same(cash, row["cash"])
        assert same(row["position_value"], fsum(p["qty"] * p["mark"] for p in row["positions"].values()))
        assert same(row["NAV"], row["cash"] + row["position_value"])
        offset = row["events_end"]
    assert offset == len(events)
    assert counts["BUY"] == book["counters"]["buy_executions"]
    assert counts["SELL"] == book["counters"]["sell_executions"] == len(book["closed"])
    return dict(counts)


def evidence(artifacts, output):
    original = artifacts / PINS["ACT084"][0]
    original_qa = upstream(artifacts, "ACT084")
    contract = read(output / "ACT086_FROZEN_MECHANICAL_CONTRACT_V1.json")
    cp = original / "OFFICIAL_BOOKS_CHECKPOINT.json.gz"
    qa_checkpoint = original / "OFFICIAL_ACCOUNT_QA_CHECKPOINT.json"
    method_qa = original_qa["stage_b"]
    expected = contract["ACT084_freeze_files"][cp.name]
    try:
        assert read(qa_checkpoint)["stage_b"] == method_qa
        assert read(original / "OFFICIAL_Y_ONCE.json")["y_runs"] == 1
        assert expected == {
            "expected_SHA256_from_original_published_QA": method_qa["checkpoint_sha256"],
            "expected_bytes_from_original_published_QA": method_qa["checkpoint_bytes"],
        }
        cp_pin = file_pin(cp, method_qa["checkpoint_sha256"], method_qa["checkpoint_bytes"])
    except (OSError, ValueError, KeyError, AssertionError) as problem:
        result = {"status": "HOLD_NEEDS_EVIDENCE", "guards": FLAGS, "error": str(problem),
                  "checkpoint": cp.name, "expected": expected, "history_2024plus_reads": 0,
                  "historical_strategy_runner_runs": 0}
        write(output / "ACT086_EXISTING_ACCOUNT_EVIDENCE.json", result)
        return None
    rows = {}
    with gzip.open(cp, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            key = (row["mode"], row["exit"])
            if key in BOOKS:
                assert key not in rows
                rows[key] = row
    assert set(rows) == set(BOOKS)
    checked = {"/".join(key): check_book(row) for key, row in rows.items()}
    drawdowns = {}
    for key in BOOKS[1:]:
        row = rows[key]
        y2019 = [el for el in row["curve"] if el["date"]//10000 == 2019]
        assert len(y2019) == 244
        drawdowns[key[1]] = {"2019": max_drawdown(y2019), "full": max_drawdown(row["curve"])}
    with ZipFileCompat(artifacts) as published:
        metrics = published["matrix"]
    for key in BOOKS[1:]:
        assert same(drawdowns[key[1]]["2019"]["drawdown"], metrics[key[0]][key[1]]["annual"]["2019"]["max_drawdown"])
        assert same(drawdowns[key[1]]["full"]["drawdown"], metrics[key[0]][key[1]]["max_drawdown"])
    result = {
        "status": "PASS_RECORDING_ONLY", "guards": FLAGS, "checkpoint": {"name": cp.name, **cp_pin},
        "original_QA_checkpoint": file_pin(qa_checkpoint), "original_Y_runs": 1,
        "history_2024plus_reads": 0, "historical_strategy_runner_runs": 0,
        "event_index_decoder": "day/signal/due/observed and curve indices are zero-based into the same scenario dates. Due can point past the last date for residual positions.",
        "full_original_book_core_and_strict": {"/".join(key): rows[key] for key in BOOKS[:2]},
        "existing_strict_curves": {
            key[1]: {"retained_in_original_book_above": True, "daily_rows": len(rows[key]["curve"])}
            if key[1] == EXIT else
            {"retained_in_original_book_above": False, "dates": rows[key]["dates"],
             "daily_close_NAV_cash_and_position_value": [
                 {f: r[f] for f in ("date", "NAV", "cash", "position_value")} for r in rows[key]["curve"]]}
            for key in BOOKS[1:]
        },
        "strict_drawdowns_vs_published": drawdowns,
        "independent_event_cash_NAV_closure": checked,
        "sizing_clock": {
            "known": "After due sells, ACT084 Book.step reads adjusted D open for survivor marks, or prior carrying mark. Common opening NAV is computed once before buys. Same-day close NAV follows all opening and closing events.",
            "close_NAV_used_for_own_day_open": False,
            "same_auction_execution_and_sizing": "CANNOT_CONFIRM",
            "same_auction_reason": "Order quantity requires realized opening quote and may use cash from same-auction sales. Full-day one-price filter is assessed ex post.",
            "raw_quote_limits": "Original closed trades include raw entry and exit quotes. Execution events give adjusted economic units and adjusted prices. Residual open raw-entry prints are not carried in checkpoint."
        },
    }
    write(output / "ACT086_EXISTING_ACCOUNT_EVIDENCE.json", result)
    return rows, checked, metrics


class ZipFileCompat:
    """Read the published metrics from the pinned original ZIP without extraction."""

    def __init__(self, artifacts):
        self.artifacts = artifacts

    def __enter__(self):
        from zipfile import ZipFile
        from prepare_act086 import source_path
        with ZipFile(source_path(self.artifacts, "ACT084")) as archive:
            return json.loads(archive.read("ACT084_ACCOUNT_METRICS_SUMMARY.json"))

    def __exit__(self, *args):
        return False


def stress_book(book, label):
    b_rate, s_rate = map(Decimal, TIERS[label])
    cash = Decimal(INITIAL)
    fees = Decimal(0)
    before_gap = Decimal(0)
    gap = None
    prefix = []
    max_s0 = 0.0
    event_count = 0
    for row in book["curve"]:
        for index in range(row["events_begin"], row["events_end"]):
            event = book["events"][index]
            side = event["op"]
            if side not in {"BUY", "SELL"}:
                continue
            event_count += 1
            gross = Decimal(str(event["gross"]))
            fee = gross * (b_rate if side == "BUY" else s_rate)
            fees += fee
            if gap is not None:
                continue
            if side == "BUY" and gross + fee - cash > Decimal("0.000001"):
                gap = {"date": row["date"], "event_index": index, "code": event["code"], "phase": event["phase"],
                       "cash_before_cny": float(cash), "fixed_gross_cny": float(gross), "fee_cny": float(fee),
                       "shortfall_cny": float(gross + fee - cash), "verified_fills_before": event_count-1}
                continue
            cash += (gross - fee) if side == "SELL" else -(gross + fee)
            before_gap += fee
            if label == "S0":
                max_s0 = max(max_s0, abs(float(cash) - event["cash_after"]))
        if gap is not None:
            continue
        if label == "S0":
            max_s0 = max(max_s0, abs(float(cash) - row["cash"]))
        prefix.append({"date": row["date"], "cash": float(cash), "NAV": float(cash) + row["position_value"]})
    metrics = None
    if gap is None:
        final = prefix[-1]["NAV"]
        metrics = {"terminal_NAV_cny": final, "net_return": final/INITIAL-1, "CAGR": (final/INITIAL)**0.2-1,
                   "max_drawdown": max_drawdown(prefix)["drawdown"]}
    elif label == "S0":
        raise AssertionError("Published S0 fixed sequence hit a cash shortage")
    if label == "S0":
        assert max_s0 < TOL
    return {
        "buy_fee": float(b_rate), "sell_fee": float(s_rate), "round_trip_rate": float(b_rate+s_rate),
        "status": ("FIXED_SEQUENCE_CASH_FEASIBLE_UNDER_LEGACY_FILL_ASSUMPTIONS" if gap is None
                   else "FIRST_CASH_SHORTFALL_NO_EXECUTABLE_FULL_CURVE"),
        "accepted_complete_session_count": len(prefix),
        "last_full_session_before_shortfall": prefix[-1] if gap is not None and prefix else None,
        "first_cash_shortfall": gap, "cash_feasible_full_sequence_metrics": metrics,
        "S0_cash_reconciliation_max_CNY": max_s0 if label == "S0" else None,
        "fees_up_to_excluding_first_shortfall_event_cny": float(before_gap),
        "all_fixed_events_static_fee_total_diagnostic_only_cny": float(fees),
        "fixed_execution_count": event_count,
    }


def mechanics(book):
    buys = [e for e in book["events"] if e["op"] == "BUY"]
    closed = book["closed"]
    # These are raw-price notional equivalents, not historical executable sizes or inferred tickets.
    inferred_raw_equivalent = [t["gross_buy_cost"]/t["entry_raw_price"] for t in closed]
    independently_lot_like = sum(isclose(x/100, round(x/100), abs_tol=1e-9, rel_tol=0)
                                 for x in inferred_raw_equivalent)
    final_nav = book["curve"][-1]["NAV"]
    target = final_nav/10
    return {
        "execution_and_position_units": "Fractional causal adjusted economic units. Historical lot size or actual traded shares cannot be inferred from qty.",
        "raw_price_observations_closed_trades": len(closed),
        "raw_price_observations_residual_buys": 0, "residual_buys_count": len(buys)-len(closed),
        "closed_trades_where_raw_buy_price_differs_from_adjusted": sum(
            not same(t["entry_raw_price"], t["entry_adjusted_price"]) for t in closed),
        "closed_trade_gross_div_raw_price_100_share_lot_count_diagnostic": independently_lot_like,
        "observed_SKIP_BUY_reasons": book["skips"], "observed_DEFER_SELL_counts": book["sell_deferrals"],
        "actual_exchange_orderbook_allocation_evidence": "UNKNOWN",
        "corporate_actions": "Historical engine uses legal effective GBBQ adjustments and blocks unresolved action bases. Raw cash-dividend accrual, share issuance and actual holdings reconciliations unsupported by checkpoint.",
        "nominal_100_share_step_diagnostics": "Use pre-order-known raw limit/reference price and floor notional/price/100*100 in review only. Actual submit time, skip/partial and residual shares require event evidence. No rounded replay.",
        "capacity": {"initial_one_slot_cny": INITIAL/10, "end_NAV_div_10_cny": target,
                     "initial_frac_of_50m": INITIAL/10/50_000_000, "end_frac_of_50m": target/50_000_000,
                     "initial_frac_of_200m": INITIAL/10/200_000_000, "end_frac_of_200m": target/200_000_000,
                     "actual_opening_auction_participation": "UNKNOWN",
                     "qualification_amount_20_context": "20-day averages provide turnover-scale bounds. Same-day auction depth, queue allocation and marginal impact cannot be determined."}
    }


def stress(result, output):
    if result is None:
        write(output / "ACT086_EXECUTION_STRESS_REPORT.json",
              {"status": "HOLD_NEEDS_EVIDENCE", "guards": FLAGS, "reason": "Checkpoint authority unconfirmed"})
        return
    rows, checked, published = result
    report = {
        "status": "PASS_RECORDING_ONLY", "guards": FLAGS,
        "method": "Frozen order and gross per BUY/SELL, fee step only. Exact cash arithmetic uses decimal rendering of original float notionals; shortage floor 0.000001 CNY reflects original QA rounding tolerance. Stop simulated balance at first infeasible opening event. Remaining fee totals are static only.",
        "timing": {"same_day_close_NAV_decided_own_day_open": False, "source": "ACT084 account.py Book.step, opening_mark_nav, buy and original event/cash/close valuation observations",
                   "microstructure": "Opening position value and target use realized open and same-auction sell cash. Full-day one-price status uses future intraday H/L. Opening participation cannot be attributed to a same-auction executable real ticket."},
        "institutional_checks": {
            "opening": {"source": SSE_AUCTION, "window_local": "09:15–09:25", "close_auction": "14:57–15:00"},
            "2026_rules": {"effective": "2026-07-06", "SSE": SSE_2026, "SZSE": SZSE_2026},
            "2023_SZSE_share_lots": SZSE_2023_LOT,
            "raw_limit_price": {"2020_ChiNext_change": "2020-08-24", "official": SZSE_2020_LIMIT,
                                "history_observed_by_symbol": "UNKNOWN",
                                "rule": "Effective instrument/session rule, status, reference base, tick rounding, IPO and relisting exceptions required. One-price directional proxy alone does not prove exchange limit or queue."},
            "settlement": "Historical assumed T+1 and sold due open before buys in paper order. Suspensions/no valid quotes and directional limit proxy defer sells. No same-day round trip and no unsupported volume/partial fills promoted to established execution.",
            "synthetic_mechanics": {
                "source": "Original ACT084 mechanical checks and an independently labeled example",
                "before_submit_price_cny": 13.21, "intended_gross_cny": 100000,
                "intended_max_100_share_lots": int(100000/13.21/100),
                "models_partial": False, "observed_capacity": "UNKNOWN",
                "status": "Illustrative order-sizing check only, no historical account run."
            }
        },
        "fixed_sequence_arms": {}
    }
    for key in BOOKS[:2]:
        book = rows[key]
        tiers = {label: stress_book(book, label) for label in TIERS}
        s0 = tiers["S0"]["cash_feasible_full_sequence_metrics"]
        for a, b in (("terminal_NAV_cny", "ending_nav_cny"), ("CAGR", "CAGR"), ("max_drawdown", "max_drawdown")):
            assert same(s0[a], published[key[0]][key[1]][b])
        report["fixed_sequence_arms"][key[0]] = {"tiers": tiers, "mechanics": mechanics(book),
                                                  "event_check_counts": checked["/".join(key)]}
    write(output / "ACT086_EXECUTION_STRESS_REPORT.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    stress(evidence(args.artifacts, args.output), args.output)
