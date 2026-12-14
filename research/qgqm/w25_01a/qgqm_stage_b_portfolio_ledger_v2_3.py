#!/usr/bin/env python3
"""QGQM-W25-01A (V2.3): Stage B Equal-Capital Portfolio Ledger & Bi-Stratified Permutation Engine.

Pure infrastructure module (zero real market data reads, zero hardcoded personal paths).
Implements:
  1. Pure-causal 09:30 buy-side limit-up gate and sell-side limit-down/halt deferral gate.
  2. Equal-initial-capital per-sleeve shadow accounting (zero cross-financing, zero cash return,
     T+1 inventory lock, order priority queue, Profit-Pad First-Hit Latch, no HORIZON_CLOSE).
  3. Four shadow ledgers: T+2, T+5, H20, and Closed Swing (with 60bp base & 100bp stress).
  4. QGQM-KB-STAT-01 coarse-stratified full symmetric permutation group 199x generator (natural fixed points).
  5. Paired circular block bootstrap and Holm step-down test helpers.

RESEARCH_ONLY=true | FIT=0 | orders_sent=false | production_allowed=false | buy_gate_updated=false
"""
import sys
sys.dont_write_bytecode = True

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Optional, Sequence
import numpy as np


PRIORITY_FULL_EXIT = 3
PRIORITY_HALF_TRIM = 2
PRIORITY_BUY = 1

BREAKOUT_ENTRY_TYPES = frozenset({
    "b2_ignite",
    "breakout_keyk",
    "brick_local",
    "brick_19",
    "brick_21",
})


def is_limit_up_open_pure_causal(
    raw_open: float,
    ref_prev_close: float,
    lim: float,
) -> bool:
    """Pure-causal 09:30 buy-side limit-up check using ONLY (raw_open, ref_prev_close, lim)."""
    if not (
        np.isfinite(raw_open)
        and np.isfinite(ref_prev_close)
        and np.isfinite(lim)
        and raw_open > 0.0
        and ref_prev_close > 0.0
        and lim > 0.0
    ):
        return True
    up_px = float(np.floor(ref_prev_close * (1.0 + lim) * 100.0 + 0.5) / 100.0)
    return bool(raw_open >= up_px - 1e-6)


def is_limit_down_sell_blocked(
    is_halt: bool,
    raw_open: float,
    ref_prev_close: float,
    lim: float,
    open_liquidity_proven: bool = False,
) -> bool:
    """Strictly causal 09:30 sell-side block using ONLY (is_halt, raw_open, ref_prev_close, lim, open_liquidity_proven)."""
    if is_halt:
        return True
    if not (
        np.isfinite(raw_open)
        and np.isfinite(ref_prev_close)
        and np.isfinite(lim)
        and raw_open > 0.0
        and ref_prev_close > 0.0
        and lim > 0.0
    ):
        return True
    dn_px = float(np.ceil(ref_prev_close * (1.0 - lim) * 100.0 - 0.5) / 100.0)
    if (raw_open <= dn_px + 1e-6) and (not open_liquidity_proven):
        return True
    return False


@dataclass
class PortfolioConfig:
    initial_capital_per_sleeve: float = 100_000.0
    one_way_fee_bps: float = 30.0
    max_half_trims_per_position: int = 1
    max_restores_per_position: int = 1
    enable_reclaim_restore: bool = True
    s1_bypass_fangmaifei: bool = True
    allow_fangmaifei_exempt_soft_s1: bool = True
    fangmaifei_hold_min: int = 4
    enforce_small_cap_s1_full_exit: bool = True
    close_below_yl_exit: bool = True
    lock_signal_day_stop_buffer: bool = True
    use_three_quarter_yin_veto: bool = True
    yin_veto_ratio: float = 0.75
    s1_policy: str = "NATIVE"  # NATIVE, FULL, DEFENSIVE or RUNNER


@dataclass
class SleeveInput:
    ts_code: str
    open_adj: np.ndarray
    high_adj: np.ndarray
    low_adj: np.ndarray
    close_adj: np.ndarray
    mtm_close_adj: np.ndarray
    raw_open: np.ndarray
    raw_high: np.ndarray
    raw_low: np.ndarray
    raw_close: np.ndarray
    ref_prev_close: np.ndarray
    lim: np.ndarray
    is_halt: np.ndarray
    is_delisted: np.ndarray
    open_liquidity_proven: np.ndarray
    volume: np.ndarray
    yl: np.ndarray
    oc: np.ndarray
    entry_signal: np.ndarray
    entry_type: np.ndarray
    stop_anchor_px: np.ndarray
    stop_anchor_buf_pct: np.ndarray
    stop_be_arm_pct: np.ndarray
    stop_be_floor_pct: np.ndarray
    stop_yin_veto_oc_pct: np.ndarray
    exit_route: np.ndarray
    stage: np.ndarray
    profit_pad_pct: np.ndarray
    s1_any: np.ndarray
    didi: np.ndarray
    v3_zg_wl: np.ndarray
    wl_dead_cross_yl: np.ndarray
    above_both: np.ndarray
    fangmaifei_score: np.ndarray
    four_brick_hit: np.ndarray
    flip_green: np.ndarray
    is_yang: np.ndarray
    is_small_cap_s1_hard: np.ndarray
    high_s1: Optional[np.ndarray] = None
    s1_soft_shrink: Optional[np.ndarray] = None
    pre_window_active_sessions: int = 0
    runner_ok: Optional[np.ndarray] = None
    runner_break: Optional[np.ndarray] = None
    white_break: Optional[np.ndarray] = None

    @classmethod
    def create_default(cls, ts_code: str, n_days: int, base_px: float = 10.0) -> "SleeveInput":
        """Build a clean, valid, idle sleeve of length n_days for tests or sparse adapters."""
        px = np.full(n_days, float(base_px), dtype=np.float64)
        prev = np.r_[px[0], px[:-1]] if n_days > 0 else np.empty(0, dtype=np.float64)
        return cls(
            ts_code=str(ts_code),
            open_adj=px.copy(),
            high_adj=px.copy(),
            low_adj=px.copy(),
            close_adj=px.copy(),
            mtm_close_adj=px.copy(),
            raw_open=px.copy(),
            raw_high=px.copy(),
            raw_low=px.copy(),
            raw_close=px.copy(),
            ref_prev_close=prev,
            lim=np.full(n_days, 0.10, dtype=np.float64),
            is_halt=np.zeros(n_days, dtype=bool),
            is_delisted=np.zeros(n_days, dtype=bool),
            open_liquidity_proven=np.zeros(n_days, dtype=bool),
            volume=np.full(n_days, 1_000.0, dtype=np.float64),
            yl=np.full(n_days, base_px * 0.90, dtype=np.float64),
            oc=np.zeros(n_days, dtype=np.float64),
            entry_signal=np.zeros(n_days, dtype=bool),
            entry_type=np.full(n_days, "b2_ignite", dtype=object),
            stop_anchor_px=np.full(n_days, base_px * 0.92, dtype=np.float64),
            stop_anchor_buf_pct=np.full(n_days, 0.005, dtype=np.float64),
            stop_be_arm_pct=np.full(n_days, 0.04, dtype=np.float64),
            stop_be_floor_pct=np.zeros(n_days, dtype=np.float64),
            stop_yin_veto_oc_pct=np.full(n_days, -0.025, dtype=np.float64),
            exit_route=np.full(n_days, "large_trend", dtype=object),
            stage=np.full(n_days, 1, dtype=np.int64),
            profit_pad_pct=np.full(n_days, 0.12, dtype=np.float64),
            s1_any=np.zeros(n_days, dtype=bool),
            didi=np.zeros(n_days, dtype=bool),
            v3_zg_wl=np.ones(n_days, dtype=np.int64),
            wl_dead_cross_yl=np.zeros(n_days, dtype=bool),
            above_both=np.ones(n_days, dtype=bool),
            fangmaifei_score=np.full(n_days, 5, dtype=np.int64),
            four_brick_hit=np.zeros(n_days, dtype=bool),
            flip_green=np.zeros(n_days, dtype=bool),
            is_yang=np.ones(n_days, dtype=bool),
            is_small_cap_s1_hard=np.zeros(n_days, dtype=bool),
            high_s1=np.zeros(n_days, dtype=bool),
            s1_soft_shrink=np.zeros(n_days, dtype=bool),
            pre_window_active_sessions=0,
        )


