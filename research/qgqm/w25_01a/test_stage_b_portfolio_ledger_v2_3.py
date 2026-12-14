#!/usr/bin/env python3
"""Pure synthetic unit test suite (V2.2) for qgqm_stage_b_portfolio_ledger_v2_3.py.

Zero real market data, zero KB40 contact, zero hardcoded personal paths.
Covers all 10 required microstructure, accounting, V2.2 native exit/bootstrap, and statistical tests.

Usage:
  PYTHONDONTWRITEBYTECODE=1 python3 -B test_stage_b_portfolio_ledger_v2_3.py --out-json B_ledger_test_receipt.json
"""
import sys
sys.dont_write_bytecode = True

import argparse
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import numpy as np

from qgqm_stage_b_portfolio_ledger_v2_3 import (
    PortfolioConfig,
    SleeveInput,
    SleeveState,
    _block_means_truncated,
    evaluate_participation_and_power_gate,
    execute_buy_order,
    execute_sell_order,
    generate_bistratified_symmetric_permutations,
    generate_stratified_symmetric_permutations,
    holm_stepdown,
    is_limit_down_sell_blocked,
    is_limit_up_open_pure_causal,
    paired_circular_block_bootstrap,
    run_closed_swing_ledger,
    run_fixed_horizon_ledger,
    run_four_shadow_ledgers,
)


def _make_calendar(dates_list: list[str]) -> list[str]:
    return dates_list


def test_1_cross_month_suspension_master_clock() -> dict:
    """25-session halt crossing month boundary (2025-01-20 -> 2025-02-26).

    Verifies T+2 and T+5 never compress master calendar sessions across suspension,
    halt sell defers cleanly to resumed session open, and MTM NAV remains flat/finite.
    """
    # 30 master sessions: 0..4 Jan, 5..29 spanning Jan 20 -> Feb 28 (halt on 5..27 -> resume at bar 28)
    cal = (
        [f"2025-01-{d:02d}" for d in (14, 15, 16, 17, 20)]
        + [f"2025-01-{d:02d}" for d in range(21, 32)]
        + [f"2025-02-{d:02d}" for d in range(1, 15)]
    )
    assert len(cal) == 30
    cal[28] = "2025-02-26"
    cal[29] = "2025-02-27"

    slv = SleeveInput.create_default("000001.SYN", len(cal), base_px=10.0)
    # Signal at D=2 (2025-01-16), enter at D+1=3 (2025-01-17) at 10.0, halt 5..27, resume 28 at 12.0
    slv.entry_signal[2] = True
    slv.open_adj[3] = 10.0
    slv.close_adj[3] = 10.2
    slv.mtm_close_adj[3] = 10.2
    slv.open_adj[4] = 10.2
    slv.close_adj[4] = 10.5
    slv.mtm_close_adj[4] = 10.5
    for b in range(5, 28):
        slv.is_halt[b] = True
        slv.open_adj[b] = np.nan
        slv.close_adj[b] = np.nan
        slv.mtm_close_adj[b] = 10.5
        slv.raw_open[b] = np.nan
    slv.open_adj[28] = 12.0
    slv.close_adj[28] = 12.2
    slv.mtm_close_adj[28] = 12.2
    slv.raw_open[28] = 12.0
    slv.raw_high[28] = 12.5
    slv.raw_low[28] = 11.8
    slv.raw_close[28] = 12.2
    slv.ref_prev_close[28] = 10.5

    cfg = PortfolioConfig(initial_capital_per_sleeve=100_000.0, one_way_fee_bps=30.0)
    # 1a. Signal-bar anchor mode: T+2 exits at D+2=bar 4 (before halt), T+5 plans D+5=bar 7 -> deferred to bar 28
    res_t2_sig = run_fixed_horizon_ledger([slv], cal, 2, cfg, horizon_anchor="signal_bar")
    res_t5_sig = run_fixed_horizon_ledger([slv], cal, 5, cfg, horizon_anchor="signal_bar")

    assert res_t2_sig["completed_trade_count"] == 1
    tr2_sig = res_t2_sig["completed_trades"][0]
    assert tr2_sig["entry_bar"] == 3 and tr2_sig["exit_bar"] == 4
    assert tr2_sig["deferred_exit"] is False
    assert res_t2_sig["deferred_exit_trade_count"] == 0

    assert res_t5_sig["completed_trade_count"] == 1
    tr5_sig = res_t5_sig["completed_trades"][0]
    assert tr5_sig["entry_bar"] == 3 and tr5_sig["exit_bar"] == 28
    assert tr5_sig["exit_date"] == "2025-02-26"
    assert tr5_sig["deferred_exit"] is True
    assert res_t5_sig["deferred_exit_trade_count"] == 1
    assert res_t5_sig["deferred_sell_bars_total"] == 21
    assert np.all(np.isfinite(res_t5_sig["daily_nav"]))
    assert np.max(np.abs(res_t5_sig["daily_nav"][5:28] - res_t5_sig["daily_nav"][5])) < 1e-9

    # 1b. Entry-bar anchor mode (default): T+2 holds full 2 sessions (entry_bar+2=5) -> deferred by halt to bar 28;
    # and on a non-halted control sleeve, T+2 exits cleanly at entry_bar+2 (hold_sessions=2, deferred_exit=False)
    res_t2_ent = run_fixed_horizon_ledger([slv], cal, 2, cfg, horizon_anchor="entry_bar")
    tr2_ent = res_t2_ent["completed_trades"][0]
    assert tr2_ent["planned_exit_bar"] == 5 and tr2_ent["exit_bar"] == 28 and tr2_ent["deferred_exit"] is True

    slv_clean = SleeveInput.create_default("000099.SYN", len(cal), base_px=10.0)
    slv_clean.entry_signal[2] = True
    res_clean = run_fixed_horizon_ledger([slv_clean], cal, 2, cfg, horizon_anchor="entry_bar")
    tr_clean = res_clean["completed_trades"][0]
    assert tr_clean["entry_bar"] == 3 and tr_clean["planned_exit_bar"] == 5 and tr_clean["exit_bar"] == 5
    assert tr_clean["hold_sessions"] == 2 and tr_clean["deferred_exit"] is False

    return {
        "passed": True,
        "t2_sig_exit_bar": int(tr2_sig["exit_bar"]),
        "t5_sig_exit_bar": int(tr5_sig["exit_bar"]),
        "t2_entry_anchor_clean_hold_sessions": int(tr_clean["hold_sessions"]),
        "t5_deferred_halt_bars": int(res_t5_sig["deferred_sell_bars_total"]),
    }


