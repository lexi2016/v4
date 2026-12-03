"""ACT-115 read-only execution witness and audit-only matched comparators."""
from collections import Counter
from inspect import getsourcelines
from math import fsum
import sys

import numpy as np

from research.qgqm_act115 import engine as old


TRACE_STATEMENTS = {
    "buy": "held[i] = Lot(d, units, price, debit, price, None)",
    "sell": "trades.append(trade)",
    "defer": 'audit[f"exit_defer_position_days_{DEFERRED[state]}"] += 1',
    "stale": 'audit["stale_mark_position_days"] += 1',
}


def trace_lines():
    source, first_line = getsourcelines(old.run_account)
    found = {first_line + offset: event for offset, line in enumerate(source)
             for event, match in TRACE_STATEMENTS.items() if line.strip() == match}
    if set(found.values()) != set(TRACE_STATEMENTS) or len(found) != len(TRACE_STATEMENTS):
        raise ValueError("ACT115_TRACE_ORACLE_CHANGED")
    return found


def traced_account(choices, quotes, ids, dates, line_map):
    if sys.gettrace() is not None:
        raise RuntimeError("ACT115_TRACE_REQUIRES_UNATTACHED_THREAD")
    ledger, sells, held = {}, [], {}
    buy_fee, sell_fee = old.FEES["40"]

    def trace(frame, event, arg):
        if frame.f_code is not old.run_account.__code__:
            return None
        if event == "line" and frame.f_lineno in line_map:
            signal, local = line_map[frame.f_lineno], frame.f_locals
            d, i = local["d"], local["i"]
            if signal == "buy":
                lot_id = (d, i)
                if i in held or lot_id in ledger:
                    raise ValueError("ACT115_TRACE_DUPLICATE_ENTRY")
                held[i] = lot_id
                ledger[lot_id] = {"security_id": ids[i], "buy_session": dates[d], "buy_session_index": d,
                                  "open_hfq": local["price"], "units": local["units"],
                                  "buy_debit_CNY": local["debit"], "buy_fee_rate": buy_fee,
                                  "scheduled_exit_session": dates[d + old.HOLD] if d + old.HOLD < len(dates) else None,
                                  "stale_mark_sessions": [], "deferrals": []}
            elif signal == "sell":
                lot_id = held.pop(i)
                lot = ledger[lot_id]
                if lot_id[0] != local["lot"].entered:
                    raise ValueError("ACT115_TRACE_LOT_ID_MISMATCH")
                sale = {"security_id": ids[i], "buy_session": lot["buy_session"],
                        "sell_session": dates[d], "close_hfq": local["price"], "units": local["lot"].units,
                        "sell_credit_CNY": local["credit"], "sell_fee_rate": sell_fee,
                        "net_trade_return": local["trade"], "lot_id": list(lot_id)}
                lot.update(sell_session=dates[d], realized_net_return=local["trade"])
                sells.append(sale)
            elif signal == "defer":
                ledger[held[i]]["deferrals"].append({"session": dates[d], "reason": old.DEFERRED[local["state"]]})
            else:
                ledger[held[i]]["stale_mark_sessions"].append(dates[d])
        elif event == "return":
            for i, lot in frame.f_locals.get("held", {}).items():
                mark_session = dates[lot.mark_day] if lot.mark_day is not None else None
                ledger[held[i]].update(sell_session=None, realized_net_return=None, terminal_mark_session=mark_session,
                                        terminal_gross_mark_CNY=lot.units * lot.mark)
        return trace

    sys.settrace(trace)
    try:
        account = old.run_account(choices, quotes, buy_fee, sell_fee)
    finally:
        sys.settrace(None)

    buys = [{"lot_id": list(key), **{k: v for k, v in lot.items() if k not in ("stale_mark_sessions", "deferrals")}}
            for key, lot in ledger.items()]
    deferral_counts = Counter(case["reason"] for lot in ledger.values() for case in lot["deferrals"])
    if (len(buys), len(sells)) != (account.audit["buy_fills"], account.audit["sell_fills"]):
        raise ValueError("ACT115_TRACE_FILL_COUNT_MISMATCH")
    if list(account.trades) != [row["net_trade_return"] for row in sells]:
        raise ValueError("ACT115_TRACE_TRADE_RETURN_MISMATCH")
    if len(held) != account.audit["terminal_positions"]:
        raise ValueError("ACT115_TRACE_TERMINAL_COUNT_MISMATCH")
    if abs(fsum(ledger[key]["terminal_gross_mark_CNY"] for key in held.values())
           - account.audit["terminal_marked_holdings"]) > 1e-8:
        raise ValueError("ACT115_TRACE_TERMINAL_MARK_MISMATCH")
    if dict(deferral_counts) != {key: account.audit[f"exit_defer_position_days_{key}"] for key in deferral_counts}:
        raise ValueError("ACT115_TRACE_DEFERRAL_MISMATCH")
    if sum(len(lot["stale_mark_sessions"]) for lot in ledger.values()) != account.audit["stale_mark_position_days"]:
        raise ValueError("ACT115_TRACE_STALE_MARK_MISMATCH")
    return account, buys, sells, ledger, deferral_counts