@dataclass
class PendingOrder:
    kind: str  # "ENTRY", "RESTORE", "HALF_TRIM", "FULL_EXIT"
    priority: int
    reason: str
    sig_bar: int
    entry_type: str = ""
    stop_anchor_px: float = np.nan
    stop_anchor_buf_pct: float = 0.0
    exit_route: str = ""
    is_small_cap_s1_hard: bool = False


@dataclass
class SleeveState:
    ts_code: str
    cash: float
    shares_sellable: float = 0.0
    shares_locked_t1: float = 0.0
    pos_state: str = "FLAT"  # "FLAT", "FULL", "HALF"
    entry_bar: int = -1
    entry_sig_bar: int = -1
    entry_date: str = ""
    entry_px: float = np.nan
    entry_type: str = ""
    stop_anchor_px: float = np.nan
    stop_anchor_buf_pct: float = 0.0
    exit_route: str = ""
    is_small_cap_s1_hard: bool = False
    profit_pad_latched: bool = False
    profit_pad_latch_bar: int = -1
    four_brick_armed: bool = False
    four_brick_arm_bar: int = -1
    be_armed: bool = False
    trims_in_position: int = 0
    restores_in_position: int = 0
    planned_exit_bar: int = -1
    pending_order: Optional[PendingOrder] = None
    last_valid_mtm_px: float = np.nan
    current_buy_turnover_notional: float = 0.0
    current_sell_turnover_notional: float = 0.0
    current_fee_paid: float = 0.0
    current_cash_at_entry: float = 0.0
    actions: list[dict[str, Any]] = field(default_factory=list)


def execute_buy_order(
    state: SleeveState,
    exec_px: float,
    fee_rate: float,
) -> dict[str, Any]:
    """Spend sleeve cash (zero leverage) to buy T+1 locked shares at exec_px."""
    if state.cash <= 1e-12 or not np.isfinite(exec_px) or exec_px <= 0.0:
        return {"filled": False, "shares_bought": 0.0, "gross": 0.0, "fee": 0.0}
    gross = state.cash / (1.0 + fee_rate)
    fee = state.cash - gross
    shares_bought = gross / exec_px
    state.cash = 0.0
    state.shares_locked_t1 += shares_bought
    state.current_buy_turnover_notional += gross
    state.current_fee_paid += fee
    return {
        "filled": True,
        "shares_bought": float(shares_bought),
        "gross": float(gross),
        "fee": float(fee),
    }


def execute_sell_order(
    state: SleeveState,
    desired_shares: float,
    exec_px: float,
    fee_rate: float,
) -> dict[str, Any]:
    """Sell up to state.shares_sellable only; T+1 locked shares cannot be sold same day."""
    if desired_shares <= 1e-12 or state.shares_sellable <= 1e-12:
        return {
            "filled_shares": 0.0,
            "blocked_locked_shares": float(max(0.0, desired_shares - state.shares_sellable)),
            "gross": 0.0,
            "fee": 0.0,
            "proceeds": 0.0,
        }
    if not np.isfinite(exec_px) or exec_px <= 0.0:
        raise ValueError(f"Invalid execution price for sell: {exec_px}")
    sell_shares = min(float(desired_shares), float(state.shares_sellable))
    blocked_locked = max(0.0, float(desired_shares) - sell_shares)
    gross = sell_shares * exec_px
    fee = gross * fee_rate
    proceeds = gross - fee
    state.shares_sellable -= sell_shares
    if state.shares_sellable < 1e-12:
        state.shares_sellable = 0.0
    state.cash += proceeds
    state.current_sell_turnover_notional += gross
    state.current_fee_paid += fee
    return {
        "filled_shares": float(sell_shares),
        "blocked_locked_shares": float(blocked_locked),
        "gross": float(gross),
        "fee": float(fee),
        "proceeds": float(proceeds),
    }


def _resolve_mtm_price(slv: SleeveInput, t: int, last_valid: float) -> float:
    mtm = float(slv.mtm_close_adj[t])
    if np.isfinite(mtm) and mtm > 0.0:
        return mtm
    cls_px = float(slv.close_adj[t])
    if np.isfinite(cls_px) and cls_px > 0.0:
        return cls_px
    return float(last_valid)


def _validate_sleeves_and_calendar(
    sleeves: Sequence[SleeveInput],
    calendar: Sequence[str],
) -> int:
    n_days = len(calendar)
    if n_days == 0:
        raise ValueError("Calendar must be non-empty")
    if not sleeves:
        raise ValueError("Sleeves must be non-empty")
    seen_codes: set[str] = set()
    for slv in sleeves:
        if slv.ts_code in seen_codes:
            raise ValueError(f"Duplicate sleeve ts_code: {slv.ts_code}")
        seen_codes.add(slv.ts_code)
        for attr in (
            "open_adj", "high_adj", "low_adj", "close_adj", "mtm_close_adj",
            "raw_open", "raw_high", "raw_low", "raw_close", "ref_prev_close",
            "lim", "is_halt", "is_delisted", "open_liquidity_proven", "volume",
            "yl", "oc", "entry_signal", "entry_type", "stop_anchor_px",
            "stop_anchor_buf_pct", "stop_be_arm_pct", "stop_be_floor_pct",
            "stop_yin_veto_oc_pct", "exit_route", "stage", "profit_pad_pct",
            "s1_any", "didi", "v3_zg_wl", "wl_dead_cross_yl", "above_both",
            "fangmaifei_score", "four_brick_hit", "flip_green", "is_yang",
            "is_small_cap_s1_hard",
        ):
            arr = getattr(slv, attr)
            if len(arr) != n_days:
                raise ValueError(f"Length mismatch on {slv.ts_code}.{attr}: {len(arr)} != {n_days}")
        for opt_attr in ("high_s1", "s1_soft_shrink", "runner_ok", "runner_break", "white_break"):
            opt_arr = getattr(slv, opt_attr, None)
            if opt_arr is not None and len(opt_arr) != n_days:
                raise ValueError(f"Length mismatch on {slv.ts_code}.{opt_attr}: {len(opt_arr)} != {n_days}")
    return n_days


def _queue_order_with_priority(state: SleeveState, candidate: Optional[PendingOrder]) -> None:
    if candidate is None:
        return
    if state.pending_order is None or candidate.priority > state.pending_order.priority:
        state.pending_order = candidate


def _evaluate_op6_stop(
    slv: SleeveInput,
    state: SleeveState,
    t: int,
    config: PortfolioConfig,
) -> tuple[bool, str, bool]:
    """Return (any_stop_trig, stop_reason, hard_price_or_be_stop)."""
    close_px = float(slv.close_adj[t])
    open_px = float(slv.open_adj[t])
    pnl_c = close_px / max(state.entry_px, 1e-12) - 1.0
    if np.isfinite(slv.stop_be_arm_pct[t]) and pnl_c >= float(slv.stop_be_arm_pct[t]):
        state.be_armed = True

    if config.lock_signal_day_stop_buffer:
        buf = float(state.stop_anchor_buf_pct) if np.isfinite(state.stop_anchor_buf_pct) else 0.0
    else:
        buf = float(slv.stop_anchor_buf_pct[t]) if np.isfinite(slv.stop_anchor_buf_pct[t]) else 0.0
    if np.isfinite(state.stop_anchor_px) and close_px < state.stop_anchor_px * (1.0 - buf):
        return True, "STOP_ANCHOR_BREAK", True

    if config.close_below_yl_exit and np.isfinite(slv.yl[t]) and close_px < float(slv.yl[t]) * (1.0 - buf):
        return True, "STOP_CLOSE_BELOW_YL", True

    is_bo_type = state.entry_type in BREAKOUT_ENTRY_TYPES
    if config.use_three_quarter_yin_veto and is_bo_type and (t == state.entry_bar):
        sig_bar = state.entry_sig_bar
        if (
            sig_bar >= 0
            and (close_px < open_px)
            and (float(slv.oc[t]) <= float(slv.stop_yin_veto_oc_pct[t]))
            and (float(slv.volume[t]) >= config.yin_veto_ratio * max(float(slv.volume[sig_bar]), 1.0))
        ):
            return True, "STOP_3Q_YIN_FALSE_BO", False

    if state.be_armed and np.isfinite(slv.stop_be_floor_pct[t]) and pnl_c <= float(slv.stop_be_floor_pct[t]):
        return True, "STOP_BREAKEVEN", True

    return False, "", False