def test_2_limit_up_open_rejection_and_restore_no_chase() -> dict:
    """10%/20% limit-up open gate uses ONLY (raw_open, ref_prev_close, lim), no chasing."""
    # Direct gate unit assertions (even when intraday H/L/C drops below limit-up)
    assert is_limit_up_open_pure_causal(11.00, 10.00, 0.10) is True
    assert is_limit_up_open_pure_causal(10.99, 10.00, 0.10) is False
    assert is_limit_up_open_pure_causal(12.00, 10.00, 0.20) is True
    assert is_limit_up_open_pure_causal(11.99, 10.00, 0.20) is False
    assert is_limit_up_open_pure_causal(10.50, 10.00, np.nan) is True  # unknown band blocks buy

    cal = [f"2025-03-{d:02d}" for d in range(1, 13)]
    # Sleeve A: 10% limit-up open at D+1=2 (even though intraday drops!), check NOT chased at D+2=3
    slv_a = SleeveInput.create_default("000002.SYN", len(cal), base_px=10.0)
    slv_a.entry_signal[1] = True
    slv_a.ref_prev_close[2] = 10.0
    slv_a.raw_open[2] = 11.00
    slv_a.raw_low[2] = 10.20
    slv_a.raw_close[2] = 10.30  # opened limit-up then fell intraday -> must STILL block!
    slv_a.open_adj[2] = 11.00

    # Sleeve B: 20% board limit-up open at D+1=2 -> rejected, no chase
    slv_b = SleeveInput.create_default("300001.SYN", len(cal), base_px=10.0)
    slv_b.lim[:] = 0.20
    slv_b.entry_signal[1] = True
    slv_b.ref_prev_close[2] = 10.0
    slv_b.raw_open[2] = 12.00
    slv_b.open_adj[2] = 12.00

    # Sleeve C: enters bar 2 at 10.0 -> hits profit pad at bar 3 (+15%) -> S1 HALF_TRIM at bar 4 open
    # -> 2-day reclaim restore queued at bar 6 close -> bar 7 opens 10% limit-up -> RESTORE expires!
    slv_c = SleeveInput.create_default("000003.SYN", len(cal), base_px=10.0)
    slv_c.entry_signal[1] = True
    slv_c.close_adj[3] = 11.50
    slv_c.mtm_close_adj[3] = 11.50
    slv_c.s1_any[3] = True
    slv_c.fangmaifei_score[3] = 5  # triggers trim despite score=5 because S1 bypasses Fangmaifei
    slv_c.open_adj[4] = 11.40
    slv_c.close_adj[4] = 11.60
    slv_c.mtm_close_adj[4] = 11.60
    slv_c.above_both[4] = False  # reclaim has not yet persisted 2 days on bar 4
    slv_c.close_adj[5] = 11.70
    slv_c.mtm_close_adj[5] = 11.70
    slv_c.above_both[5] = True
    slv_c.close_adj[6] = 11.80
    slv_c.mtm_close_adj[6] = 11.80
    slv_c.above_both[6] = True  # 2nd day above both -> RESTORE queued for bar 7 open
    slv_c.ref_prev_close[7] = 11.80
    slv_c.raw_open[7] = float(np.floor(11.80 * 1.10 * 100.0 + 0.5) / 100.0)  # 12.98 limit up!
    slv_c.open_adj[7] = slv_c.raw_open[7]
    slv_c.close_adj[7:] = 11.90
    slv_c.mtm_close_adj[7:] = 11.90
    slv_c.above_both[7:] = False  # no subsequent signal after bar 7 limit-up expiration

    cfg = PortfolioConfig(initial_capital_per_sleeve=100_000.0, one_way_fee_bps=30.0)
    res = run_closed_swing_ledger([slv_a, slv_b, slv_c], cal, cfg)

    assert res["rejected_entry_count"] == 2
    assert res["expired_restore_count"] == 1
    assert res["filled_initial_entries"] == 1
    # Ensure sleeve C remained HALF (no chase on bar 8)
    assert len(res["open_positions"]) == 1
    assert res["open_positions"][0]["ts_code"] == "000003.SYN"
    assert res["open_positions"][0]["pos_state"] == "HALF"

    return {
        "passed": True,
        "rejected_entry_count": res["rejected_entry_count"],
        "expired_restore_count": res["expired_restore_count"],
        "filled_initial_entries": res["filled_initial_entries"],
    }