def match_trial(account, signed_trial, dates):
    candidate = old.serialize_path(account, dates)
    if candidate != signed_trial:
        mismatch = [key for key in candidate if candidate[key] != signed_trial[key]]
        raise ValueError(f"ACT115_SIGNED_TRIAL_MISMATCH:{mismatch!r}")
    return candidate


def p1_03(choices, quotes, ids, dates, line_map, signed_trial):
    account, buys, sells, ledger, deferrals = traced_account(choices, quotes, ids, dates, line_map)
    signed = match_trial(account, signed_trial, dates)
    deferred = {key: lot for key, lot in ledger.items() if lot["deferrals"]}
    deferred_rows = [{"lot_id": list(key), **lot, "first_defer_session": lot["deferrals"][0]["session"],
                      "last_defer_session": lot["deferrals"][-1]["session"],
                      "deferral_reason_days": dict(Counter(row["reason"] for row in lot["deferrals"])),
                      "total_deferral_days": len(lot["deferrals"]),
                      "stale_mark_days_in_lot": len(lot["stale_mark_sessions"])}
                     for key, lot in deferred.items()]
    stale_total = sum(len(lot["stale_mark_sessions"]) for lot in ledger.values())
    expected = (1454, 1445, 6, 589, 6, 600)
    observed = (len(buys), len(sells), len(deferred), deferrals["missing_trusted_close"],
                deferrals["directional_one_price_down_proxy"], stale_total)
    if observed != expected:
        raise ValueError(f"ACT115_PRIMARY_BOOK_FIXED_TOTALS_MISMATCH:{observed!r}")

    # Hold the frozen simulation, dates and policies fixed. Remove only the six exact
    # observed (entry session, security) attempts; freed capital/slots may change later buys.
    omitted_choices = tuple(np.asarray([i for i in day if (d, int(i)) not in deferred], dtype=day.dtype)
                            for d, day in enumerate(choices))
    sensitivity = old.serialize_path(old.run_account(omitted_choices, quotes, *old.FEES["40"]), dates)
    kept_trade_returns = np.asarray([row["net_trade_return"] for row in sells if tuple(row["lot_id"]) not in deferred])
    if len(kept_trade_returns) != len(sells) - sum(lot["sell_session"] is not None for lot in deferred.values()):
        raise ValueError("ACT115_TRADE_OMISSIONS_NOT_RECONCILED")
    key_metrics = ("CAGR", "MaxDD", "final_NAV", "win_rate", "ES05_trade")
    return {
        "status": "PASS", "event": "E_SURGE", "domain": "LOW_AMOUNT", "fee_bp_round_trip": 40,
        "arm": old.TOP, "primary_signed_path_matched": True, "primary": signed,
        "buy_count": len(buys), "sell_count": len(sells), "buys": buys, "sells": sells,
        "ever_deferred_lots": len(deferred_rows), "deferred_lots": deferred_rows,
        "missing_trusted_close_deferred_position_days": deferrals["missing_trusted_close"],
        "directional_one_price_down_proxy_deferred_position_days": deferrals["directional_one_price_down_proxy"],
        "total_reason_coded_deferred_position_days": sum(deferrals.values()),
        "stale_mark_position_days": stale_total,
        "sensitivity": {
            "interpretation": ("Post-hoc frozen-parameter audit. Remove six exact eventual deferral lot attempts in "
                               "a separate account, allowing position/cash path to evolve; this is not an entry rule."),
            "separate_account": sensitivity,
            "sensitivity_minus_primary": {key: sensitivity["metrics"][key] - signed["metrics"][key]
                                          for key in key_metrics},
            "closed_trade_only_without_six": {"count": len(kept_trade_returns),
                                               "win_rate": float(np.mean(kept_trade_returns > 0)),
                                               "ES05_trade": old.expected_shortfall(kept_trade_returns)},
        },
    }