def _evaluate_swing_close_order(
    slv: SleeveInput,
    state: SleeveState,
    t: int,
    config: PortfolioConfig,
) -> Optional[PendingOrder]:
    """Close-of-day evaluation for Closed Swing ledger (never forces HORIZON_CLOSE)."""
    if state.pos_state == "FLAT":
        if state.pending_order is None and bool(slv.entry_signal[t]):
            anchor = float(slv.stop_anchor_px[t])
            if not np.isfinite(anchor) or anchor <= 0.0:
                anchor = float(slv.low_adj[t])
            sig_buf = float(slv.stop_anchor_buf_pct[t]) if np.isfinite(slv.stop_anchor_buf_pct[t]) else 0.0
            return PendingOrder(
                kind="ENTRY",
                priority=PRIORITY_BUY,
                reason="SIGNAL_ENTRY",
                sig_bar=t,
                entry_type=str(slv.entry_type[t]),
                stop_anchor_px=anchor,
                stop_anchor_buf_pct=sig_buf,
                exit_route=str(slv.exit_route[t]),
                is_small_cap_s1_hard=bool(slv.is_small_cap_s1_hard[t]),
            )
        return None

    close_px = float(slv.close_adj[t])
    pnl_c = close_px / max(state.entry_px, 1e-12) - 1.0
    pad_th = float(slv.profit_pad_pct[t])
    if (not state.profit_pad_latched) and np.isfinite(pad_th) and pnl_c >= pad_th:
        state.profit_pad_latched = True
        state.profit_pad_latch_bar = t

    stop_trig, stop_reason, hard_stop = _evaluate_op6_stop(slv, state, t, config)
    high_s1_hit = bool(slv.high_s1[t]) if slv.high_s1 is not None else False
    soft_s1_hit = bool(slv.s1_soft_shrink[t]) if slv.s1_soft_shrink is not None else False
    raw_s1_any = bool(slv.s1_any[t])
    hard_s1_hit = high_s1_hit or (raw_s1_any and not soft_s1_hit)
    s1_hit = raw_s1_any or high_s1_hit or soft_s1_hit
    is_small_cap_s1 = bool(config.enforce_small_cap_s1_full_exit and state.is_small_cap_s1_hard)

    # Optional research policies. The latch changes only after a real fill.
    if config.s1_policy != "NATIVE":
        runner = config.s1_policy in ("RUNNER","DEFENSIVE")
        tracking = runner and (state.trims_in_position > 0 or
            (state.pending_order is not None and state.pending_order.kind == "HALF_TRIM"))
        if stop_trig and (hard_stop or not state.profit_pad_latched):
            return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, stop_reason, t)
        if tracking and config.s1_policy == "RUNNER":
            if slv.white_break[t]:
                return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, "WHITE_BREAK", t)
            if state.trims_in_position > 0:
                return None
        if tracking and (slv.runner_break[t] or slv.didi[t] or slv.wl_dead_cross_yl[t]):
            return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, "RUNNER_BREAK", t)
        if s1_hit:
            safe = (runner and slv.runner_ok[t] and not slv.runner_break[t]
                    and not slv.didi[t] and not slv.wl_dead_cross_yl[t]
                    and not is_small_cap_s1
                    and slv.fangmaifei_score[t] >= config.fangmaifei_hold_min)
            if not safe or config.max_half_trims_per_position < 1:
                return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, "S1_FULL", t)
            if state.pos_state == "FULL" and not tracking:
                return PendingOrder("HALF_TRIM", PRIORITY_HALF_TRIM, "S1_RUNNER", t)
        if tracking:
            return None  # No restore, no second reduction.

    # Phase 1: pre-profit-pad latch (defend via Op6 close-stop / 3Q yin, or high-volume S1)
    if not state.profit_pad_latched:
        if stop_trig:
            return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, stop_reason, t)
        if high_s1_hit:
            if state.exit_route == "small_pulse" or is_small_cap_s1:
                reason = "SMALL_CAP_S1_FULL_EXIT" if is_small_cap_s1 else "PRE_PAD_HIGH_S1_FULL_EXIT"
                return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, reason, t)
            if state.pos_state == "FULL" and state.trims_in_position < config.max_half_trims_per_position:
                return PendingOrder("HALF_TRIM", PRIORITY_HALF_TRIM, "PRE_PAD_HIGH_S1_HALF_TRIM", t)
        return None

    # Phase 2: post-profit-pad latch (permanent while position remains open)
    if hard_stop:
        return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, stop_reason, t)

    didi_hit = bool(slv.didi[t])
    wl_state = int(slv.v3_zg_wl[t])
    wl_exit = wl_state in (2, 3)

    if state.exit_route == "small_pulse" or (is_small_cap_s1 and s1_hit):
        if s1_hit or didi_hit or wl_exit:
            reason = "SMALL_CAP_S1_FULL_EXIT" if (state.is_small_cap_s1_hard and s1_hit) else "SMALL_PULSE_S1_DIDI_WL"
            return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, reason, t)
        if (not state.four_brick_armed) and bool(slv.four_brick_hit[t]):
            state.four_brick_armed = True
            state.four_brick_arm_bar = t
        if state.four_brick_armed and bool(slv.flip_green[t]):
            return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, "PULSE_FOUR_RED_ARMED_FLIP_GREEN", t)
        return None

    # large_trend route
    if wl_exit or didi_hit or bool(slv.wl_dead_cross_yl[t]):
        return PendingOrder("FULL_EXIT", PRIORITY_FULL_EXIT, "LARGE_WL_OR_DIDI_FULL", t)

    s1_allowed = s1_hit and (
        (hard_s1_hit and config.s1_bypass_fangmaifei)
        or (not config.allow_fangmaifei_exempt_soft_s1)
        or (int(slv.fangmaifei_score[t]) < config.fangmaifei_hold_min)
    )
    if s1_allowed:
        if state.pos_state == "FULL" and state.trims_in_position < config.max_half_trims_per_position:
            return PendingOrder("HALF_TRIM", PRIORITY_HALF_TRIM, "LARGE_S1_HALF_TRIM", t)
        return None

    if (
        config.enable_reclaim_restore
        and state.pos_state == "HALF"
        and state.restores_in_position < config.max_restores_per_position
        and wl_state == 1
        and bool(slv.above_both[t])
        and (t > 0 and bool(slv.above_both[t - 1]))
        and (not s1_hit)
        and bool(slv.is_yang[t])
    ):
        return PendingOrder("RESTORE", PRIORITY_BUY, "RECLAIM_LINES_RESTORE", t)

    return None