def test_3_three_day_limit_down_deferral_and_priority() -> dict:
    """3-day limit-down deferral (strict 09:30 causal signature), priority upgrade, and non-downgrade."""
    sig_params = set(inspect.signature(is_limit_down_sell_blocked).parameters.keys())
    assert sig_params == {"is_halt", "raw_open", "ref_prev_close", "lim", "open_liquidity_proven"}
    assert is_limit_down_sell_blocked(False, 9.0, 10.0, 0.10, False) is True
    assert is_limit_down_sell_blocked(False, 9.0, 10.0, 0.10, True) is False
    assert is_limit_down_sell_blocked(True, 9.5, 10.0, 0.10, True) is True

    cal = [f"2025-04-{d:02d}" for d in range(1, 13)]
    # Sleeve 1: enters bar 2 at 10.0 -> bar 3 hits profit pad (+15%) + S1 HALF_TRIM queued
    # -> bars 4,5,6 limit-down (bar 4 & 5 full-day locked; bar 6 open-at-limit-down unproven)
    # -> on bar 4 close, WL exit (FULL_EXIT) triggers and upgrades deferred HALF_TRIM -> FULL_EXIT
    # -> executes FULL_EXIT on bar 7 unlocked open at 7.0!
    slv1 = SleeveInput.create_default("000004.SYN", len(cal), base_px=10.0)
    slv1.entry_signal[1] = True
    slv1.close_adj[3] = 11.50
    slv1.mtm_close_adj[3] = 11.50
    slv1.s1_any[3] = True

    # Bar 4: full-day locked limit down at 10.35 (prev=11.50 -> dn=10.35) + close triggers WL exit
    for b, prev_c, px, unlocked_later in [
        (4, 11.50, 10.35, False),
        (5, 10.35, 9.31, False),
        (6, 9.31, 8.38, True),
    ]:
        slv1.ref_prev_close[b] = prev_c
        slv1.raw_open[b] = px
        slv1.raw_low[b] = px
        slv1.raw_high[b] = px + (0.20 if unlocked_later else 0.0)
        slv1.raw_close[b] = px + (0.10 if unlocked_later else 0.0)
        slv1.open_adj[b] = px
        slv1.close_adj[b] = slv1.raw_close[b]
        slv1.mtm_close_adj[b] = slv1.raw_close[b]
    slv1.v3_zg_wl[4] = 2  # triggers FULL_EXIT upgrade over deferred HALF_TRIM

    slv1.ref_prev_close[7] = slv1.raw_close[6]
    slv1.open_adj[7] = 8.00
    slv1.raw_open[7] = 8.00
    slv1.raw_high[7] = 8.20
    slv1.raw_low[7] = 7.95
    slv1.raw_close[7] = 8.10
    slv1.close_adj[7] = 8.10
    slv1.mtm_close_adj[7] = 8.10

    # Sleeve 2: reverse check — deferred FULL_EXIT on bar 4 CANNOT be downgraded by HALF_TRIM or RESTORE
    slv2 = SleeveInput.create_default("000005.SYN", len(cal), base_px=10.0)
    slv2.entry_signal[1] = True
    slv2.close_adj[3] = 11.50
    slv2.mtm_close_adj[3] = 11.50
    slv2.v3_zg_wl[3] = 2  # queues FULL_EXIT for bar 4 open
    for b, prev_c, px in [(4, 11.50, 10.35), (5, 10.35, 9.31), (6, 9.31, 8.38)]:
        slv2.ref_prev_close[b] = prev_c
        slv2.raw_open[b] = px
        slv2.raw_high[b] = px
        slv2.raw_low[b] = px
        slv2.raw_close[b] = px
        slv2.open_adj[b] = px
        slv2.close_adj[b] = px
        slv2.mtm_close_adj[b] = px
    slv2.s1_any[4] = True  # lower-priority HALF_TRIM must not overwrite FULL_EXIT
    slv2.v3_zg_wl[5] = 1
    slv2.ref_prev_close[7] = 8.38
    slv2.open_adj[7] = 8.50
    slv2.raw_open[7] = 8.50
    slv2.raw_high[7] = 8.60
    slv2.raw_low[7] = 8.40
    slv2.raw_close[7] = 8.50
    slv2.close_adj[7] = 8.50
    slv2.mtm_close_adj[7] = 8.50

    cfg = PortfolioConfig(initial_capital_per_sleeve=100_000.0, one_way_fee_bps=30.0)
    res = run_closed_swing_ledger([slv1, slv2], cal, cfg)

    assert res["completed_trade_count"] == 2
    assert res["deferred_sell_bars_total"] == 6  # 3 days each
    tr1 = next(t for t in res["completed_trades"] if t["ts_code"] == "000004.SYN")
    tr2 = next(t for t in res["completed_trades"] if t["ts_code"] == "000005.SYN")

    assert tr1["exit_bar"] == 7
    assert tr1["exit_reason"] == "LARGE_WL_OR_DIDI_FULL"
    assert tr1["trims_in_position"] == 0
    expected_ret1 = (8.0 / 10.0) * (1.0 - 0.003) / (1.0 + 0.003) - 1.0
    assert abs(tr1["net_ret"] - expected_ret1) < 1e-7

    assert tr2["exit_bar"] == 7
    assert tr2["exit_reason"] == "LARGE_WL_OR_DIDI_FULL"
    expected_ret2 = (8.5 / 10.0) * (1.0 - 0.003) / (1.0 + 0.003) - 1.0
    assert abs(tr2["net_ret"] - expected_ret2) < 1e-7

    return {
        "passed": True,
        "deferred_sell_bars_total": res["deferred_sell_bars_total"],
        "tr1_net_ret": tr1["net_ret"],
        "tr2_net_ret": tr2["net_ret"],
    }