def candidate_day(cohort, scores):
    bottom = set(cohort.bottom)
    members = np.asarray(cohort.members, dtype=np.int32)
    return old.Day(members, np.asarray(cohort.top, dtype=np.int32), np.asarray(cohort.bottom, dtype=np.int32),
                   np.asarray([i for i in cohort.members if i in scores and i not in bottom], dtype=np.int32))


def p1_05(event, days, quotes, dates, signed_book):
    arms = signed_book["arms"]
    top_choices, _ = old.orders(days)
    top = match_trial(old.run_account(top_choices, quotes, *old.FEES["40"]), arms[old.TOP]["trial"], dates)
    seed_trials = {}
    paired = {}
    for seed in old.SEEDS:
        key = str(seed)
        veto, all_candidates = old.orders(days, seed)
        known = tuple(day_order[np.isin(day_order, np.r_[day.veto, day.bottom])]
                      for day_order, day in zip(all_candidates, days, strict=True))
        for raw, keep, selected in zip(all_candidates, known, veto, strict=True):
            if not np.array_equal(keep[np.isin(keep, selected)], selected):
                raise AssertionError("VETO_ORDER_NOT_SUBSEQUENCE_OF_DNA_KNOWN")
        full = match_trial(old.run_account(all_candidates, quotes, *old.FEES["40"]),
                           arms[old.RAND]["trials"][key], dates)
        filtered = match_trial(old.run_account(veto, quotes, *old.FEES["40"]), arms[old.VETO]["trials"][key], dates)
        known_trial = old.serialize_path(old.run_account(known, quotes, *old.FEES["40"]), dates)
        seed_trials[key] = known_trial
        compare = ("CAGR", "MaxDD", "final_NAV", "ES05_daily", "ES05_trade", "trade_count")
        paired[key] = {metric: {
            "DNA_KNOWN_minus_ALL": known_trial["metrics"][metric] - full["metrics"][metric],
            "VETO_Q1_minus_DNA_KNOWN": filtered["metrics"][metric] - known_trial["metrics"][metric],
            } for metric in compare}
    paired_summary = old.summarize_paths(list(paired.values()))
    return {"event": event, "domain": "LOW_AMOUNT", "fees_buy_sell": old.FEES["40"],
            "seeds": old.SEEDS, "source_daily_order": "same ACT115 PCG64 full permutation, filtered in place",
            "signed_existing_paths_matched": 1 + 2 * len(old.SEEDS),
            "arms": {
                old.TOP: {"metrics": top["metrics"], "path_sha256": top["audit"]["path_sha256"]},
                old.RAND: arms[old.RAND]["trial_first_distribution"],
                old.VETO: arms[old.VETO]["trial_first_distribution"],
                "DNA_KNOWN_RAND25": {"trials": seed_trials, "trial_first_distribution":
                                     old.summarize_paths([v["metrics"] for v in seed_trials.values()])},
            },
            "paired_seed_metrics": paired, "paired_first_summary": paired_summary,
            "interpretation": "VETO versus DNA_KNOWN conditions both arms on known score; path constraints remain intact."}