def _run_portfolio_engine(
    sleeves: Sequence[SleeveInput],
    calendar: Sequence[str],
    config: PortfolioConfig,
    mode: str,
    horizon_sessions: Optional[int] = None,
    horizon_anchor: str = "entry_bar",
) -> dict[str, Any]:
    if mode == "FIXED_HORIZON" and horizon_anchor not in ("entry_bar", "signal_bar"):
        raise ValueError(f"Invalid horizon_anchor: {horizon_anchor!r}")
    n_days = _validate_sleeves_and_calendar(sleeves, calendar)
    if config.s1_policy not in ("NATIVE", "FULL", "RUNNER", "DEFENSIVE"):
        raise ValueError("Invalid S1 policy")
    if mode == "SWING" and config.s1_policy in ("RUNNER", "DEFENSIVE"):
        for s in sleeves:
            for signal in (s.runner_ok, s.runner_break, s.white_break):
                if signal is None or np.asarray(signal).dtype.kind != "b" or np.shape(signal) != (n_days,):
                    raise ValueError("RUNNER requires three aligned boolean signals")
    fee_rate = float(config.one_way_fee_bps) / 10_000.0
    c0 = float(config.initial_capital_per_sleeve)
    n_sleeves = len(sleeves)
    initial_total_nav = c0 * n_sleeves

    states = [SleeveState(ts_code=s.ts_code, cash=c0) for s in sleeves]
    daily_nav = np.zeros(n_days, dtype=np.float64)
    daily_cash = np.zeros(n_days, dtype=np.float64)
    daily_holdings = np.zeros(n_days, dtype=np.float64)
    daily_gross_exposure = np.zeros(n_days, dtype=np.float64)

    completed_trades: list[dict[str, Any]] = []
    rejected_entries: list[dict[str, Any]] = []
    expired_restores: list[dict[str, Any]] = []
    deferred_sell_events: list[dict[str, Any]] = []

    total_fees_paid = 0.0
    total_traded_notional = 0.0
    filled_initial_entries = 0
    deferred_sell_bars_total = 0

    for t in range(n_days):
        date_str = str(calendar[t])
        nav_t = 0.0
        cash_t = 0.0
        hold_t = 0.0

        for idx, (slv, st) in enumerate(zip(sleeves, states)):
            # 1. Start-of-session T+1 unlock of prior-day buys
            if st.shares_locked_t1 > 0.0:
                st.shares_sellable += st.shares_locked_t1
                st.shares_locked_t1 = 0.0

            halt_t = bool(slv.is_halt[t])
            delist_t = bool(slv.is_delisted[t])

            # 2. Execute pending order at today's regular open
            if st.pending_order is not None:
                po = st.pending_order
                if po.kind in ("ENTRY", "RESTORE"):
                    open_adj_t = float(slv.open_adj[t])
                    blocked_buy = (
                        halt_t
                        or delist_t
                        or (not np.isfinite(open_adj_t))
                        or (open_adj_t <= 0.0)
                        or is_limit_up_open_pure_causal(
                            float(slv.raw_open[t]),
                            float(slv.ref_prev_close[t]),
                            float(slv.lim[t]),
                        )
                    )
                    if blocked_buy:
                        evt = {
                            "ts_code": slv.ts_code,
                            "sig_bar": po.sig_bar,
                            "sig_date": str(calendar[po.sig_bar]),
                            "attempt_bar": t,
                            "attempt_date": date_str,
                            "kind": po.kind,
                            "reason": "HALT_OR_LIMIT_UP_OPEN",
                        }
                        if po.kind == "ENTRY":
                            rejected_entries.append(evt)
                        else:
                            expired_restores.append(evt)
                        st.pending_order = None
                    else:
                        if po.kind == "ENTRY":
                            st.current_cash_at_entry = st.cash
                            st.current_buy_turnover_notional = 0.0
                            st.current_sell_turnover_notional = 0.0
                            st.current_fee_paid = 0.0
                            res = execute_buy_order(st, open_adj_t, fee_rate)
                            if res["filled"]:
                                st.pos_state = "FULL"
                                st.entry_bar = t
                                st.entry_sig_bar = po.sig_bar
                                st.entry_date = date_str
                                st.entry_px = open_adj_t
                                st.entry_type = po.entry_type
                                st.stop_anchor_px = po.stop_anchor_px
                                st.stop_anchor_buf_pct = float(po.stop_anchor_buf_pct)
                                st.exit_route = po.exit_route
                                st.is_small_cap_s1_hard = po.is_small_cap_s1_hard
                                st.profit_pad_latched = False
                                st.profit_pad_latch_bar = -1
                                st.four_brick_armed = False
                                st.four_brick_arm_bar = -1
                                st.be_armed = False
                                st.trims_in_position = 0
                                st.restores_in_position = 0
                                if mode == "FIXED_HORIZON" and horizon_sessions is not None:
                                    anchor_bar = t if horizon_anchor == "entry_bar" else po.sig_bar
                                    st.planned_exit_bar = anchor_bar + int(horizon_sessions)
                                else:
                                    st.planned_exit_bar = -1
                                st.actions = [{
                                    "sig_bar": po.sig_bar,
                                    "exec_bar": t,
                                    "date": date_str,
                                    "action": "ENTRY",
                                    "reason": po.reason,
                                    "px": round(open_adj_t, 6),
                                    "shares": round(res["shares_bought"], 6),
                                    "fee": round(res["fee"], 6),
                                    "pos_state_after": "FULL",
                                }]
                                filled_initial_entries += 1
                                total_fees_paid += res["fee"]
                                total_traded_notional += res["gross"]
                            st.pending_order = None
                        else:
                            # RESTORE (add back to full sleeve using sleeve cash)
                            res = execute_buy_order(st, open_adj_t, fee_rate)
                            if res["filled"]:
                                st.pos_state = "FULL"
                                st.restores_in_position += 1
                                st.actions.append({
                                    "sig_bar": po.sig_bar,
                                    "exec_bar": t,
                                    "date": date_str,
                                    "action": "RESTORE",
                                    "reason": po.reason,
                                    "px": round(open_adj_t, 6),
                                    "shares": round(res["shares_bought"], 6),
                                    "fee": round(res["fee"], 6),
                                    "pos_state_after": "FULL",
                                    "restores_in_position": int(st.restores_in_position),
                                })
                                total_fees_paid += res["fee"]
                                total_traded_notional += res["gross"]
                            st.pending_order = None
                else:
                    # Sell order: FULL_EXIT or HALF_TRIM
                    open_adj_t = float(slv.open_adj[t])
                    blocked_sell = (
                        delist_t
                        or (not np.isfinite(open_adj_t))
                        or (open_adj_t <= 0.0)
                        or is_limit_down_sell_blocked(
                            halt_t,
                            float(slv.raw_open[t]),
                            float(slv.ref_prev_close[t]),
                            float(slv.lim[t]),
                            bool(slv.open_liquidity_proven[t]),
                        )
                    )
                    if blocked_sell:
                        deferred_sell_bars_total += 1
                        deferred_sell_events.append({
                            "ts_code": slv.ts_code,
                            "bar": t,
                            "date": date_str,
                            "kind": po.kind,
                            "reason": po.reason,
                            "halt": halt_t,
                            "delisted": delist_t,
                        })
                    else:
                        total_sh = st.shares_sellable + st.shares_locked_t1
                        if po.kind == "FULL_EXIT":
                            res = execute_sell_order(st, st.shares_sellable, open_adj_t, fee_rate)
                            total_fees_paid += res["fee"]
                            total_traded_notional += res["gross"]
                            st.actions.append({
                                "sig_bar": po.sig_bar,
                                "exec_bar": t,
                                "date": date_str,
                                "action": "FULL_EXIT",
                                "reason": po.reason,
                                "px": round(open_adj_t, 6),
                                "shares": round(res["filled_shares"], 6),
                                "fee": round(res["fee"], 6),
                                "pos_state_after": "FLAT",
                            })
                            net_ret = st.cash / max(st.current_cash_at_entry, 1e-12) - 1.0
                            due = po.sig_bar + 1 if mode == "SWING" else st.planned_exit_bar
                            delay = max(0, t - due) if due >= 0 else 0
                            is_deferred_exit = delay > 0
                            # Halted due dates have no feasible opening quote. Keep that
                            # comparison missing, and disclose signal-close drift separately.
                            px0 = float(slv.close_adj[po.sig_bar])
                            due_px = float(slv.open_adj[due]) if due >= 0 and not slv.is_halt[due] else np.nan
                            drift = (open_adj_t / px0 - 1) if np.isfinite(px0) and px0 > 0 else None
                            slip = (open_adj_t / due_px - 1) if np.isfinite(due_px) and due_px > 0 else None
                            trade_rec = {
                                "ts_code": slv.ts_code,
                                "entry_sig_bar": st.entry_sig_bar,
                                "entry_bar": st.entry_bar,
                                "entry_date": st.entry_date,
                                "exit_sig_bar": po.sig_bar,
                                "exit_bar": t,
                                "exit_date": date_str,
                                "entry_px": round(st.entry_px, 6),
                                "exit_px": round(open_adj_t, 6),
                                "exit_reason": po.reason,
                                "route": st.exit_route if mode == "SWING" else f"H{horizon_sessions}",
                                "net_ret": round(float(net_ret), 8),
                                "fee_paid": round(float(st.current_fee_paid), 6),
                                "profit_pad_latched": bool(st.profit_pad_latched),
                                "profit_pad_latch_bar": int(st.profit_pad_latch_bar),
                                "four_brick_armed": bool(st.four_brick_armed),
                                "four_brick_arm_bar": int(st.four_brick_arm_bar),
                                "trims_in_position": int(st.trims_in_position),
                                "restores_in_position": int(st.restores_in_position),
                                "deferred_exit": is_deferred_exit,
                                "deferred_bars": int(delay),
                                "due_bar": int(due),
                                "signal_close_to_fill_ret": drift,
                                "due_open_to_fill_ret": slip,
                                "deferred_loss_vs_signal": (float(res["filled_shares"]) * max(0., px0-open_adj_t)
                                                            if is_deferred_exit and drift is not None else None),
                                "actions": list(st.actions),
                            }
                            if mode == "FIXED_HORIZON" and horizon_sessions is not None:
                                trade_rec.update({
                                    "horizon_anchor": horizon_anchor,
                                    "horizon_sessions": int(horizon_sessions),
                                    "planned_exit_bar": int(st.planned_exit_bar),
                                    "hold_sessions": int(t - st.entry_bar),
                                })
                            completed_trades.append(trade_rec)
                            st.pos_state = "FLAT"
                            st.entry_bar = -1
                            st.entry_sig_bar = -1
                            st.entry_date = ""
                            st.entry_px = np.nan
                            st.entry_type = ""
                            st.stop_anchor_px = np.nan
                            st.stop_anchor_buf_pct = 0.0
                            st.exit_route = ""
                            st.is_small_cap_s1_hard = False
                            st.profit_pad_latched = False
                            st.profit_pad_latch_bar = -1
                            st.four_brick_armed = False
                            st.four_brick_arm_bar = -1
                            st.be_armed = False
                            st.trims_in_position = 0
                            st.restores_in_position = 0
                            st.planned_exit_bar = -1
                            st.pending_order = None
                            st.actions = []
                        else:
                            # HALF_TRIM
                            desired = 0.5 * total_sh
                            res = execute_sell_order(st, desired, open_adj_t, fee_rate)
                            total_fees_paid += res["fee"]
                            total_traded_notional += res["gross"]
                            st.pos_state = "HALF"
                            st.trims_in_position += 1
                            st.actions.append({
                                "sig_bar": po.sig_bar,
                                "exec_bar": t,
                                "date": date_str,
                                "action": "HALF_TRIM",
                                "reason": po.reason,
                                "px": round(open_adj_t, 6),
                                "shares": round(res["filled_shares"], 6),
                                "fee": round(res["fee"], 6),
                                "pos_state_after": "HALF",
                                "trims_in_position": int(st.trims_in_position),
                            })
                            st.pending_order = None

            # 3. Daily MTM valuation (after open execution)
            st.last_valid_mtm_px = _resolve_mtm_price(slv, t, st.last_valid_mtm_px)
            sh_total = st.shares_sellable + st.shares_locked_t1
            hold_i = sh_total * st.last_valid_mtm_px if sh_total > 0.0 else 0.0
            nav_i = st.cash + hold_i
            cash_t += st.cash
            hold_t += hold_i
            nav_t += nav_i

            # 4. Close-of-day evaluation (skip at final day T-1; NEVER force HORIZON_CLOSE)
            if t < n_days - 1:
                if mode == "SWING" and not halt_t and not delist_t:
                    cand = _evaluate_swing_close_order(slv, st, t, config)
                    _queue_order_with_priority(st, cand)
                elif mode == "FIXED_HORIZON":
                    if st.pos_state == "FLAT":
                        if (not halt_t and not delist_t) and st.pending_order is None and bool(slv.entry_signal[t]):
                            _queue_order_with_priority(
                                st,
                                PendingOrder(
                                    kind="ENTRY",
                                    priority=PRIORITY_BUY,
                                    reason=f"FIXED_H{horizon_sessions}_ENTRY",
                                    sig_bar=t,
                                    entry_type=str(slv.entry_type[t]),
                                    stop_anchor_px=float(slv.stop_anchor_px[t]),
                                    stop_anchor_buf_pct=float(slv.stop_anchor_buf_pct[t]) if np.isfinite(slv.stop_anchor_buf_pct[t]) else 0.0,
                                    exit_route=f"H{horizon_sessions}",
                                    is_small_cap_s1_hard=bool(slv.is_small_cap_s1_hard[t]),
                                ),
                            )
                    else:
                        if st.planned_exit_bar >= 0 and (t + 1) >= st.planned_exit_bar:
                            _queue_order_with_priority(
                                st,
                                PendingOrder(
                                    kind="FULL_EXIT",
                                    priority=PRIORITY_FULL_EXIT,
                                    reason=f"FIXED_H{horizon_sessions}_PLANNED_EXIT",
                                    sig_bar=t,
                                ),
                            )

        daily_nav[t] = nav_t
        daily_cash[t] = cash_t
        daily_holdings[t] = hold_t
        daily_gross_exposure[t] = hold_t / nav_t if nav_t > 0.0 else 0.0

    # End-of-window open/censored position disclosure (zero HORIZON_CLOSE)
    open_positions: list[dict[str, Any]] = []
    censored_positions: list[dict[str, Any]] = []
    end_nav_zero_censored = float(daily_nav[-1])
    last_bar = n_days - 1

    for slv, st in zip(sleeves, states):
        sh_total = st.shares_sellable + st.shares_locked_t1
        if sh_total > 1e-12 or st.pos_state != "FLAT":
            mtm_px = st.last_valid_mtm_px
            pos_val = sh_total * mtm_px
            unreal_ret = (mtm_px / st.entry_px - 1.0) if np.isfinite(st.entry_px) and st.entry_px > 0.0 else np.nan
            if bool(slv.is_delisted[last_bar]):
                status = "DELISTED_CENSORED"
            elif st.pending_order is not None and st.pending_order.kind in ("FULL_EXIT", "HALF_TRIM"):
                status = "HALTED_OR_LOCKED_PENDING_EXIT"
            else:
                status = "OPEN_END_OF_WINDOW"
            rec = {
                "ts_code": slv.ts_code,
                "status": status,
                "pos_state": st.pos_state,
                "entry_bar": int(st.entry_bar),
                "entry_date": st.entry_date,
                "entry_px": round(float(st.entry_px), 6),
                "shares": round(float(sh_total), 6),
                "shares_sellable": round(float(st.shares_sellable), 6),
                "shares_locked_t1": round(float(st.shares_locked_t1), 6),
                "cash": round(float(st.cash), 6),
                "mtm_px": round(float(mtm_px), 6),
                "mtm_value": round(float(pos_val), 6),
                "unrealized_gross_ret": round(float(unreal_ret), 8) if np.isfinite(unreal_ret) else None,
                "profit_pad_latched": bool(st.profit_pad_latched),
                "four_brick_armed": bool(st.four_brick_armed),
                "four_brick_arm_bar": int(st.four_brick_arm_bar),
                "trims_in_position": int(st.trims_in_position),
                "restores_in_position": int(st.restores_in_position),
                "actions": list(st.actions),
                "pending_order_kind": st.pending_order.kind if st.pending_order is not None else None,
                "pending_order_reason": st.pending_order.reason if st.pending_order is not None else None,
            }
            open_positions.append(rec)
            if status != "OPEN_END_OF_WINDOW":
                censored_positions.append(rec)
                end_nav_zero_censored -= pos_val

    prev_nav = np.r_[initial_total_nav, daily_nav[:-1]]
    daily_ret = daily_nav / np.maximum(prev_nav, 1e-12) - 1.0
    cum_peak = np.maximum.accumulate(np.r_[initial_total_nav, daily_nav])[1:]
    drawdown = daily_nav / np.maximum(cum_peak, 1e-12) - 1.0
    max_drawdown = float(np.min(drawdown)) if n_days > 0 else 0.0
    total_nav_ret = float(daily_nav[-1] / initial_total_nav - 1.0)
    censored_zero_ret = float(end_nav_zero_censored / initial_total_nav - 1.0)

    covered_codes = sorted({tr["ts_code"] for tr in completed_trades} | {op["ts_code"] for op in open_positions})

    return {
        "ledger_name": "SWING" if mode == "SWING" else f"H{horizon_sessions}",
        "horizon_close_count": 0,
        "initial_total_nav": float(initial_total_nav),
        "final_nav": float(daily_nav[-1]),
        "total_nav_ret": total_nav_ret,
        "censored_zero_value_nav_ret": censored_zero_ret,
        "mean_daily_ret": float(np.mean(daily_ret)),
        "max_drawdown": max_drawdown,
        "mean_daily_gross_exposure": float(np.mean(daily_gross_exposure)),
        "total_fees_paid": float(total_fees_paid),
        "total_traded_notional": float(total_traded_notional),
        "turnover_ratio": float(total_traded_notional / initial_total_nav),
        "filled_initial_entries": int(filled_initial_entries),
        "completed_trade_count": int(len(completed_trades)),
        "open_position_count": int(len(open_positions)),
        "censored_position_count": int(len(censored_positions)),
        "rejected_entry_count": int(len(rejected_entries)),
        "expired_restore_count": int(len(expired_restores)),
        "deferred_sell_bars_total": int(deferred_sell_bars_total),
        "deferred_exit_count": sum(int(tr["deferred_exit"]) for tr in completed_trades),
        "deferred_bars_total": sum(tr["deferred_bars"] for tr in completed_trades),
        "deferred_loss_vs_signal": sum(tr["deferred_loss_vs_signal"] or 0. for tr in completed_trades),
        "deferred_signal_unknown": sum(tr["deferred_exit"] and tr["signal_close_to_fill_ret"] is None
                                       for tr in completed_trades),
        "deferred_exit_trade_count": int(sum(1 for tr in completed_trades if tr.get("deferred_exit"))),
        "covered_stock_count": int(len(covered_codes)),
        "daily_nav": daily_nav,
        "daily_ret": daily_ret,
        "daily_cash": daily_cash,
        "daily_holdings": daily_holdings,
        "daily_gross_exposure": daily_gross_exposure,
        "completed_trades": completed_trades,
        "open_positions": open_positions,
        "censored_positions": censored_positions,
        "rejected_entries": rejected_entries,
        "expired_restores": expired_restores,
        "deferred_sell_events": deferred_sell_events,
    }