def test_4_profit_pad_first_hit_latch_and_zge_s1_rules() -> dict:
    """Profit-Pad First-Hit Latch, S1 bypassing Fangmaifei=4, <100e S1 full exit, and Op6 checks."""
    cal = [f"2025-05-{d:02d}" for d in range(1, 16)]

    # Sleeve 1 (large_trend): entry bar 2 @ 10.0; bar 3 closes +16% (>= 12% pad -> LATCHED);
    # bar 4 drops to +8% (< 12% pad!) on fake-yin-true-yang S1 with fangmaifei_score=4
    # -> latch stays True, S1 bypasses Fangmaifei -> HALF_TRIM fills at bar 5 open;
    # -> bar 5 triggers a second S1 in the SAME green run -> blocked by max_half_trims_per_green=1!
    slv1 = SleeveInput.create_default("600001.SYN", len(cal), base_px=10.0)
    slv1.entry_signal[1] = True
    slv1.close_adj[3] = 11.60
    slv1.mtm_close_adj[3] = 11.60
    slv1.close_adj[4] = 10.80  # fell back below 12% pad (11.20)
    slv1.mtm_close_adj[4] = 10.80
    slv1.s1_any[4] = True
    slv1.fangmaifei_score[4] = 4  # would block in A-2, must NOT block here
    slv1.open_adj[5:] = 10.85
    slv1.close_adj[5:] = 10.85
    slv1.mtm_close_adj[5:] = 10.85
    slv1.above_both[5:] = False  # keep HALF without reclaim restore
    slv1.s1_any[5] = True  # second S1 in same green run -> blocked from second trim

    # Sleeve 2 (<100亿 small cap hard floor even if exit_route == 'large_trend'): S1 after pad -> FULL_EXIT!
    slv2 = SleeveInput.create_default("002001.SYN", len(cal), base_px=10.0)
    slv2.entry_signal[1] = True
    slv2.is_small_cap_s1_hard[:] = True
    slv2.close_adj[3] = 11.50
    slv2.mtm_close_adj[3] = 11.50
    slv2.close_adj[4] = 10.80
    slv2.mtm_close_adj[4] = 10.80
    slv2.s1_any[4] = True

    # Sleeve 3 (Op6 intraday low vs close-only non-trigger, then STOP_3Q_YIN_FALSE_BO)
    slv3 = SleeveInput.create_default("002002.SYN", len(cal), base_px=10.0)
    slv3.entry_signal[1] = True
    slv3.entry_type[1] = "b2_ignite"
    slv3.stop_anchor_px[1] = 9.20
    slv3.volume[1] = 1000.0
    # Bar 2 = entry_bar: intraday low dips below anchor (8.90), closes at 10.05 (must NOT stop!),
    # wait: test 3Q yin on bar 2 in Sleeve 4, and test intraday-low non-trigger + close anchor break in Sleeve 3
    slv3.low_adj[2] = 8.80
    slv3.close_adj[2] = 10.05
    slv3.mtm_close_adj[2] = 10.05
    slv3.close_adj[3] = 9.00  # below 9.20 * (1 - 0.005) = 9.154 -> STOP_ANCHOR_BREAK
    slv3.mtm_close_adj[3] = 9.00

    # Sleeve 4: STOP_3Q_YIN_FALSE_BO at entry_bar=2
    slv4 = SleeveInput.create_default("002003.SYN", len(cal), base_px=10.0)
    slv4.entry_signal[1] = True
    slv4.entry_type[1] = "b2_ignite"
    slv4.volume[1] = 1000.0
    slv4.open_adj[2] = 10.20
    slv4.close_adj[2] = 9.80
    slv4.mtm_close_adj[2] = 9.80
    slv4.oc[2] = 9.80 / 10.20 - 1.0  # -0.0392 <= -0.025
    slv4.volume[2] = 750.0  # exactly 0.75 * sig_vol

    # Sleeve 5: STOP_BREAKEVEN after arming +5% >= +4% then dropping to 0%
    slv5 = SleeveInput.create_default("002004.SYN", len(cal), base_px=10.0)
    slv5.entry_signal[1] = True
    slv5.close_adj[3] = 10.50
    slv5.mtm_close_adj[3] = 10.50
    slv5.close_adj[4] = 9.99  # <= 10.0 -> STOP_BREAKEVEN
    slv5.mtm_close_adj[4] = 9.99

    cfg = PortfolioConfig(initial_capital_per_sleeve=100_000.0, one_way_fee_bps=30.0)
    res = run_closed_swing_ledger([slv1, slv2, slv3, slv4, slv5], cal, cfg)

    op1 = next(p for p in res["open_positions"] if p["ts_code"] == "600001.SYN")
    assert op1["pos_state"] == "HALF"  # exactly 1 trim, second S1 blocked

    tr2 = next(t for t in res["completed_trades"] if t["ts_code"] == "002001.SYN")
    assert tr2["exit_reason"] == "SMALL_CAP_S1_FULL_EXIT"
    assert tr2["profit_pad_latched"] is True

    tr3 = next(t for t in res["completed_trades"] if t["ts_code"] == "002002.SYN")
    assert tr3["exit_bar"] == 4
    assert tr3["exit_reason"] == "STOP_ANCHOR_BREAK"

    tr4 = next(t for t in res["completed_trades"] if t["ts_code"] == "002003.SYN")
    assert tr4["exit_bar"] == 3
    assert tr4["exit_reason"] == "STOP_3Q_YIN_FALSE_BO"

    tr5 = next(t for t in res["completed_trades"] if t["ts_code"] == "002004.SYN")
    assert tr5["exit_bar"] == 5
    assert tr5["exit_reason"] == "STOP_BREAKEVEN"

    return {
        "passed": True,
        "latch_s1_bypass_pos": op1["pos_state"],
        "small_cap_s1_reason": tr2["exit_reason"],
        "op6_reasons": [tr3["exit_reason"], tr4["exit_reason"], tr5["exit_reason"]],
    }


def test_5_half_trim_restore_t1_lock_and_40sleeve_accounting() -> dict:
    """40-sleeve accounting, zero cross-financing, T+1 lock verification, reclaim restore, NAV exactness."""
    # Direct unit proof of T+1 lock on execute_sell_order when newly restored shares are locked
    st = SleeveState(ts_code="T1.SYN", cash=50_000.0, shares_sellable=4_000.0, shares_locked_t1=0.0)
    buy_res = execute_buy_order(st, exec_px=10.0, fee_rate=0.003)
    assert buy_res["filled"] is True
    assert st.shares_locked_t1 > 4_900.0
    # Same-day sell attempt of ALL (sellable + locked) shares: only 4,000 sellable can execute!
    sell_res = execute_sell_order(st, desired_shares=st.shares_sellable + st.shares_locked_t1, exec_px=10.0, fee_rate=0.003)
    assert abs(sell_res["filled_shares"] - 4_000.0) < 1e-9
    assert abs(sell_res["blocked_locked_shares"] - st.shares_locked_t1) < 1e-9
    assert st.shares_sellable == 0.0

    # 40-sleeve portfolio simulation
    cal = [f"2025-06-{d:02d}" for d in range(1, 21)]
    sleeves = [SleeveInput.create_default(f"SYN{idx:03d}.SZ", len(cal), base_px=10.0) for idx in range(40)]

    # Sleeve 0: entry bar 2 -> pad hit bar 3 (+15%) -> S1 HALF_TRIM bar 4 open (trims=1)
    # -> stage flickers 1 -> 2 -> 1 -> 2 -> 1 across bars 4..8 (must NEVER reset trims_in_position!)
    # -> 2-day reclaim restore fills bar 7 open (restores=1, trims MUST stay 1!)
    # -> bar 7 & 8 close S1 cannot trigger a 2nd HALF_TRIM or 2nd RESTORE!
    # -> bar 9 WL exit -> FULL_EXIT fills bar 10 open (100% unlocked!)
    s0 = sleeves[0]
    s0.entry_signal[1] = True
    s0.close_adj[3] = 11.50
    s0.mtm_close_adj[3] = 11.50
    s0.s1_any[3] = True  # trim queued for bar 4 open
    s0.open_adj[4] = 11.20
    s0.close_adj[4] = 11.30
    s0.mtm_close_adj[4] = 11.30
    s0.stage[4] = 2  # boundary flicker 1 -> 2 -> 1
    s0.above_both[4] = False  # reclaim 2-day count starts on bars 5 & 6
    s0.close_adj[5] = 11.40
    s0.mtm_close_adj[5] = 11.40
    s0.stage[5] = 1
    s0.close_adj[6] = 11.60  # 2nd day above_both + yang + no s1 -> RESTORE queued for bar 7 open
    s0.mtm_close_adj[6] = 11.60
    s0.stage[6] = 2
    s0.open_adj[7] = 11.70
    s0.close_adj[7] = 11.80
    s0.mtm_close_adj[7] = 11.80
    s0.stage[7] = 1  # flicker back to green MUST NOT reset trims_in_position!
    s0.s1_any[7] = True  # blocked by max_half_trims_per_position=1
    s0.s1_any[8] = True  # still blocked
    s0.open_adj[8:] = 11.80
    s0.close_adj[8:] = 11.80
    s0.mtm_close_adj[8:] = 11.80
    s0.v3_zg_wl[9] = 2
    s0.open_adj[10] = 11.50

    # Activate 24 more sleeves with simple entries & exits to test multi-sleeve independence
    for k in range(1, 25):
        sk = sleeves[k]
        sk.entry_signal[2] = True
        sk.close_adj[4] = 10.0 * (1.0 + 0.01 * k)
        sk.mtm_close_adj[4] = sk.close_adj[4]
        sk.v3_zg_wl[6] = 2

    cfg = PortfolioConfig(initial_capital_per_sleeve=100_000.0, one_way_fee_bps=30.0)
    res = run_closed_swing_ledger(sleeves, cal, cfg)

    # Zero cross-financing & exact NAV accounting identity every day: NAV = cash + holdings
    assert abs(res["initial_total_nav"] - 4_000_000.0) < 1e-8
    assert np.max(np.abs(res["daily_nav"] - (res["daily_cash"] + res["daily_holdings"]))) < 1e-8
    # Idle sleeves 25..39 keep exact 100,000 each -> total idle cash >= 1,500,000
    assert float(np.min(res["daily_cash"])) >= 1_500_000.0 - 1e-6

    tr0 = next(t for t in res["completed_trades"] if t["ts_code"] == "SYN000.SZ")
    acts = [a["action"] for a in tr0["actions"]]
    assert acts == ["ENTRY", "HALF_TRIM", "RESTORE", "FULL_EXIT"]
    assert tr0["trims_in_position"] == 1
    assert tr0["restores_in_position"] == 1
    assert tr0["exit_bar"] == 10

    return {
        "passed": True,
        "t1_lock_blocked_shares": round(float(sell_res["blocked_locked_shares"]), 6),
        "s0_actions": acts,
        "max_nav_identity_err": float(np.max(np.abs(res["daily_nav"] - (res["daily_cash"] + res["daily_holdings"])))),
    }