def run_closed_swing_ledger(
    sleeves: Sequence[SleeveInput],
    calendar: Sequence[str],
    config: PortfolioConfig,
) -> dict[str, Any]:
    """Run Closed Swing equal-capital portfolio ledger with Op6/Op7 rules and zero HORIZON_CLOSE."""
    return _run_portfolio_engine(sleeves, calendar, config, mode="SWING", horizon_sessions=None)


def run_fixed_horizon_ledger(
    sleeves: Sequence[SleeveInput],
    calendar: Sequence[str],
    horizon_sessions: int,
    config: PortfolioConfig,
    horizon_anchor: str = "entry_bar",
) -> dict[str, Any]:
    """Run fixed-horizon (T+2, T+5, H20) shadow ledger on master market sessions."""
    if horizon_anchor not in ("entry_bar", "signal_bar"):
        raise ValueError(f"Invalid horizon_anchor: {horizon_anchor!r}")
    min_h = 1 if horizon_anchor == "entry_bar" else 2
    if horizon_sessions < min_h:
        raise ValueError(f"horizon_sessions must be >= {min_h} for anchor={horizon_anchor}, got {horizon_sessions}")
    return _run_portfolio_engine(
        sleeves,
        calendar,
        config,
        mode="FIXED_HORIZON",
        horizon_sessions=int(horizon_sessions),
        horizon_anchor=horizon_anchor,
    )


def run_four_shadow_ledgers(
    sleeves: Sequence[SleeveInput],
    calendar: Sequence[str],
    config: PortfolioConfig,
    stress_one_way_fee_bps: float = 50.0,
    horizon_anchor: str = "entry_bar",
) -> dict[str, Any]:
    """Run T+2, T+5, H20, and Closed Swing shadow ledgers plus optional 100bp round-trip stress."""
    stress_cfg = PortfolioConfig(
        initial_capital_per_sleeve=config.initial_capital_per_sleeve,
        one_way_fee_bps=float(stress_one_way_fee_bps),
        max_half_trims_per_position=config.max_half_trims_per_position,
        max_restores_per_position=config.max_restores_per_position,
        enable_reclaim_restore=config.enable_reclaim_restore,
        s1_bypass_fangmaifei=config.s1_bypass_fangmaifei,
        allow_fangmaifei_exempt_soft_s1=config.allow_fangmaifei_exempt_soft_s1,
        fangmaifei_hold_min=config.fangmaifei_hold_min,
        enforce_small_cap_s1_full_exit=config.enforce_small_cap_s1_full_exit,
        close_below_yl_exit=config.close_below_yl_exit,
        lock_signal_day_stop_buffer=config.lock_signal_day_stop_buffer,
        use_three_quarter_yin_veto=config.use_three_quarter_yin_veto,
        yin_veto_ratio=config.yin_veto_ratio,
    )
    return {
        "T2": run_fixed_horizon_ledger(sleeves, calendar, 2, config, horizon_anchor=horizon_anchor),
        "T5": run_fixed_horizon_ledger(sleeves, calendar, 5, config, horizon_anchor=horizon_anchor),
        "H20": run_fixed_horizon_ledger(sleeves, calendar, 20, config, horizon_anchor=horizon_anchor),
        "SWING": run_closed_swing_ledger(sleeves, calendar, config),
        "STRESS_100BP": {
            "T2": run_fixed_horizon_ledger(sleeves, calendar, 2, stress_cfg, horizon_anchor=horizon_anchor),
            "SWING": run_closed_swing_ledger(sleeves, calendar, stress_cfg),
        },
    }


def _cycle_decomposition_counts(perm: np.ndarray) -> tuple[int, int]:
    """Return (n_cycles, min_cycle_len) for a permutation of 0..m-1."""
    m = len(perm)
    seen = np.zeros(m, dtype=bool)
    n_cycles = 0
    min_len = m
    for i in range(m):
        if not seen[i]:
            n_cycles += 1
            cur = i
            clen = 0
            while not seen[cur]:
                seen[cur] = True
                cur = int(perm[cur])
                clen += 1
            min_len = min(min_len, clen)
    return n_cycles, min_len


def _sample_symmetric_group_replicates(
    strata_codes: list[list[str]],
    n_elig: int,
    date_int: int,
    n_replicates: int,
    base_seed: int,
) -> tuple[dict[int, dict[str, str]], dict[int, str], list[int], int]:
    """Uniformly sample permutations over direct product of full symmetric groups S_m."""
    replicates: dict[int, dict[str, str]] = {}
    map_hashes: dict[int, str] = {}
    multi_cycle_reps = 0
    fixed_points_per_rep: list[int] = []

    for rep in range(1, int(n_replicates) + 1):
        rng = np.random.default_rng(
            np.random.SeedSequence([int(base_seed), int(rep), date_int])
        )
        mapping: dict[str, str] = {}
        rep_has_multicycle = False
        rep_fixed = 0
        for grp_codes in strata_codes:
            m = len(grp_codes)
            perm = rng.permutation(m)
            rep_fixed += int(np.sum(perm == np.arange(m)))
            n_cycles, _ = _cycle_decomposition_counts(perm)
            if n_cycles >= 2:
                rep_has_multicycle = True
            for rec_i, don_i in enumerate(perm):
                mapping[grp_codes[rec_i]] = grp_codes[int(don_i)]

        if rep_has_multicycle:
            multi_cycle_reps += 1
        fixed_points_per_rep.append(rep_fixed)
        assert len(mapping) == n_elig
        assert set(mapping.keys()) == set(mapping.values())

        canon_bytes = json.dumps(mapping, sort_keys=True, separators=(",", ":")).encode("utf-8")
        replicates[rep] = mapping
        map_hashes[rep] = hashlib.sha256(canon_bytes).hexdigest()

    return replicates, map_hashes, fixed_points_per_rep, multi_cycle_reps