def test_6_end_of_window_open_mtm_censored_and_fee_stress() -> dict:
    """Zero HORIZON_CLOSE, explicit open/censored MTM ledger, and exact 60bp vs 100bp stress."""
    cal = [f"2025-07-{d:02d}" for d in range(1, 11)]

    # Sleeve 0: enters bar 2, open at T-1 (no exit)
    s0 = SleeveInput.create_default("000010.SYN", len(cal), base_px=10.0)
    s0.entry_signal[1] = True
    s0.close_adj[-1] = 11.0
    s0.mtm_close_adj[-1] = 11.0

    # Sleeve 1: enters bar 2, WL exit queued bar 5 close, halted bar 6..9 (HALTED_OR_LOCKED_PENDING_EXIT)
    s1 = SleeveInput.create_default("000011.SYN", len(cal), base_px=10.0)
    s1.entry_signal[1] = True
    s1.close_adj[4] = 12.0
    s1.mtm_close_adj[4] = 12.0
    s1.close_adj[5] = 11.5
    s1.mtm_close_adj[5] = 11.5
    s1.v3_zg_wl[5] = 2
    for b in range(6, 10):
        s1.is_halt[b] = True
        s1.open_adj[b] = np.nan
        s1.close_adj[b] = np.nan
        s1.mtm_close_adj[b] = 11.5

    # Sleeve 2: enters bar 2, delisted on bar 8..9 (DELISTED_CENSORED)
    s2 = SleeveInput.create_default("000012.SYN", len(cal), base_px=10.0)
    s2.entry_signal[1] = True
    for b in range(8, 10):
        s2.is_delisted[b] = True
        s2.open_adj[b] = np.nan
        s2.close_adj[b] = np.nan
        s2.mtm_close_adj[b] = 9.0

    # Sleeve 3: completed round trip (for clean 60bp vs 100bp fee comparison)
    s3 = SleeveInput.create_default("000013.SYN", len(cal), base_px=10.0)
    s3.entry_signal[1] = True
    s3.open_adj[2] = 10.0
    s3.close_adj[3] = 11.50
    s3.mtm_close_adj[3] = 11.50
    s3.v3_zg_wl[3] = 2
    s3.open_adj[4] = 11.0

    cfg60 = PortfolioConfig(initial_capital_per_sleeve=100_000.0, one_way_fee_bps=30.0)
    all4 = run_four_shadow_ledgers([s0, s1, s2, s3], cal, cfg60, stress_one_way_fee_bps=50.0)

    for key in ("T2", "T5", "H20", "SWING"):
        assert all4[key]["horizon_close_count"] == 0
        for tr in all4[key]["completed_trades"]:
            assert all(a["action"] != "HORIZON_CLOSE" for a in tr["actions"])

    sw60 = all4["SWING"]
    sw100 = all4["STRESS_100BP"]["SWING"]
    assert sw60["open_position_count"] == 3
    assert sw60["censored_position_count"] == 2
    statuses = {p["ts_code"]: p["status"] for p in sw60["open_positions"]}
    assert statuses["000010.SYN"] == "OPEN_END_OF_WINDOW"
    assert statuses["000011.SYN"] == "HALTED_OR_LOCKED_PENDING_EXIT"
    assert statuses["000012.SYN"] == "DELISTED_CENSORED"
    assert sw60["censored_zero_value_nav_ret"] < sw60["total_nav_ret"]
    assert sw100["total_fees_paid"] > sw60["total_fees_paid"]
    assert sw100["final_nav"] < sw60["final_nav"]

    # Check exact round-trip 60bp vs 100bp on completed trade s3
    tr60 = next(t for t in sw60["completed_trades"] if t["ts_code"] == "000013.SYN")["net_ret"]
    tr100 = next(t for t in sw100["completed_trades"] if t["ts_code"] == "000013.SYN")["net_ret"]
    exp60 = 1.1 * (1.0 - 0.003) / (1.0 + 0.003) - 1.0
    exp100 = 1.1 * (1.0 - 0.005) / (1.0 + 0.005) - 1.0
    assert abs(tr60 - exp60) < 1e-7
    assert abs(tr100 - exp100) < 1e-7

    return {
        "passed": True,
        "open_statuses": statuses,
        "swing_60bp_ret": sw60["total_nav_ret"],
        "swing_100bp_ret": sw100["total_nav_ret"],
        "censored_zero_nav_ret": sw60["censored_zero_value_nav_ret"],
    }