def generate_stratified_symmetric_permutations(
    eligible_codes: Sequence[str],
    vol_metrics: Sequence[float],
    snapshot_date_yyyymmdd: str,
    n_replicates: int = 199,
    base_seed: int = 23031,
) -> dict[str, Any]:
    """QGQM-KB-STAT-01 / Contract V2: Uniform sampling over direct product of full symmetric groups S_m.

    Stratum count: G = min(3, max(1, N_eligible // 8)).
    Natural fixed points & identity mappings are preserved (zero derangement rejection).
    """
    if len(eligible_codes) != len(vol_metrics):
        raise ValueError("eligible_codes and vol_metrics must have identical length")
    if not str(snapshot_date_yyyymmdd).isdigit() or len(str(snapshot_date_yyyymmdd)) != 8:
        raise ValueError(f"snapshot_date_yyyymmdd must be YYYYMMDD, got {snapshot_date_yyyymmdd!r}")

    n_elig = len(eligible_codes)
    if n_elig == 0:
        return {
            "neutral_fallback": True,
            "no_d_opportunity": True,
            "low_support": True,
            "n_eligible": 0,
            "n_strata": 0,
            "strata_sizes": [],
            "strata": [],
            "replicates": {},
            "map_hashes": {},
            "integrity": {
                "natural_fixed_points_total": 0,
                "natural_fixed_points_per_rep": [],
                "n_replicates": int(n_replicates),
                "multi_cycle_replicate_count": 0,
                "max_within_stratum_vol_gap": 0.0,
            },
        }

    pairs = sorted(
        [(float(v), str(c)) for c, v in zip(eligible_codes, vol_metrics)],
        key=lambda x: (x[0], x[1]),
    )
    if len({c for _, c in pairs}) != n_elig:
        raise ValueError("Duplicate ts_code in eligible_codes")

    low_support = n_elig < 8
    g_strata = min(3, max(1, n_elig // 8))
    idx_groups = np.array_split(np.arange(n_elig), g_strata)
    strata_codes = [[pairs[i][1] for i in grp] for grp in idx_groups]
    strata_vols = [[pairs[i][0] for i in grp] for grp in idx_groups]
    max_vol_gap = max(max(vs) - min(vs) for vs in strata_vols)

    replicates, map_hashes, fixed_points_per_rep, multi_cycle_reps = _sample_symmetric_group_replicates(
        strata_codes=strata_codes,
        n_elig=n_elig,
        date_int=int(snapshot_date_yyyymmdd),
        n_replicates=int(n_replicates),
        base_seed=int(base_seed),
    )

    return {
        "neutral_fallback": False,
        "no_d_opportunity": False,
        "low_support": bool(low_support),
        "n_eligible": int(n_elig),
        "n_strata": int(g_strata),
        "strata_sizes": [len(s) for s in strata_codes],
        "strata": strata_codes,
        "replicates": replicates,
        "map_hashes": map_hashes,
        "integrity": {
            "base_seed": int(base_seed),
            "natural_fixed_points_total": int(sum(fixed_points_per_rep)),
            "natural_fixed_points_per_rep": fixed_points_per_rep,
            "n_replicates": int(n_replicates),
            "multi_cycle_replicate_count": int(multi_cycle_reps),
            "max_within_stratum_vol_gap": float(max_vol_gap),
        },
    }


def generate_bistratified_symmetric_permutations(
    codes: Sequence[str],
    vol_metric: Sequence[float],
    size_metric: Sequence[float],
    snap_yyyymmdd: str,
    n_reps: int = 199,
    base_seed: int = 23031,
    n_vol_strata: Optional[int] = None,
    n_size_strata: int = 2,
) -> dict[str, Any]:
    """V2.2 Patch C: Bi-stratified (Vol 2~3 x Size 2) uniform sampling over direct product S_m."""
    if len(codes) != len(vol_metric) or len(codes) != len(size_metric):
        raise ValueError("codes, vol_metric, and size_metric must have identical length")
    if not str(snap_yyyymmdd).isdigit() or len(str(snap_yyyymmdd)) != 8:
        raise ValueError(f"snap_yyyymmdd must be YYYYMMDD, got {snap_yyyymmdd!r}")

    n_elig = len(codes)
    if n_elig == 0:
        return {
            "neutral_fallback": True,
            "no_d_opportunity": True,
            "low_support": True,
            "n_eligible": 0,
            "vol_strata_count": 0,
            "n_strata": 0,
            "strata_sizes": [],
            "strata": [],
            "strata_labels": [],
            "replicates": {},
            "map_hashes": {},
            "integrity": {
                "base_seed": int(base_seed),
                "natural_fixed_points_total": 0,
                "natural_fixed_points_per_rep": [],
                "n_replicates": int(n_reps),
                "multi_cycle_replicate_count": 0,
                "max_within_stratum_vol_gap": 0.0,
                "max_within_stratum_size_gap": 0.0,
            },
        }

    records = [
        (float(v), float(s), str(c))
        for c, v, s in zip(codes, vol_metric, size_metric)
    ]
    if len({r[2] for r in records}) != n_elig:
        raise ValueError("Duplicate ts_code in codes")
    if any((not np.isfinite(r[0])) or (not np.isfinite(r[1])) for r in records):
        raise ValueError("vol_metric and size_metric must be finite")

    # Stage 1: Stratify by volatility (default 2~3 strata depending on support)
    records_vol = sorted(records, key=lambda r: (r[0], r[2]))
    if n_vol_strata is not None:
        g_vol = max(1, min(int(n_vol_strata), n_elig))
    elif n_elig >= 36:
        g_vol = 3
    elif n_elig >= 12:
        g_vol = 2
    else:
        g_vol = 1

    vol_groups = np.array_split(np.arange(n_elig), g_vol)
    strata_codes: list[list[str]] = []
    strata_labels: list[str] = []
    strata_vols: list[list[float]] = []
    strata_sizes_val: list[list[float]] = []

    # Stage 2: Within each volatility stratum, stratify by size/amount (typically 2 sub-strata)
    for v_idx, v_arr in enumerate(vol_groups):
        v_recs = sorted([records_vol[int(i)] for i in v_arr], key=lambda r: (r[1], r[2]))
        g_size = max(1, min(int(n_size_strata), max(1, len(v_recs) // 3)))
        s_groups = np.array_split(np.arange(len(v_recs)), g_size)
        for s_idx, s_arr in enumerate(s_groups):
            cell = [v_recs[int(j)] for j in s_arr]
            strata_codes.append([r[2] for r in cell])
            strata_vols.append([r[0] for r in cell])
            strata_sizes_val.append([r[1] for r in cell])
            strata_labels.append(f"V{v_idx}_S{s_idx}")

    max_vol_gap = max(max(vs) - min(vs) for vs in strata_vols)
    max_size_gap = max(max(ss) - min(ss) for ss in strata_sizes_val)
    low_support = min(len(sc) for sc in strata_codes) < 4

    replicates, map_hashes, fixed_points_per_rep, multi_cycle_reps = _sample_symmetric_group_replicates(
        strata_codes=strata_codes,
        n_elig=n_elig,
        date_int=int(snap_yyyymmdd),
        n_replicates=int(n_reps),
        base_seed=int(base_seed),
    )

    return {
        "neutral_fallback": False,
        "no_d_opportunity": False,
        "low_support": bool(low_support),
        "n_eligible": int(n_elig),
        "vol_strata_count": int(g_vol),
        "n_strata": int(len(strata_codes)),
        "strata_sizes": [len(s) for s in strata_codes],
        "strata": strata_codes,
        "strata_labels": strata_labels,
        "replicates": replicates,
        "map_hashes": map_hashes,
        "integrity": {
            "base_seed": int(base_seed),
            "natural_fixed_points_total": int(sum(fixed_points_per_rep)),
            "natural_fixed_points_per_rep": fixed_points_per_rep,
            "n_replicates": int(n_reps),
            "multi_cycle_replicate_count": int(multi_cycle_reps),
            "max_within_stratum_vol_gap": float(max_vol_gap),
            "max_within_stratum_size_gap": float(max_size_gap),
        },
    }


def _block_means_truncated(flat: np.ndarray, b: int, n_blocks: int) -> np.ndarray:
    """Compute block means strictly on length-n truncated vector `flat` (Patch B alignment)."""
    if n_blocks <= 1:
        return np.array([float(np.mean(flat))], dtype=np.float64)
    n = len(flat)
    full_n = n_blocks - 1
    head_len = full_n * b
    if n - head_len == b:
        return np.mean(flat.reshape(n_blocks, b), axis=1)
    out = np.empty(n_blocks, dtype=np.float64)
    out[:full_n] = np.mean(flat[:head_len].reshape(full_n, b), axis=1)
    out[-1] = float(np.mean(flat[head_len:]))
    return out


def paired_circular_block_bootstrap(
    diff_daily: np.ndarray,
    block_len: int = 20,
    n_resamples: int = 9999,
    seed: int = 220304,
) -> dict[str, Any]:
    """One-sided centered circular block bootstrap (Basic pivotal 95% CI + Studentized p-value)."""
    arr = np.asarray(diff_daily, dtype=np.float64)
    n = len(arr)
    if n == 0:
        raise ValueError("diff_daily must be non-empty")
    b = max(1, min(int(block_len), n))
    obs_mean = float(np.mean(arr))
    centered = arr - obs_mean

    n_blocks = int(np.ceil(n / b))
    # Observed block SE for studentized statistic (aligned on length-n series)
    if n_blocks >= 2:
        obs_bmeans = _block_means_truncated(arr, b, n_blocks)
        se_obs = float(np.std(obs_bmeans, ddof=1) / np.sqrt(len(obs_bmeans)))
    else:
        se_obs = float(np.std(arr, ddof=1) / np.sqrt(n)) if n > 1 else 0.0
    se_floor = max(0.05 * se_obs, 1e-12)
    t_obs = 0.0 if obs_mean == 0.0 else float(obs_mean / max(se_obs, se_floor))

    rng = np.random.default_rng(int(seed))
    offsets = np.arange(b)[None, :]
    boot_means = np.empty(int(n_resamples), dtype=np.float64)
    boot_se = np.empty(int(n_resamples), dtype=np.float64)

    for r in range(int(n_resamples)):
        starts = rng.integers(0, n, size=n_blocks)
        mat = centered[(starts[:, None] + offsets) % n]
        flat = mat.ravel()[:n]
        boot_means[r] = float(np.mean(flat))
        if n_blocks >= 2:
            bmeans = _block_means_truncated(flat, b, n_blocks)
            boot_se[r] = float(np.std(bmeans, ddof=1) / np.sqrt(n_blocks))
        else:
            boot_se[r] = float(np.std(flat, ddof=1) / np.sqrt(n)) if n > 1 else 0.0

    p_one_sided = float((1 + np.sum(boot_means >= obs_mean)) / (int(n_resamples) + 1))
    t_boot = boot_means / np.maximum(boot_se, se_floor)
    p_studentized = float((1 + np.sum(t_boot >= t_obs)) / (int(n_resamples) + 1))
    q_hi, q_lo = np.quantile(boot_means, [0.975, 0.025]).tolist()
    ci_low = float(obs_mean - q_hi)
    ci_high = float(obs_mean - q_lo)
    return {
        "observed_mean": obs_mean,
        "p_one_sided": p_one_sided,
        "p_studentized_one_sided": p_studentized,
        "t_obs": t_obs,
        "se_obs": se_obs,
        "se_floor": float(se_floor),
        "ci_95": [ci_low, ci_high],
        "block_len": int(b),
        "n_resamples": int(n_resamples),
    }


def evaluate_participation_and_power_gate(
    ledger_result: dict[str, Any],
    sleeves: Sequence[SleeveInput],
    warmup_sessions: int = 120,
    min_completed_trades: int = 60,
    min_covered_stocks: int = 20,
    min_mean_exposure: float = 0.10,
    b1_reference: Optional[dict[str, Any]] = None,
    pre_window_active_sessions: Optional[Any] = None,
) -> dict[str, Any]:
    """Compute effective stock-years (post-halt & post-remaining-warmup) and hard power floors."""
    if pre_window_active_sessions is not None and not isinstance(pre_window_active_sessions, dict):
        if len(pre_window_active_sessions) != len(sleeves):
            raise ValueError("pre_window_active_sessions sequence length must match sleeves")

    tradable_days_post_warmup = 0
    for idx, slv in enumerate(sleeves):
        active = (~np.asarray(slv.is_halt, dtype=bool)) & (~np.asarray(slv.is_delisted, dtype=bool))
        n_active = int(np.sum(active))
        if isinstance(pre_window_active_sessions, dict):
            pre_active = int(pre_window_active_sessions.get(slv.ts_code, getattr(slv, "pre_window_active_sessions", 0)))
        elif pre_window_active_sessions is not None:
            pre_active = int(pre_window_active_sessions[idx])
        else:
            pre_active = int(getattr(slv, "pre_window_active_sessions", 0))
        rem_warmup = max(0, int(warmup_sessions) - max(0, pre_active))
        tradable_days_post_warmup += max(0, n_active - rem_warmup)
    effective_stock_years = float(tradable_days_post_warmup / 242.0)

    n_completed = int(ledger_result["completed_trade_count"])
    n_covered = int(ledger_result["covered_stock_count"])
    mean_exp = float(ledger_result["mean_daily_gross_exposure"])
    n_entries = int(ledger_result["filled_initial_entries"])

    checks = {
        "completed_trades_ge_floor": n_completed >= int(min_completed_trades),
        "covered_stocks_ge_floor": n_covered >= int(min_covered_stocks),
        "mean_exposure_gt_floor": mean_exp > float(min_mean_exposure),
    }
    if b1_reference is not None:
        b1_exp = float(b1_reference["mean_daily_gross_exposure"])
        b1_ent = int(b1_reference["filled_initial_entries"])
        checks["exposure_ge_80pct_b1"] = (b1_exp > 0.0) and (mean_exp >= 0.80 * b1_exp)
        checks["entries_ge_80pct_b1"] = (b1_ent > 0) and (n_entries >= 0.80 * b1_ent)

    return {
        "pass": bool(all(checks.values())),
        "effective_stock_years": effective_stock_years,
        "tradable_days_post_warmup": int(tradable_days_post_warmup),
        "completed_trade_count": n_completed,
        "covered_stock_count": n_covered,
        "mean_daily_gross_exposure": mean_exp,
        "filled_initial_entries": n_entries,
        "floors": {
            "min_completed_trades": int(min_completed_trades),
            "min_covered_stocks": int(min_covered_stocks),
            "min_mean_exposure": float(min_mean_exposure),
            "warmup_sessions_per_stock": int(warmup_sessions),
        },
        "checks": checks,
    }


def holm_stepdown(p_values: Sequence[float], alpha: float = 0.05) -> dict[str, Any]:
    """Holm step-down multiplicity correction preserving original index order."""
    m = len(p_values)
    if m == 0:
        raise ValueError("p_values must be non-empty")
    indexed = sorted(enumerate(float(p) for p in p_values), key=lambda x: x[1])
    adj = [0.0] * m
    rejected = [False] * m
    running_max = 0.0
    stopped = False
    for rank, (orig_idx, pval) in enumerate(indexed):
        factor = m - rank
        running_max = max(running_max, min(1.0, pval * factor))
        adj[orig_idx] = running_max
        if not stopped and pval <= alpha / factor:
            rejected[orig_idx] = True
        else:
            stopped = True
    return {
        "alpha": float(alpha),
        "raw_p": [float(p) for p in p_values],
        "adjusted_p": adj,
        "rejected": rejected,
        "all_rejected": bool(all(rejected)),
    }