def test_7_stratified_symmetric_permutation_199x_and_stats() -> dict:
    """Contract V2 full symmetric group S_m 199x (seed 23031) + Basic CI + Studentized + Power Gate."""
    expected_strata = {40: (3, False), 24: (3, False), 16: (2, False), 10: (1, False), 4: (1, True)}
    summary = {}
    for n, (exp_g, exp_low) in expected_strata.items():
        codes = [f"C{i:03d}.SZ" for i in range(n)]
        vols = [0.015 + 0.001 * i for i in range(n)]
        out1 = generate_stratified_symmetric_permutations(codes, vols, "20250115", n_replicates=199, base_seed=23031)
        out2 = generate_stratified_symmetric_permutations(codes, vols, "20250115", n_replicates=199, base_seed=23031)
        assert out1["neutral_fallback"] is False
        assert out1["n_strata"] == exp_g
        assert out1["low_support"] is exp_low
        assert out1["map_hashes"] == out2["map_hashes"]
        assert out1["integrity"]["base_seed"] == 23031
        assert out1["integrity"]["n_replicates"] == 199
        assert out1["integrity"]["multi_cycle_replicate_count"] > 0
        assert out1["integrity"]["natural_fixed_points_total"] > 0  # natural fixed points preserved!
        summary[str(n)] = {
            "n_strata": out1["n_strata"],
            "strata_sizes": out1["strata_sizes"],
            "natural_fixed_points_total": out1["integrity"]["natural_fixed_points_total"],
            "multi_cycle_reps": out1["integrity"]["multi_cycle_replicate_count"],
        }

    # N = 0 empty fallback
    empty = generate_stratified_symmetric_permutations([], [], "20250115")
    assert empty["neutral_fallback"] is True and empty["no_d_opportunity"] is True

    # Skewed bootstrap check: Basic pivotal 95% CI = obs_mean - quantile([0.975, 0.025])
    rng = np.random.default_rng(12345)
    skewed_diff = 0.002 + (rng.exponential(0.01, size=200) - 0.01)
    boot = paired_circular_block_bootstrap(skewed_diff, block_len=20, n_resamples=999, seed=220304)
    assert boot["ci_95"][0] < boot["observed_mean"] < boot["ci_95"][1]
    assert 0.0 < boot["p_one_sided"] <= 1.0 and 0.0 < boot["p_studentized_one_sided"] <= 1.0

    # Verify Basic CI polarity explicitly: strongly positive signal passes > 0 & Studentized p < 0.05
    pos_diff = 0.003 + 0.004 * rng.standard_normal(160)
    boot_pos = paired_circular_block_bootstrap(pos_diff, block_len=20, n_resamples=999, seed=220304)
    assert boot_pos["p_one_sided"] < 0.05 and boot_pos["p_studentized_one_sided"] < 0.05
    assert boot_pos["ci_95"][0] > 0.0

    holm = holm_stepdown([0.004, 0.018, 0.049], alpha=0.05)
    assert holm["rejected"] == [True, True, True]
    holm2 = holm_stepdown([0.004, 0.030, 0.049], alpha=0.05)
    assert holm2["rejected"] == [True, False, False]

    # Power floor & effective_stock_years check (40 sleeves, 362 sessions each: 120 warmup -> 242*40/242 = 40.0)
    sleeves_40 = [SleeveInput.create_default(f"PWR{i:02d}.SZ", 362, base_px=10.0) for i in range(40)]
    low_power = evaluate_participation_and_power_gate(
        {"completed_trade_count": 54, "covered_stock_count": 25, "mean_daily_gross_exposure": 0.15, "filled_initial_entries": 54},
        sleeves_40,
    )
    assert abs(low_power["effective_stock_years"] - 40.0) < 1e-9
    assert low_power["checks"]["completed_trades_ge_floor"] is False
    assert low_power["pass"] is False

    high_power = evaluate_participation_and_power_gate(
        {"completed_trade_count": 65, "covered_stock_count": 25, "mean_daily_gross_exposure": 0.15, "filled_initial_entries": 65},
        sleeves_40,
    )
    assert high_power["pass"] is True

    return {
        "passed": True,
        "strata_summary": summary,
        "n0_neutral_fallback": empty["neutral_fallback"],
        "boot_pos_p": boot_pos["p_one_sided"],
        "boot_pos_studentized_p": boot_pos["p_studentized_one_sided"],
        "effective_stock_years_check": low_power["effective_stock_years"],
    }


def test_8_v22_four_brick_latch_locked_buffer_and_high_s1() -> dict:
    """V2.2 Patch A: Four-brick profit-pad latch, signal-day buffer lock, high_s1 vs soft_shrink exemption."""
    cal = [f"2025-08-{d:02d}" for d in range(1, 16)]

    # Sleeve A (small_pulse): bar 3 pre-pad flip_green must NOT exit (no SMALL_PULSE_BRICK_FLIP);
    # bar 4 >= +12% latches profit_pad; bar 5 four_brick_hit arms four_brick_armed=True (no trim);
    # bar 7 flip_green triggers PULSE_FOUR_RED_ARMED_FLIP_GREEN -> exit at bar 8 open.
    slv_a = SleeveInput.create_default("300101.SYN", len(cal), base_px=10.0)
    slv_a.entry_signal[1] = True
    slv_a.exit_route[:] = "small_pulse"
    slv_a.flip_green[3] = True
    slv_a.close_adj[4] = 11.40
    slv_a.mtm_close_adj[4] = 11.40
    slv_a.four_brick_hit[5] = True
    slv_a.close_adj[5:8] = 11.50
    slv_a.mtm_close_adj[5:8] = 11.50
    slv_a.flip_green[7] = True

    # Sleeve B (small_pulse, never reaches profit pad): four_brick_hit + flip_green stays open
    slv_b = SleeveInput.create_default("300102.SYN", len(cal), base_px=10.0)
    slv_b.entry_signal[1] = True
    slv_b.exit_route[:] = "small_pulse"
    slv_b.four_brick_hit[3] = True
    slv_b.flip_green[5] = True

    # Sleeve C (large_trend, lock_signal_day_stop_buffer=True): bar 1 buffer=0.02 -> 9.20*0.98=9.016;
    # bar 2+ buffer drops to 0.005 -> 9.154. Bar 3 closes 9.05 (holds), bar 4 closes 8.98 (stops bar 5).
    slv_c = SleeveInput.create_default("600103.SYN", len(cal), base_px=10.0)
    slv_c.entry_signal[1] = True
    slv_c.stop_anchor_px[1] = 9.20
    slv_c.stop_anchor_buf_pct[1] = 0.02
    slv_c.stop_anchor_buf_pct[2:] = 0.005
    slv_c.close_adj[3] = 9.05
    slv_c.mtm_close_adj[3] = 9.05
    slv_c.close_adj[4] = 8.98
    slv_c.mtm_close_adj[4] = 8.98

    # Sleeve D (large_trend): pre-pad high_s1 bypasses fangmaifei_score=5 -> HALF_TRIM bar 4 open
    slv_d = SleeveInput.create_default("600104.SYN", len(cal), base_px=10.0)
    slv_d.entry_signal[1] = True
    slv_d.high_s1[3] = True
    slv_d.fangmaifei_score[3] = 5
    slv_d.above_both[:] = False

    # Sleeve E (large_trend, post-pad): s1_soft_shrink + s1_any with fangmaifei_score=4 MUST be exempted;
    # bar 6 with fangmaifei_score=2 trims at bar 7 open.
    slv_e = SleeveInput.create_default("600105.SYN", len(cal), base_px=10.0)
    slv_e.entry_signal[1] = True
    slv_e.close_adj[3:] = 11.40
    slv_e.mtm_close_adj[3:] = 11.40
    slv_e.s1_any[4] = True
    slv_e.s1_soft_shrink[4] = True
    slv_e.fangmaifei_score[4] = 4  # exempted
    slv_e.s1_any[6] = True
    slv_e.s1_soft_shrink[6] = True
    slv_e.fangmaifei_score[6] = 2  # triggers HALF_TRIM for bar 7 open
    slv_e.above_both[:] = False

    cfg = PortfolioConfig(initial_capital_per_sleeve=100_000.0, one_way_fee_bps=30.0)
    res = run_closed_swing_ledger([slv_a, slv_b, slv_c, slv_d, slv_e], cal, cfg)

    tr_a = next(t for t in res["completed_trades"] if t["ts_code"] == "300101.SYN")
    assert tr_a["exit_reason"] == "PULSE_FOUR_RED_ARMED_FLIP_GREEN"
    assert tr_a["exit_bar"] == 8
    assert tr_a["four_brick_armed"] is True
    assert tr_a["four_brick_arm_bar"] == 5
    assert tr_a["trims_in_position"] == 0

    op_b = next(p for p in res["open_positions"] if p["ts_code"] == "300102.SYN")
    assert op_b["pos_state"] == "FULL"
    assert op_b["profit_pad_latched"] is False

    tr_c = next(t for t in res["completed_trades"] if t["ts_code"] == "600103.SYN")
    assert tr_c["exit_reason"] == "STOP_ANCHOR_BREAK"
    assert tr_c["exit_bar"] == 5

    op_d = next(p for p in res["open_positions"] if p["ts_code"] == "600104.SYN")
    assert op_d["pos_state"] == "HALF"
    assert op_d["trims_in_position"] == 1

    op_e = next(p for p in res["open_positions"] if p["ts_code"] == "600105.SYN")
    assert op_e["pos_state"] == "HALF"
    assert op_e["trims_in_position"] == 1
    assert any(a["exec_bar"] == 7 and a["action"] == "HALF_TRIM" for a in op_e["actions"])

    return {
        "passed": True,
        "a_exit_reason": tr_a["exit_reason"],
        "a_four_brick_arm_bar": tr_a["four_brick_arm_bar"],
        "c_stop_exit_bar": tr_c["exit_bar"],
        "d_high_s1_state": op_d["pos_state"],
        "e_soft_s1_trim_bar": next(a["exec_bar"] for a in op_e["actions"] if a["action"] == "HALF_TRIM"),
    }


def test_9_v22_bootstrap_se_floor_and_tail_block_alignment() -> dict:
    """V2.2 Patch B: Prevent 1e10 studentized blowup on zero blocks & align tail block to length n."""
    n = 733  # 733 % 20 == 13 -> tail block shorter than b=20
    diff = np.zeros(n, dtype=np.float64)
    diff[10:18] = 0.004  # sparse burst so most circular resamples contain many zero blocks

    boot = paired_circular_block_bootstrap(diff, block_len=20, n_resamples=999, seed=220304)
    expected_floor = max(0.05 * boot["se_obs"], 1e-12)
    assert abs(boot["se_floor"] - expected_floor) < 1e-18
    assert boot["se_floor"] > 0.0
    assert np.isfinite(boot["t_obs"]) and abs(boot["t_obs"]) < 100.0
    assert 0.0 < boot["p_studentized_one_sided"] <= 1.0

    # Verify _block_means_truncated computes block means on exact length-n vector (733), not 740
    vec = np.arange(1, n + 1, dtype=np.float64)
    n_blocks = int(np.ceil(n / 20))
    bmeans = _block_means_truncated(vec, 20, n_blocks)
    assert len(bmeans) == n_blocks
    expected_tail = float(np.mean(vec[(n_blocks - 1) * 20:]))  # 13 tail items (721..733 -> mean 727.0)
    assert abs(bmeans[-1] - expected_tail) < 1e-12

    return {
        "passed": True,
        "n": n,
        "se_obs": boot["se_obs"],
        "se_floor": boot["se_floor"],
        "t_obs": boot["t_obs"],
        "p_studentized_one_sided": boot["p_studentized_one_sided"],
        "tail_block_mean": float(bmeans[-1]),
    }


def test_10_v22_prewindow_warmup_and_bistratified_permutations() -> dict:
    """V2.2 Patch C: Pre-window warmup dedup (~165.8 stock-years) & Vol x Size bi-stratified S_m."""
    n_days = 670
    cal = [f"2014-01-{i:04d}" for i in range(n_days)]
    sleeves = []
    pre_sessions = {}
    for idx in range(60):
        slv = SleeveInput.create_default(f"L{idx:03d}.SZ", n_days, base_px=10.0)
        slv.is_halt[-1] = True  # 669 active sessions -> 60 * 669 / 242 = 165.868 stock-years
        slv.pre_window_active_sessions = 700
        sleeves.append(slv)
        pre_sessions[slv.ts_code] = 700

    dummy_ledger = {
        "completed_trade_count": 100,
        "covered_stock_count": 30,
        "mean_daily_gross_exposure": 0.25,
        "filled_initial_entries": 100,
    }
    gate_prewarmed = evaluate_participation_and_power_gate(
        dummy_ledger, sleeves, warmup_sessions=120, pre_window_active_sessions=pre_sessions
    )
    assert abs(gate_prewarmed["effective_stock_years"] - (60 * 669 / 242.0)) < 1e-6

    gate_cold = evaluate_participation_and_power_gate(
        dummy_ledger, sleeves, warmup_sessions=120, pre_window_active_sessions={s.ts_code: 0 for s in sleeves}
    )
    assert abs(gate_cold["effective_stock_years"] - (60 * (669 - 120) / 242.0)) < 1e-6

    # Bi-stratified permutations on 60 codes: 3 vol strata x 2 size sub-strata = 6 cells x 10 codes
    codes = [f"B{i:03d}.SZ" for i in range(60)]
    vol_m = [0.01 + 0.002 * (i // 20) + 0.00001 * i for i in range(60)]
    size_m = [18.0 + (i % 20) * 0.15 for i in range(60)]
    bi = generate_bistratified_symmetric_permutations(
        codes, vol_m, size_m, "20161230", n_reps=199, base_seed=23031
    )
    assert bi["vol_strata_count"] == 3
    assert bi["n_strata"] == 6
    assert bi["strata_sizes"] == [10, 10, 10, 10, 10, 10]
    code_to_cell = {c: cell_idx for cell_idx, cell in enumerate(bi["strata"]) for c in cell}
    for rep in range(1, 200):
        mp = bi["replicates"][rep]
        assert len(mp) == 60
        assert all(code_to_cell[k] == code_to_cell[v] for k, v in mp.items())

    return {
        "passed": True,
        "effective_stock_years_prewarmed": round(gate_prewarmed["effective_stock_years"], 4),
        "effective_stock_years_cold": round(gate_cold["effective_stock_years"], 4),
        "bi_vol_strata": bi["vol_strata_count"],
        "bi_n_strata": bi["n_strata"],
        "bi_strata_sizes": bi["strata_sizes"],
    }


def test_11_swing():
    dates=['2016-01-27','2016-01-28','2016-01-29','2016-02-01','2016-02-02','2016-02-03','2016-02-04','2016-02-05']
    s=SleeveInput.create_default('SYN',len(dates))
    s.entry_signal[0]=True
    s.exit_route[:]='small_pulse'
    s.high_s1[2]=True
    s.is_halt[3:5]=True
    s.ref_prev_close[5:]=[10,9,8.1]
    for a in (s.raw_open,s.open_adj,s.raw_close,s.close_adj,s.high_adj,s.low_adj,s.raw_high,s.raw_low,s.mtm_close_adj):
        a[3:]=[np.nan,np.nan,9,8.1,7.8]
    r=run_closed_swing_ledger([s],dates,PortfolioConfig())
    t=r['completed_trades'][0]
    assert (t['exit_sig_bar'],t['due_bar'],t['exit_bar'])==(2,3,7)
    assert t['deferred_exit'] and r['deferred_exit_count']==r['deferred_exit_trade_count']==1
    assert r['deferred_bars_total']==r['deferred_sell_bars_total']==t['deferred_bars']==4
    assert t['due_open_to_fill_ret'] is None and abs(t['signal_close_to_fill_ret']+.22)<1e-9
    assert abs(r['final_nav']-1e5*.78*.997/1.003)<1e-5
    assert abs(r['deferred_loss_vs_signal']-22000/1.003)<1e-5
    return dict(passed=True,trade=t,nav=r['final_nav'])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-json", required=True, type=Path)
    args = parser.parse_args()

    ledger_path = Path(__file__).resolve().parent / "qgqm_stage_b_portfolio_ledger_v2_3.py"
    ledger_sha = hashlib.sha256(ledger_path.read_bytes()).hexdigest()

    results = {
        "test_1_cross_month_suspension_master_clock": test_1_cross_month_suspension_master_clock(),
        "test_2_limit_up_open_rejection_and_restore_no_chase": test_2_limit_up_open_rejection_and_restore_no_chase(),
        "test_3_three_day_limit_down_deferral_and_priority": test_3_three_day_limit_down_deferral_and_priority(),
        "test_4_profit_pad_first_hit_latch_and_zge_s1_rules": test_4_profit_pad_first_hit_latch_and_zge_s1_rules(),
        "test_5_half_trim_restore_t1_lock_and_40sleeve_accounting": test_5_half_trim_restore_t1_lock_and_40sleeve_accounting(),
        "test_6_end_of_window_open_mtm_censored_and_fee_stress": test_6_end_of_window_open_mtm_censored_and_fee_stress(),
        "test_7_stratified_symmetric_permutation_199x_and_stats": test_7_stratified_symmetric_permutation_199x_and_stats(),
        "test_8_v22_four_brick_latch_locked_buffer_and_high_s1": test_8_v22_four_brick_latch_locked_buffer_and_high_s1(),
        "test_9_v22_bootstrap_se_floor_and_tail_block_alignment": test_9_v22_bootstrap_se_floor_and_tail_block_alignment(),
        "test_10_v22_prewindow_warmup_and_bistratified_permutations": test_10_v22_prewindow_warmup_and_bistratified_permutations(),
    }
    results["test_11_swing"] = test_11_swing()
    all_passed = all(bool(v["passed"]) for v in results.values())
    assert all_passed

    receipt = {
        "receipt_type": "B_LEDGER_SYNTHETIC_UNIT_TEST_RECEIPT",
        "task": "QGQM-W25-01A",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "ledger_file": ledger_path.name,
        "ledger_sha256": ledger_sha,
        "test_suite_file": Path(__file__).name,
        "all_passed": True,
        "test_count": len(results),
        "kb40_unseen_bytes_read": 0,
        "real_data_bytes_read": 0,
        "RESEARCH_ONLY": True,
        "FIT": 0,
        "strategy_runs": 0,
        "orders_sent": False,
        "production_allowed": False,
        "buy_gate_updated": False,
        "pyc_count": 0,
        "tests": results,
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"ALL {len(results)}/{len(results)} SYNTHETIC LEDGER TESTS PASSED | ledger_sha256={ledger_sha}")


if __name__ == "__main__":
    main()
