"""
QGQM-187 Step 4: Four-Arm Orthogonal Ablation (B0/B1/B2/B3), Layer 1+2 Evaluation,
Aligned Same-Denominator Counterfactuals, Fixed-Seed 1000x Block Bootstrap, and
Dual 199x Permutations (Unstratified Same-Day + Liquidity-Bucket Stratified).
FIT_ON_RETURNS=0 | N=5 slots | max 20%/slot | 30bp/side (60bp RT) | 0% cash | d+10 cooldown (exc. 1K hard stop).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time

import numpy as np
import pandas as pd

BJT = timezone(timedelta(hours=8))

from q187_paths import D179_DIR
from q187_paths import D180_DIR
from q187_paths import D183_DIR
from q187_paths import D184_DIR
from q187_paths import D185_DIR
from q187_paths import OUT_DIR, BASE

for _p in (str(OUT_DIR), str(D185_DIR), str(D184_DIR), str(D183_DIR), str(D180_DIR), str(D179_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import q179_engine as eng179  # noqa: E402
import q184_engine as eng184  # noqa: E402
import q185_engine as eng185  # noqa: E402
import q187_adj as adj186  # noqa: E402
import q187_distill as dist186  # noqa: E402
import q187_guard  # noqa: E402
import q187_temperament as temp186  # noqa: E402

COST_ONE_SIDE = eng179.COST_ONE_SIDE  # 30bp/side = 60bp RT
N_TRIALS_CUM = 42  # 38 prior + 4 arms (B0, B1, B2, B3)
N_PERM = 199
PERM_SEED_UNSTRAT = 186100
PERM_SEED_STRAT = 186500
PERM_SEED_UMKT = 186700
BOOT_REPS = 1000
BOOT_BLOCK = 10
BOOT_SEEDS = {
    "CLEAN10Y_20170103_20261030": 186901,
    "IS_2017_2022": 186902,
    "VAL_2023": 186903,
    "OOS_2024_2026": 186904,
}

EXAM_WINDOWS = [
    ("CLEAN10Y_20170103_20261030", "20170103", "20261030"),
    ("IS_2017_2022", "20170103", "20221230"),
    ("VAL_2023", "20230103", "20231229"),
    ("OOS_2024_2026", "20240102", "20261030"),
    ("OOS_2024_2026_1216", "20240102", "20261216"),
]


class FastLookup186:
    """Integer-indexed O(1) lookup over distilled intraday summary rows."""

    def __init__(self, df_sum: pd.DataFrame):
        cols = list(df_sum.columns)
        self.idx = {c: i for i, c in enumerate(cols)}
        self.map: dict[tuple[int, int], tuple] = {}
        ci_i = self.idx["ci"]
        di_i = self.idx["di"]
        for row in df_sum.itertuples(index=False, name=None):
            self.map[(int(row[ci_i]), int(row[di_i]))] = row
        for c in cols:
            setattr(self, f"c_{c}", self.idx[c])

    def get(self, ci: int, di: int) -> tuple | None:
        return self.map.get((ci, di))


def is_tail_sneak_186(ilook: FastLookup186, ci: int, kk_idx: int) -> bool:
    """Frozen Key-K tail-sneak rule (fail-closed if Key-K minute bar missing): 14:30-15:00 vol share >= 0.45 AND daily high occurs after 14:30."""
    if kk_idx < 0:
        return True
    r_kk = ilook.get(ci, kk_idx)
    if r_kk is None:
        return True
    tvs = float(r_kk[ilook.c_tail_vol_share_1430])
    hi_aft = bool(r_kk[ilook.c_is_high_after_1430])
    if not np.isfinite(tvs):
        return True
    return bool((tvs >= 0.45) and hi_aft)


def build_cands_185_ref(bundle: dict, pools: dict) -> dict[int, list[dict]]:
    """Build exact B0_REF_185_A0 candidate lists matching QGQM-185 A0_UNIFORM_P3_FIXED."""
    mats = bundle["mats183"]
    d183 = bundle["d183"]
    dates = mats["dates"]
    codes = mats["codes"]
    r1 = mats["r1_mkt_pct"]
    ws = d183["weather_state"]
    i0 = int(np.searchsorted(dates, "20170103"))
    out: dict[int, list[dict]] = {}
    for t in range(i0, len(dates)):
        st = int(ws[t])
        if st in (0, 3):
            out[t] = []
            continue
        m_t = pools["pool_185_clean"][t]
        if st == 1:
            m_t = m_t & np.isfinite(r1[t]) & (r1[t] >= 0.80)
        idx = np.where(m_t)[0]
        if not len(idx):
            out[t] = []
            continue
        rk = r1[t, idx]
        ord_idx = idx[np.lexsort((codes[idx], -rk))]
        out[t] = [
            {
                "i": int(ci),
                "sig_idx": int(t),
                "kk_idx": int(d183["keyk_idx"][t, ci]),
                "score": float(r1[t, ci]),
                "code": str(codes[ci]),
                "prototype": "UNIFORM_B0",
                "persona_conf": "UNIFORM_B0",
                "giveback_eb": 0.02,
                "mu_giveback": 0.02,
                "n_events": 10,
            }
            for ci in ord_idx
        ]
    return out


def _ge_signal_price(x, y, shift, percent=100):
    """Compare 100*(x-B) >= percent*(y-B) before any price rounding.

    A positive common scale cancels. Account only for binary64 representation
    and arithmetic uncertainty in the observed inputs, including cancellation
    against B. An interval crossing zero is an equality for this inclusive
    predicate. No market-price tick or fitted tolerance is added.
    """
    import math
    if not all(map(math.isfinite,(x,y,shift))):
        return False
    a,b,c=100.0*x,percent*y,(percent-100)*shift
    residual=math.fsum((a,-b,c))
    uncertainty=math.fsum((100*math.ulp(x),percent*math.ulp(y),
                           abs(percent-100)*math.ulp(shift),math.ulp(a),math.ulp(b),math.ulp(c)))
    return residual>=-uncertainty


def build_cands_186(
    feat_186: dict,
    pools: dict,
    temp_eng: temp186.AllMarketTemperamentEngine,
    ledger: adj186.AdjLedger | None = None,
    pool_key: str = "pool_186_clean",
    start_date: str = "20170103",
) -> dict[int, list[dict]]:
    """Build daily candidate lists with strictly causal <= d-2 temperament and as-of-t raw signals."""
    mats = feat_186["raw_mats"]
    dates = feat_186["dates_s"]
    codes = feat_186["codes_s"]
    if ledger is None:
        ledger = adj186.AdjLedger(panel_asof_int=int(dates[-1]))
    r1 = feat_186["r1_mkt_pct_raw"]
    wl = mats["zge_white_line"]
    cl = mats["close"]
    lo = mats["low"]
    vol = mats["volume"]
    j_m = mats["J"]
    pool_m = pools[pool_key]

    i0 = int(np.searchsorted(dates, start_date))
    out: dict[int, list[dict]] = {}
    for t in range(i0, len(dates)):
        if not bool(pools["no_melt"][t]):
            out[t] = []
            continue
        idx = np.where(pool_m[t])[0]
        if not len(idx):
            out[t] = []
            continue
        dt_t_int = int(dates[t])
        rk = r1[t, idx]
        ord_idx = idx[np.lexsort((codes[idx], -rk))]
        cands_t = []
        for ci_np in ord_idx:
            ci = int(ci_np)
            kk = int(pools["keyk_idx_186"][t, ci])
            tp = temp_eng.get_temperament(ci, int(t), int(t) + 1)
            A_t, B_t, _ = ledger.qfq_forward_params(str(codes[ci]), dt_t_int)
            if not (np.isfinite(A_t) and A_t>0 and np.isfinite(B_t)):
                raise ValueError("Invalid signal-day conversion")
            w_t,c_t,l_t=map(float,(wl[t,ci],cl[t,ci],lo[t,ci]))
            kk_lo_at_t=float(lo[kk,ci]) if kk>=0 else np.nan
            j_t = float(j_m[t, ci])
            kk_vol = float(vol[kk, ci]) if kk >= 0 else np.nan
            v_t = float(vol[t, ci])
            near_wl = bool(
                np.isfinite(w_t) and w_t > B_t and (
                    (np.isfinite(c_t) and _ge_signal_price(c_t,w_t,B_t,99))
                    or (np.isfinite(l_t) and _ge_signal_price(l_t,w_t,B_t,98))
                )
            )
            pre_deep_wash = bool(
                (np.isfinite(j_t) and j_t <= 25.0)
                or (
                    np.isfinite(w_t) and np.isfinite(l_t) and (not _ge_signal_price(l_t,w_t,B_t))
                    and np.isfinite(kk_lo_at_t) and np.isfinite(c_t) and _ge_signal_price(c_t,kk_lo_at_t,B_t)
                    and np.isfinite(kk_vol) and kk_vol > 0.0 and np.isfinite(v_t) and (v_t <= 0.70 * kk_vol)
                )
            )
            cands_t.append({
                "i": ci,
                "sig_idx": int(t),
                "kk_idx": kk,
                "score": float(r1[t, ci]),
                "code": str(codes[ci]),
                "temperament": tp["temperament"],
                "temperament_score": float(tp["temperament_score"]),
                "liq_bucket": tp["liq_bucket"],
                "liq_bucket_id": int(tp["liq_bucket_id"]),
                "p_fierce_eb": float(tp["p_fierce_eb"]),
                "p_smooth_eb": float(tp["p_smooth_eb"]),
                "n_pb_events": int(tp["n_pb_events"]),
                "near_wl": near_wl,
                "pre_deep_wash": pre_deep_wash,
            })
        out[t] = cands_t
    return out


def permute_cands_same_day_186(
    cands_by_t: dict[int, list[dict]],
    seed: int,
    stratified_liq: bool = False,
) -> dict[int, list[dict]]:
    """
    Permute ONLY temperament identity fields across candidates on the same day t:
      - stratified_liq=False: global same-day permutation across all candidates on day t.
      - stratified_liq=True: strictly within each (day t, liq_bucket_id) stratum.
    Preserves exact daily candidate stocks, signal scores, pre_deep_wash/near_wl stock traits, and daily marginals.
    """
    rng = np.random.default_rng(seed)
    out: dict[int, list[dict]] = {}
    keys_copy = ("temperament", "temperament_score", "p_fierce_eb", "p_smooth_eb", "n_pb_events")
    for t, cands in cands_by_t.items():
        n = len(cands)
        if n < 2:
            out[t] = cands
            continue
        new_cands = [dict(c) for c in cands]
        if not stratified_liq:
            perm = rng.permutation(n)
            for idx in range(n):
                donor = cands[int(perm[idx])]
                for k in keys_copy:
                    new_cands[idx][k] = donor[k]
        else:
            by_bkt: dict[int, list[int]] = {}
            for idx, c in enumerate(cands):
                by_bkt.setdefault(int(c["liq_bucket_id"]), []).append(idx)
            for idxs in by_bkt.values():
                if len(idxs) < 2:
                    continue
                perm = rng.permutation(len(idxs))
                for pos_i, orig_i in enumerate(idxs):
                    donor = cands[idxs[int(perm[pos_i])]]
                    for k in keys_copy:
                        new_cands[orig_i][k] = donor[k]
        out[t] = new_cands
    return out


def permute_cands_umkt_donors_186(
    cands_by_t: dict[int, list[dict]],
    temp_eng: temp186.AllMarketTemperamentEngine,
    seed: int,
) -> dict[int, list[dict]]:
    """
    All-market U_mkt liquidity-bucket donor permutation on every signal day t
    (including n == 1 candidate days!): replaces each candidate's temperament with
    a causal <= d-2 temperament drawn uniformly from U_mkt stocks in the same liquidity bucket on day t.
    """
    rng = np.random.default_rng(seed)
    out: dict[int, list[dict]] = {}
    for t, cands in cands_by_t.items():
        if not cands:
            out[t] = cands
            continue
        new_cands = [dict(c) for c in cands]
        by_bkt: dict[int, list[int]] = {}
        for pos_i, c in enumerate(cands):
            by_bkt.setdefault(int(c["liq_bucket_id"]), []).append(pos_i)
        for bkt_id, pos_list in by_bkt.items():
            donors = temp_eng.get_umkt_bkt_donors(int(t), int(bkt_id))
            if len(donors) < len(pos_list):
                raise ValueError(
                    f"Insufficient U_mkt donor pool on sig_di={t}, bkt={bkt_id}: "
                    f"donors={len(donors)} < needed={len(pos_list)}"
                )
            picked = rng.choice(donors, size=len(pos_list), replace=False)
            is_f, t_sc, p_fi, p_sm, n_pb = temp_eng.batch_temperaments(picked, int(t), int(t) + 1, int(bkt_id))
            for k_j, pos_i in enumerate(pos_list):
                nc = new_cands[pos_i]
                nc["temperament"] = "FIERCE_SHAKEOUT" if bool(is_f[k_j]) else "SMOOTH_TREND"
                nc["temperament_score"] = float(t_sc[k_j])
                nc["p_fierce_eb"] = float(p_fi[k_j])
                nc["p_smooth_eb"] = float(p_sm[k_j])
                nc["n_pb_events"] = int(n_pb[k_j])
        out[t] = new_cands
    return out


def step_exit_zhang_186(
    pos: dict,
    bar_k: dict,
    s1_safe_score: int,
    use_temperament_exit: bool,
) -> tuple[str | None, str]:
    """
    Bleed-free Zhang Ge EOD exit state machine (NO 5d stale stop, NO 09:37 cut):
      1. Hard 1-K structure floor
      2. Yellow-line stop
      3. Strict Dual-Anchor profit arming: BOTH (close > keyk_high) AND (close > entry + 1.0 * ATR14)
      4. MA20-based true S1 climax exit / safe half-trim
      5. Post-arming trailing take-profit:
           - 4BRICK_FLIP_GREEN
           - SMOOTH_TREND / uniform: BREAK_WHITE_1D (1d close < white_line)
           - FIERCE_SHAKEOUT (when use_temperament_exit): BREAK_WHITE_2D_FIERCE (2 consecutive closes < white_line)
      6. MAX_HOLD_20D cap
    """
    c = float(bar_k["close"])
    wl = float(bar_k["white_line"])
    yl = float(bar_k["yellow_line"])
    s1 = int(bar_k["s1"])
    brick_red = int(bar_k["brick_red"])

    if c < pos["stop_1k"]:
        return ("FULL_NEXT_OPEN", "STOP_1K_HARD")

    if np.isfinite(yl) and (c < 0.99 * yl):
        return ("FULL_NEXT_OPEN", "STOP_YELLOW_ARMED")

    atr_ok = np.isfinite(pos["atr14_sig"]) and (pos["atr14_sig"] > 0.0)
    hit_2a = np.isfinite(pos["keyk_high"]) and (c > pos["keyk_high"])
    hit_2b = atr_ok and (c > pos["entry"] + 1.0 * pos["atr14_sig"])
    if hit_2a and hit_2b:
        pos["profit_armed"] = True

    if (not pos["trimmed"]) and (s1 == 1) and pos["profit_armed"]:
        if s1_safe_score >= 4 and np.isfinite(wl) and np.isfinite(yl) and (c >= wl) and (wl > yl):
            pos["trimmed"] = True
            return ("HALF_NEXT_OPEN", "S1_RUNNER_TRIM")
        return ("FULL_NEXT_OPEN", "S1_FULL_EXIT")

    pos["consec_below_wl"] = (pos["consec_below_wl"] + 1) if (np.isfinite(wl) and c < wl) else 0
    if pos["trimmed"]:
        req_wl = 2 if (use_temperament_exit and pos["temperament"] == "FIERCE_SHAKEOUT") else 1
        if pos["consec_below_wl"] >= req_wl:
            return ("FULL_NEXT_OPEN", "RUNNER_BREAK_WHITE")

    if pos["profit_armed"]:
        if use_temperament_exit and pos["temperament"] == "FIERCE_SHAKEOUT":
            if pos["consec_below_wl"] >= 2:
                return ("FULL_NEXT_OPEN", "BREAK_WHITE_2D_FIERCE")
        else:
            if pos["consec_below_wl"] >= 1:
                return ("FULL_NEXT_OPEN", "BREAK_WHITE_1D")

    pos["post_red_streak"] = (pos["post_red_streak"] + 1) if (brick_red == 1) else 0
    if pos["post_red_streak"] >= 4:
        pos["brick4_armed"] = True
    if pos["brick4_armed"] and pos["profit_armed"] and (brick_red == 0):
        return ("FULL_NEXT_OPEN", "4BRICK_FLIP_GREEN")

    if pos["hold_days"] >= 20:
        return ("FULL_NEXT_OPEN", "MAX_HOLD_20D")

    return (None, "HOLD")


def run_arm_window_186(
    arm: str,
    win_name: str,
    sig_start: str,
    end_verify: str,
    feat_186: dict,
    ilook: FastLookup186,
    ledger: adj186.AdjLedger,
    prev_bar: np.ndarray,
    cands_by_t: dict[int, list[dict]],
    use_temperament_route: bool = False,
    apply_gap_cap: bool = True,
    record_details: bool = True,
    ld_rate_arr: np.ndarray | None = None,
) -> dict:
    """
    Execute N=5 portfolio simulation for B1 / B2 / B3 with strictly pre-open corporate-action accounting,
    14:55 1-K Didi exit, dual-anchor profit arming, and temperament-differentiated entry/exit.
    """
    mats = feat_186["raw_mats"]
    ld_arr = feat_186["LDRate_186"] if ld_rate_arr is None else ld_rate_arr
    dates = feat_186["dates_s"]
    codes = feat_186["codes_s"]
    act_m = mats["active"]
    wl_m = mats["zge_white_line"]
    yl_m = mats["zge_yellow_line"]
    s1_m = feat_186["s1_raw"]
    r_raw_m = feat_186["raw_d"]["r_raw"]
    op_raw_m = feat_186["raw_d"].get("op")
    pc_raw_m = feat_186["raw_d"].get("pc")
    lim_eff_m = feat_186["lim_eff_186"]
    br_m = mats["brick_red_today"]
    atr_m = mats["atr14_qfq"]
    lo_m = mats["low"]
    hi_m = mats["high"]
    cl_m = mats["close"]
    n_top200 = feat_186["n_mkt_top200_raw"]
    is_top200 = feat_186["is_top200_gainer_raw"]

    idx_s0 = int(np.searchsorted(dates, sig_start))
    idx_vend = int(np.searchsorted(dates, end_verify))
    if dates[idx_vend] > end_verify:
        idx_vend -= 1
    assert idx_s0 + 1 <= idx_vend

    c_px_open = ilook.c_px_open
    c_raw_close = ilook.c_raw_close
    c_raw_high = ilook.c_raw_high
    c_raw_low = ilook.c_raw_low
    c_high_from_0946 = ilook.c_high_from_0946
    c_high_from_1031 = ilook.c_high_from_1031
    c_high_until_1456 = ilook.c_high_until_1456
    c_raw_vol = ilook.c_raw_vol_shares
    c_can_sell_open = ilook.c_can_sell_open
    c_can_buy_0946 = ilook.c_can_buy_0946
    c_can_buy_1031 = ilook.c_can_buy_1031
    c_can_sell_1456 = ilook.c_can_sell_1456
    c_has_0945 = ilook.c_has_bar_0945
    c_has_1015 = ilook.c_has_bar_1015
    c_has_1030 = ilook.c_has_bar_1030
    c_has_1455 = ilook.c_has_bar_1455
    c_rights = ilook.c_rights_issue_today
    c_prev_cont = ilook.c_prev_contiguous
    c_rpc = ilook.c_raw_pre_close_eff
    c_lim_up = ilook.c_lim_up_px
    c_a_gt = ilook.c_a_gt
    c_b_gt = ilook.c_b_gt
    c_px_0945 = ilook.c_px_0945
    c_vw_0945 = ilook.c_vwap_0945
    c_vw_0946 = ilook.c_vwap_0946
    c_lo_1015 = ilook.c_low_1015
    c_vw_1015 = ilook.c_vwap_1015
    c_px_1030 = ilook.c_px_1030
    c_vw_1030 = ilook.c_vwap_1030
    c_v_1030 = ilook.c_vol_1030
    c_vma_1030 = ilook.c_vol_1030_ma5_lag1
    c_vw_1031 = ilook.c_vwap_1031
    c_px_1455 = ilook.c_px_1455
    c_vw_1456 = ilook.c_vwap_1456

    cash = 1.0
    equity_prev = 1.0
    positions: list[dict] = []
    cooldown_until: dict[int, int] = {}
    last_raw_close: dict[int, float] = {}

    daily_rets, daily_dates, daily_utils, trades_log = [], [], [], []
    cand_hits, cand_exp, exec_hits, exec_exp = 0, 0.0, 0, 0.0
    buy_turnover_sum, friction_frac_sum = 0.0, 0.0
    forbid_entry_days, zero_pos_days, ex_div_crossings_held = 0, 0, 0
    cash_div_total = 0.0

    def _raw_px_from_qfq(ci: int, di: int, qfq_val: float, r_d: tuple | None) -> float:
        if r_d is not None:
            return float(np.round((qfq_val - float(r_d[c_b_gt])) / max(float(r_d[c_a_gt]), 1e-9), 8))
        A_g, B_g, _ = ledger.qfq_forward_params(str(codes[ci]), int(dates[di]))
        return float(np.round((qfq_val - B_g) / max(A_g, 1e-9), 8))

    def _transform_on_entry_exdiv(val: float, ts_c: str, dt_int: int) -> float:
        if not np.isfinite(val):
            return val
        for av, bv, _ in ledger.today_events(ts_c, dt_int):
            val = av * val + bv
        return float(val)

    for d in range(idx_s0 + 1, idx_vend + 1):
        s = d - 1
        dt_int = int(dates[d])
        act_d = act_m[d]

        # 0. Pre-open corporate-action accounting for held positions
        for pos in positions:
            ci = pos["i"]
            tc = str(codes[ci])
            if ledger.ex_div_today(tc, dt_int):
                ex_div_crossings_held += 1
                for av, bv, vav in ledger.today_events(tc, dt_int):
                    if bv <= 1e-6:
                        pos["cdiv_unit"] += pos["sh_unit"] * ((-bv / av) if (bv < -1e-9 and av > 1e-9) else 0.0)
                        pos["sh_unit"] *= vav
                cdiv = ledger.apply_preopen_corp_action_to_pos(pos, tc, dt_int)
                if cdiv > 0.0:
                    cash += cdiv
                    cash_div_total += cdiv
                if ci in last_raw_close:
                    last_raw_close[ci] = ledger.preopen_raw_pre_close(tc, dt_int, last_raw_close[ci])

        def _pos_px_preopen(pos: dict) -> float:
            return last_raw_close.get(pos["i"], pos["entry"])

        equity_open_pre_exit = cash + sum(p["shares"] * _pos_px_preopen(p) for p in positions)

        # 1. Execute pending EOD exits at open[d]
        surviving = []
        for pos in positions:
            ci = pos["i"]
            if pos["pending"] is not None:
                kind, reason = pos["pending"]
                r_d = ilook.get(ci, d) if d <= pos["max_causal_d"] else None
                px = float(r_d[c_px_open]) if (r_d is not None and bool(r_d[c_can_sell_open])) else np.nan
                if not np.isfinite(px):
                    pos["deferred_any"] = True
                    surviving.append(pos)
                    continue
                if kind == "HALF_OPEN":
                    sell_sh = 0.5 * pos["shares"]
                    gross_sell = sell_sh * px
                    sell_cost = gross_sell * COST_ONE_SIDE
                    proceeds = gross_sell - sell_cost
                    cash += proceeds
                    friction_frac_sum += sell_cost / max(equity_open_pre_exit, 1e-12)
                    pos["realized_dollar"] += proceeds
                    pos["shares"] -= sell_sh
                    pos["trimmed"] = True
                    pos["pending"] = None
                    surviving.append(pos)
                else:
                    gross_sell = pos["shares"] * px
                    sell_cost = gross_sell * COST_ONE_SIDE
                    proceeds = gross_sell - sell_cost
                    cash += proceeds
                    friction_frac_sum += sell_cost / max(equity_open_pre_exit, 1e-12)
                    pos["realized_dollar"] += proceeds
                    trade_ret = pos["realized_dollar"] / pos["cost_dollar"] - 1.0
                    pk_w = max(pos["peak_wealth_unit"], pos["sh_unit"] * px + pos["cdiv_unit"])
                    mfe_pct = (pk_w / max(pos["entry_init"], 1e-9) - 1.0) * 100.0 if np.isfinite(pk_w) else 0.0
                    if record_details:
                        tag = f"{reason}_DEF" if pos["deferred_any"] else reason
                        trades_log.append({
                            "ts_code": str(codes[ci]),
                            "temperament": pos["temperament"],
                            "entry_route": pos["entry_route"],
                            "sig_date": str(dates[pos["sig_idx"]]),
                            "entry_date": str(dates[pos["entry_idx"]]),
                            "exit_date": str(dates[d]),
                            "entry_exact": pos["entry_init"], "entry_px": round(pos["entry_init"], 3),
                            "exit_exact": px, "exit_px": round(px, 3),
                            "hold": d - pos["entry_idx"],
                            "ret": float(trade_ret),
                            "mfe_pct": round(float(mfe_pct), 3),
                            "reason": tag,
                            "profit_armed": bool(pos["profit_armed"]),
                        })
                    if reason not in ("STOP_1K_HARD", "DIDI_1455_HARD"):
                        cooldown_until[ci] = d + 10
                    continue
            else:
                surviving.append(pos)
        positions = surviving

        # 2. Entries on day d < idx_vend (NO 09:37 early bleed cut!)
        if d < idx_vend:
            port_val_pre = cash + sum(p["shares"] * _pos_px_preopen(p) for p in positions)
            if float(ld_arr[s]) >= 0.030:
                forbid_entry_days += 1
                day_new_cap = 0
            else:
                day_new_cap = 5 - len(positions)

            cands = [c for c in cands_by_t.get(s, []) if not is_tail_sneak_186(ilook, c["i"], c["kk_idx"])]
            n_mkt = int(n_top200[d])
            if n_mkt > 0 and len(cands):
                cand_hits += sum(1 for c in cands if bool(is_top200[d, c["i"]]))
                cand_exp += len(cands) * (200.0 / n_mkt)

            held_set = {p["i"] for p in positions}
            slot_budget = port_val_pre / 5.0
            n_bought = 0

            if day_new_cap > 0 and len(cands):
                # Phase 2A: 09:45 confirmation -> 09:46 VWAP
                if use_temperament_route:
                    cands_0945 = [
                        c for c in cands
                        if (c["temperament"] == "SMOOTH_TREND" and c["near_wl"])
                        or (c["temperament"] == "FIERCE_SHAKEOUT" and c["pre_deep_wash"])
                    ]
                else:
                    cands_0945 = cands

                submitted_0945: list[tuple[dict, str]] = []
                for c in cands_0945:
                    if len(submitted_0945) >= day_new_cap:
                        break
                    ci = c["i"]
                    if ci in held_set or cooldown_until.get(ci, -1) > s:
                        continue
                    r_d = ilook.get(ci, d)
                    r_s = ilook.get(ci, s)
                    if r_d is None or r_s is None:
                        continue
                    if not (bool(r_d[c_has_0945]) and (not bool(r_d[c_rights])) and bool(r_d[c_prev_cont])):
                        continue
                    rpc = float(r_d[c_rpc])
                    lim_up = float(r_d[c_lim_up])
                    px_op = float(r_d[c_px_open])
                    px945 = float(r_d[c_px_0945])
                    vw945 = float(r_d[c_vw_0945])
                    if not (np.isfinite(rpc) and rpc > 0 and np.isfinite(lim_up) and np.isfinite(px_op)):
                        continue
                    open_ret = px_op / rpc - 1.0
                    if open_ret < -0.035:
                        continue
                    if apply_gap_cap:
                        cap_hi = 0.015 if (use_temperament_route and c["temperament"] == "FIERCE_SHAKEOUT") else 0.020
                        if open_ret > cap_hi:
                            continue
                    sig_l_raw = _transform_on_entry_exdiv(float(r_s[c_raw_low]), str(codes[ci]), dt_int)
                    if np.isfinite(px945) and np.isfinite(vw945) and (px945 >= vw945) and (px945 >= sig_l_raw) and (px945 < lim_up - 1e-6):
                        rt_lbl = (
                            "FIERCE_DEEPWASH_0946"
                            if (use_temperament_route and c["temperament"] == "FIERCE_SHAKEOUT")
                            else ("SMOOTH_0946" if use_temperament_route else "UNIFORM_0946")
                        )
                        submitted_0945.append((c, rt_lbl))

                for c, rt_lbl in submitted_0945:
                    ci = c["i"]
                    r_d = ilook.get(ci, d)
                    r_s = ilook.get(ci, s)
                    if not bool(r_d[c_can_buy_0946]):
                        continue
                    fill_px = float(r_d[c_vw_0946])
                    if not (np.isfinite(fill_px) and fill_px > 0):
                        continue
                    alloc = min(cash, slot_budget)
                    if alloc <= 1e-6:
                        continue
                    atr_sig_qfq = float(atr_m[s, ci])
                    if not (np.isfinite(atr_sig_qfq) and atr_sig_qfq > 0):
                        continue
                    A_d = float(r_d[c_a_gt])
                    B_d = float(r_d[c_b_gt])
                    atr_raw = float(np.round(atr_sig_qfq / max(A_d, 1e-9), 8))
                    sig_l_raw = _transform_on_entry_exdiv(float(r_s[c_raw_low]), str(codes[ci]), dt_int)
                    kk_lo_raw = _raw_px_from_qfq(ci, d, float(lo_m[c["kk_idx"], ci]), r_d) if (c["kk_idx"] >= 0 and np.isfinite(lo_m[c["kk_idx"], ci])) else np.nan
                    kk_hi_raw = _raw_px_from_qfq(ci, d, float(hi_m[c["kk_idx"], ci]), r_d) if (c["kk_idx"] >= 0 and np.isfinite(hi_m[c["kk_idx"], ci])) else np.nan
                    kk_floor = kk_lo_raw if (np.isfinite(kk_lo_raw) and kk_lo_raw < fill_px) else 0.0
                    stop_1k = max(sig_l_raw, kk_floor, fill_px - 1.5 * atr_raw)

                    shares = alloc / (fill_px * (1.0 + COST_ONE_SIDE))
                    cash -= alloc
                    buy_turnover_sum += alloc / max(port_val_pre, 1e-12)
                    buy_cost = alloc * COST_ONE_SIDE / (1.0 + COST_ONE_SIDE)
                    friction_frac_sum += buy_cost / max(port_val_pre, 1e-12)

                    hi_post_0946 = float(r_d[c_high_from_0946])
                    pk0_946 = max(fill_px, hi_post_0946) if np.isfinite(hi_post_0946) else fill_px
                    positions.append({
                        "i": ci,
                        "temperament": c["temperament"],
                        "entry_route": rt_lbl,
                        "sig_idx": s,
                        "entry_idx": d,
                        "entry": fill_px,
                        "entry_init": fill_px,
                        "shares": shares,
                        "cost_dollar": alloc,
                        "realized_dollar": 0.0,
                        "trimmed": False,
                        "pending": None,
                        "deferred_any": False,
                        "stop_1k": stop_1k,
                        "atr14_sig": atr_raw,
                        "keyk_high": kk_hi_raw,
                        "prev_day_low_raw": sig_l_raw,
                        "peak_high_raw": pk0_946,
                        "sh_unit": 1.0,
                        "cdiv_unit": 0.0,
                        "peak_wealth_unit": pk0_946,
                        "profit_armed": False,
                        "consec_below_wl": 0,
                        "post_red_streak": 0,
                        "brick4_armed": False,
                        "hold_days": 0,
                        "max_causal_d": dist186.causal_exit_horizon(ci, s, act_m, r_raw_m, lim_eff_m, op_raw=op_raw_m, pc_raw=pc_raw_m),
                        "a_last": A_d,
                        "b_last": B_d,
                    })
                    held_set.add(ci)
                    n_bought += 1
                    if n_mkt > 0:
                        if bool(is_top200[d, ci]):
                            exec_hits += 1
                        exec_exp += (200.0 / n_mkt)

                # Phase 2B: FIERCE_SHAKEOUT 09:30-10:15 underwater washout -> 10:30 VWAP reclaim -> 10:31 VWAP
                rem_new = day_new_cap - n_bought
                if use_temperament_route and rem_new > 0:
                    cands_1030 = [c for c in cands if c["temperament"] == "FIERCE_SHAKEOUT"]
                    submitted_1030: list[tuple[dict, float]] = []
                    for c in cands_1030:
                        if len(submitted_1030) >= rem_new:
                            break
                        ci = c["i"]
                        if ci in held_set or cooldown_until.get(ci, -1) > s:
                            continue
                        r_d = ilook.get(ci, d)
                        r_s = ilook.get(ci, s)
                        if r_d is None or r_s is None:
                            continue
                        if not (bool(r_d[c_has_1015]) and bool(r_d[c_has_1030]) and (not bool(r_d[c_rights])) and bool(r_d[c_prev_cont])):
                            continue
                        rpc = float(r_d[c_rpc])
                        lim_up = float(r_d[c_lim_up])
                        px_op = float(r_d[c_px_open])
                        if not (np.isfinite(rpc) and rpc > 0 and np.isfinite(lim_up) and np.isfinite(px_op)):
                            continue
                        open_ret = px_op / rpc - 1.0
                        if open_ret < -0.035 or (apply_gap_cap and open_ret > 0.015):
                            continue
                        lo1015 = float(r_d[c_lo_1015])
                        vw1015 = float(r_d[c_vw_1015])
                        px1030 = float(r_d[c_px_1030])
                        vw1030 = float(r_d[c_vw_1030])
                        v1030 = float(r_d[c_v_1030])
                        vma5_1030 = float(r_d[c_vma_1030])
                        vr_ok = (v1030 / vma5_1030 >= 1.05) if (np.isfinite(vma5_1030) and vma5_1030 > 0) else (v1030 >= 0.28 * float(r_s[c_raw_vol]))
                        if (
                            np.isfinite(lo1015) and np.isfinite(vw1015)
                            and np.isfinite(px1030) and np.isfinite(vw1030)
                            and (lo1015 < rpc * 0.995) and (lo1015 < vw1015 * 0.995)
                            and (px1030 >= vw1030) and (px1030 < lim_up - 1e-6)
                            and vr_ok
                        ):
                            submitted_1030.append((c, lo1015))

                    for c, lo1015 in submitted_1030:
                        ci = c["i"]
                        r_d = ilook.get(ci, d)
                        r_s = ilook.get(ci, s)
                        if not bool(r_d[c_can_buy_1031]):
                            continue
                        fill_px = float(r_d[c_vw_1031])
                        if not (np.isfinite(fill_px) and fill_px > 0):
                            continue
                        alloc = min(cash, slot_budget)
                        if alloc <= 1e-6:
                            continue
                        atr_sig_qfq = float(atr_m[s, ci])
                        if not (np.isfinite(atr_sig_qfq) and atr_sig_qfq > 0):
                            continue
                        A_d = float(r_d[c_a_gt])
                        B_d = float(r_d[c_b_gt])
                        atr_raw = float(np.round(atr_sig_qfq / max(A_d, 1e-9), 8))
                        sig_l_raw = _transform_on_entry_exdiv(float(r_s[c_raw_low]), str(codes[ci]), dt_int)
                        kk_lo_raw = _raw_px_from_qfq(ci, d, float(lo_m[c["kk_idx"], ci]), r_d) if (c["kk_idx"] >= 0 and np.isfinite(lo_m[c["kk_idx"], ci])) else np.nan
                        kk_hi_raw = _raw_px_from_qfq(ci, d, float(hi_m[c["kk_idx"], ci]), r_d) if (c["kk_idx"] >= 0 and np.isfinite(hi_m[c["kk_idx"], ci])) else np.nan
                        wash_lo = min(sig_l_raw, lo1015) if np.isfinite(sig_l_raw) else lo1015
                        kk_floor = kk_lo_raw if (np.isfinite(kk_lo_raw) and kk_lo_raw < fill_px) else 0.0
                        stop_1k = max(wash_lo, kk_floor, fill_px - 1.5 * atr_raw)

                        shares = alloc / (fill_px * (1.0 + COST_ONE_SIDE))
                        cash -= alloc
                        buy_turnover_sum += alloc / max(port_val_pre, 1e-12)
                        buy_cost = alloc * COST_ONE_SIDE / (1.0 + COST_ONE_SIDE)
                        friction_frac_sum += buy_cost / max(port_val_pre, 1e-12)

                        hi_post_1031 = float(r_d[c_high_from_1031])
                        pk0_1031 = max(fill_px, hi_post_1031) if np.isfinite(hi_post_1031) else fill_px
                        positions.append({
                            "i": ci,
                            "temperament": c["temperament"],
                            "entry_route": "FIERCE_WASH_1031",
                            "sig_idx": s,
                            "entry_idx": d,
                            "entry": fill_px,
                            "entry_init": fill_px,
                            "shares": shares,
                            "cost_dollar": alloc,
                            "realized_dollar": 0.0,
                            "trimmed": False,
                            "pending": None,
                            "deferred_any": False,
                            "stop_1k": stop_1k,
                            "atr14_sig": atr_raw,
                            "keyk_high": kk_hi_raw,
                            "prev_day_low_raw": sig_l_raw,
                            "peak_high_raw": pk0_1031,
                            "sh_unit": 1.0,
                            "cdiv_unit": 0.0,
                            "peak_wealth_unit": pk0_1031,
                            "profit_armed": False,
                            "consec_below_wl": 0,
                            "post_red_streak": 0,
                            "brick4_armed": False,
                            "hold_days": 0,
                            "max_causal_d": dist186.causal_exit_horizon(ci, s, act_m, r_raw_m, lim_eff_m, op_raw=op_raw_m, pc_raw=pc_raw_m),
                            "a_last": A_d,
                            "b_last": B_d,
                        })
                        held_set.add(ci)
                        if n_mkt > 0:
                            if bool(is_top200[d, ci]):
                                exec_hits += 1
                            exec_exp += (200.0 / n_mkt)

        # 3. 14:55 -> 14:56 Didi 1-K floor stop (d >= entry_idx + 1, NO 10d cooldown on 1-K stop!)
        #    When 14:55 breaches stop_1k and 14:56 is un-sellable, preserve trigger cleanly as FULL_NEXT_OPEN!
        surviving_didi = []
        for pos in positions:
            ci = pos["i"]
            if d >= pos["entry_idx"] + 1 and pos["pending"] != ("FULL_OPEN", "DIDI_1455_HARD"):
                r_d = ilook.get(ci, d) if d <= pos["max_causal_d"] else None
                if r_d is not None and bool(r_d[c_has_1455]):
                    px1455 = float(r_d[c_px_1455])
                    vw1456 = float(r_d[c_vw_1456])
                    hit_hard = np.isfinite(px1455) and (px1455 < pos["stop_1k"])
                    if hit_hard:
                        if bool(r_d[c_can_sell_1456]) and np.isfinite(vw1456) and vw1456 > 0:
                            gross_sell = pos["shares"] * vw1456
                            sell_cost = gross_sell * COST_ONE_SIDE
                            proceeds = gross_sell - sell_cost
                            cash += proceeds
                            friction_frac_sum += sell_cost / max(equity_prev, 1e-12)
                            pos["realized_dollar"] += proceeds
                            trade_ret = pos["realized_dollar"] / pos["cost_dollar"] - 1.0
                            hi_1456 = float(r_d[c_high_until_1456])
                            if not np.isfinite(hi_1456):
                                hi_1456 = vw1456
                            pk_w = max(pos["peak_wealth_unit"], pos["sh_unit"] * hi_1456 + pos["cdiv_unit"])
                            mfe_pct = (pk_w / max(pos["entry_init"], 1e-9) - 1.0) * 100.0 if np.isfinite(pk_w) else 0.0
                            if record_details:
                                trades_log.append({
                                    "ts_code": str(codes[ci]),
                                    "temperament": pos["temperament"],
                                    "entry_route": pos["entry_route"],
                                    "sig_date": str(dates[pos["sig_idx"]]),
                                    "entry_date": str(dates[pos["entry_idx"]]),
                                    "exit_date": str(dates[d]),
                                    "entry_exact": pos["entry_init"], "entry_px": round(pos["entry_init"], 3),
                                    "exit_exact": vw1456, "exit_px": round(vw1456, 3),
                                    "hold": d - pos["entry_idx"],
                                    "ret": float(trade_ret),
                                    "mfe_pct": round(float(mfe_pct), 3),
                                    "reason": "DIDI_1455_HARD",
                                    "profit_armed": bool(pos["profit_armed"]),
                                })
                            continue
                        pos["pending"] = ("FULL_OPEN", "DIDI_1455_HARD")
                        pos["deferred_any"] = True
                        surviving_didi.append(pos)
                        continue
            surviving_didi.append(pos)
        positions = surviving_didi

        # 4. EOD mark-to-market & EOD exit state machine
        pos_val = 0.0
        for pos in positions:
            ci = pos["i"]
            r_d = ilook.get(ci, d) if d <= pos["max_causal_d"] else None
            if r_d is not None:
                px_c = float(r_d[c_raw_close])
                px_h = float(r_d[c_raw_high])
                pos["a_last"] = float(r_d[c_a_gt])
                pos["b_last"] = float(r_d[c_b_gt])
                pos["prev_day_low_raw"] = float(r_d[c_raw_low])
                if d > pos["entry_idx"] and np.isfinite(px_h):
                    pos["peak_high_raw"] = max(pos["peak_high_raw"], px_h) if np.isfinite(pos["peak_high_raw"]) else px_h
                    pos["peak_wealth_unit"] = max(pos["peak_wealth_unit"], pos["sh_unit"] * px_h + pos["cdiv_unit"])
                last_raw_close[ci] = px_c
            elif act_d[ci]:
                A_d, B_d, _ = ledger.qfq_forward_params(str(codes[ci]), dt_int)
                pos["a_last"] = A_d
                pos["b_last"] = B_d
                px_c = float(np.round((float(cl_m[d, ci]) - B_d) / max(A_d, 1e-9), 8))
                if np.isfinite(lo_m[d, ci]):
                    pos["prev_day_low_raw"] = float(np.round((float(lo_m[d, ci]) - B_d) / max(A_d, 1e-9), 8))
                if d > pos["entry_idx"] and np.isfinite(hi_m[d, ci]):
                    px_h = float(np.round((float(hi_m[d, ci]) - B_d) / max(A_d, 1e-9), 8))
                    pos["peak_high_raw"] = max(pos["peak_high_raw"], px_h) if np.isfinite(pos["peak_high_raw"]) else px_h
                    pos["peak_wealth_unit"] = max(pos["peak_wealth_unit"], pos["sh_unit"] * px_h + pos["cdiv_unit"])
                last_raw_close[ci] = px_c
            else:
                px_c = last_raw_close.get(ci, pos["entry"])
            pos_val += pos["shares"] * px_c
        if len(positions) == 0:
            zero_pos_days += 1

        equity_now = cash + pos_val
        daily_rets.append(equity_now / equity_prev - 1.0)
        daily_dates.append(str(dates[d]))
        daily_utils.append(pos_val / max(equity_now, 1e-12))
        equity_prev = equity_now

        if d < idx_vend:
            next_positions = []
            for pos in positions:
                ci = pos["i"]
                if (not act_d[ci]) or (pos["pending"] is not None):
                    next_positions.append(pos)
                    continue
                r_d = ilook.get(ci, d) if d <= pos["max_causal_d"] else None
                ck = float(r_d[c_raw_close]) if r_d is not None else float(np.round((float(cl_m[d, ci]) - pos["b_last"]) / max(pos["a_last"], 1e-9), 8))
                wk = _raw_px_from_qfq(ci, d, float(wl_m[d, ci]), r_d) if np.isfinite(wl_m[d, ci]) else np.nan
                yk = _raw_px_from_qfq(ci, d, float(yl_m[d, ci]), r_d) if np.isfinite(yl_m[d, ci]) else np.nan
                pos["hold_days"] = d - pos["entry_idx"] + 1
                safe_sc = 5 if (s1_m[d, ci] == 1.0 and eng179._check_safe_s1(d, ci, prev_bar, mats)) else 0
                act_str, rsn_str = step_exit_zhang_186(
                    pos,
                    {
                        "close": ck,
                        "white_line": wk,
                        "yellow_line": yk,
                        "s1": int(s1_m[d, ci] == 1.0),
                        "brick_red": int(br_m[d, ci] == 1),
                    },
                    safe_sc,
                    use_temperament_exit=use_temperament_route,
                )
                if act_str == "HALF_NEXT_OPEN":
                    pos["pending"] = ("HALF_OPEN", rsn_str)
                elif act_str == "FULL_NEXT_OPEN":
                    pos["pending"] = ("FULL_OPEN", rsn_str)
                next_positions.append(pos)
            positions = next_positions

    for pos in positions:
        ci = pos["i"]
        r_end = ilook.get(ci, idx_vend) if idx_vend <= pos["max_causal_d"] else None
        px_c = float(r_end[c_raw_close]) if r_end is not None else last_raw_close.get(ci, pos["entry"])
        gross_sell = pos["shares"] * px_c
        # MTM_END is pure mark-to-market consistent with daily_rets[-1] (zero fictional exit transaction fee)
        proceeds = gross_sell
        total_ret = (pos["realized_dollar"] + proceeds) / pos["cost_dollar"] - 1.0
        pk_w = max(pos["peak_wealth_unit"], pos["sh_unit"] * px_c + pos["cdiv_unit"])
        mfe_pct = (pk_w / max(pos["entry_init"], 1e-9) - 1.0) * 100.0 if np.isfinite(pk_w) else 0.0
        if record_details:
            trades_log.append({
                "ts_code": str(codes[ci]),
                "temperament": pos["temperament"],
                "entry_route": pos["entry_route"],
                "sig_date": str(dates[pos["sig_idx"]]),
                "entry_date": str(dates[pos["entry_idx"]]),
                "exit_date": str(dates[idx_vend]),
                "entry_exact": pos["entry_init"], "entry_px": round(pos["entry_init"], 3),
                "exit_exact": px_c, "exit_px": round(px_c, 3),
                "hold": idx_vend - pos["entry_idx"] + 1,
                "ret": float(total_ret),
                "mfe_pct": round(float(mfe_pct), 3),
                "reason": "DIDI_1455_PENDING_END" if pos["pending"] == ("FULL_OPEN","DIDI_1455_HARD") else "MTM_END",
                "profit_armed": bool(pos["profit_armed"]),
            })

    dr = np.array(daily_rets, dtype=np.float64)
    n_days = len(dr)
    return {
        "arm": arm,
        "window": win_name,
        "daily_rets": dr,
        "daily_dates": daily_dates,
        "daily_utils": np.array(daily_utils, dtype=np.float64),
        "trades": trades_log,
        "cand_hits": cand_hits,
        "cand_exp": cand_exp,
        "exec_hits": exec_hits,
        "exec_exp": exec_exp,
        "ann_turnover_x": round(buy_turnover_sum * (252.0 / n_days), 2) if n_days else 0.0,
        "ann_friction_pct": round(friction_frac_sum * (252.0 / n_days) * 100.0, 2) if n_days else 0.0,
        "forbid_entry_pct": round((forbid_entry_days / n_days) * 100.0, 2) if n_days else 0.0,
        "zero_pos_pct": round((zero_pos_days / n_days) * 100.0, 2) if n_days else 0.0,
        "ex_div_crossings_held": ex_div_crossings_held,
        "cash_div_total": round(cash_div_total, 6),
    }


def _forward_eval_paths(
    ci: int,
    d1: int,
    fill_px: float,
    dates: np.ndarray,
    codes: np.ndarray,
    ilook: FastLookup186,
    ledger: adj186.AdjLedger,
    mats: dict,
    end_idx_cap: int | None = None,
    max_fwd: int = 10,
) -> dict | None:
    """
    Compute corporate-action-adjusted T+2 net-60bp return AND 10d +12%/-6% shallow-pit breakout hit
    strictly bounded within end_idx_cap (zero cross-window future label leakage!).
    """
    if not (np.isfinite(fill_px) and fill_px > 0.0):
        return None
    T = len(dates)
    cap_idx = (T - 1) if end_idx_cap is None else min(T - 1, int(end_idx_cap))
    if d1 + 1 > cap_idx:
        return None
    tc = str(codes[ci])
    sh = 1.0
    cdiv = 0.0
    ret_t2 = None
    hit_10d_12_6 = None
    hit_up = False
    hit_dn = False
    had_gap = False
    obs_days = 0
    end_k = min(cap_idx, d1 + max_fwd)
    for k in range(d1 + 1, end_k + 1):
        dt_k = int(dates[k])
        evs = ledger.today_events(tc, dt_k)
        for av, bv, vav in evs:
            if bv <= 1e-6:
                cdiv += sh * ((-bv / av) if (bv < -1e-9 and av > 1e-9) else 0.0)
                sh *= vav
        rk = ilook.get(ci, k)
        if rk is not None:
            ck = float(rk[ilook.c_raw_close])
            hk = float(rk[ilook.c_raw_high])
            lk = float(rk[ilook.c_raw_low])
        elif bool(mats["active"][k, ci]):
            A_g, B_g, _ = ledger.qfq_forward_params(tc, dt_k)
            ck = (float(mats["close"][k, ci]) - B_g) / max(A_g, 1e-9)
            hk = (float(mats["high"][k, ci]) - B_g) / max(A_g, 1e-9)
            lk = (float(mats["low"][k, ci]) - B_g) / max(A_g, 1e-9)
        else:
            had_gap = True
            break
        obs_days += 1
        if (not hit_up) and (not hit_dn):
            if np.isfinite(lk) and ((sh * lk + cdiv) / fill_px - 1.0 <= -0.06):
                hit_dn = True
            elif np.isfinite(hk) and ((sh * hk + cdiv) / fill_px - 1.0 >= 0.12):
                hit_up = True
        if k == d1 + 1 and np.isfinite(ck):
            ret_t2 = ((sh * ck + cdiv) / fill_px - 1.0) - 0.006
    if (not had_gap) and end_k >= d1 + max_fwd and obs_days == max_fwd:
        if hit_dn:
            hit_10d_12_6 = 0.0
        elif hit_up:
            hit_10d_12_6 = 1.0
        else:
            hit_10d_12_6 = 0.0
    if ret_t2 is None:
        return None
    return {"ret_t2": float(ret_t2), "hit_10d_12_6": hit_10d_12_6}


def _dcg(rels: list[float]) -> float:
    return sum((2.0 ** r - 1.0) / np.log2(i + 2.0) for i, r in enumerate(rels))


def compute_layer1_and_counterfactuals_186(
    bundle_183: dict,
    feat_186: dict,
    pools: dict,
    ilook_185_full: FastLookup186,
    ilook: FastLookup186,
    ledger: adj186.AdjLedger,
    temp_eng: temp186.AllMarketTemperamentEngine,
    ilook_cf: FastLookup186 | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Compute Layer 1 pure selection metrics (T+2 net-60bp, 10d +12%/-6%, NDCG)
    and strictly denominator-aligned counterfactuals across CLEAN10Y & sub-windows.
    """
    if ilook_cf is None:
        ilook_cf = ilook
    mats_183 = bundle_183["mats183"]
    dates_183 = mats_183["dates"]
    codes_183 = mats_183["codes"]

    mats = feat_186["raw_mats"]
    dates = feat_186["dates_s"]
    codes = feat_186["codes_s"]

    # Collect per-day records for Layer 1 windows
    l1_buckets: dict[tuple[str, str], list[dict]] = {}

    label_rows=[]
    def _add_l1(win_nm: str, grp_nm: str, rec: dict) -> None:
        rec=dict(rec,ts_code=str(codes_183[ci] if grp_nm=="B0_REF_185_A0" else codes[ci]))
        label_rows.append(dict(window=win_nm,group=grp_nm,**rec))
        l1_buckets.setdefault((win_nm, grp_nm), []).append(rec)

    win_bounds = [
        ("CLEAN10Y_20170103_20261030", "20170103", "20261030", int(np.searchsorted(dates, "20261030"))),
        ("IS_2017_2022", "20170103", "20221230", int(np.searchsorted(dates, "20221230"))),
        ("VAL_2023", "20230103", "20231229", int(np.searchsorted(dates, "20231229"))),
        ("OOS_2024_2026", "20240102", "20261030", int(np.searchsorted(dates, "20261030"))),
    ]

    i0 = int(np.searchsorted(dates, "20170103"))
    i1 = int(np.searchsorted(dates, "20261030"))

    # Counterfactual collectors (over CLEAN10Y, strictly bounded by i1)
    cf_stores: dict[str, tuple[list[float], list[float], list[float], list[float]]] = {
        "CF_HARD_12D_S1": ([], [], [], []),
        "CF_HARD_J_LT80": ([], [], [], []),
        "CF_HARD_BY_15PCT": ([], [], [], []),
        "CF_HARD_PIT_HYG": ([], [], [], []),
        "CF_KEYK_TAIL_SNEAK_186": ([], [], [], []),
        "CF_GAP_CAP_CHASE_0946": ([], [], [], []),
        "CF_GAP_CAP_CHASE_1031": ([], [], [], []),
        "CF_ROUTE_SMOOTH_0946": ([], [], [], []),
        "CF_ROUTE_FIERCE_1031": ([], [], [], []),
    }

    cf_labels=[]
    def _rec_cf(key: str, is_rej: bool, ev: dict) -> None:
        cf_labels.append(dict(filter=key,rejected=is_rej,sig_date=dt_s,ts_code=ev.get("ts_code",str(codes[ci])),
                              ret_t2=ev["ret_t2"], hit_10d_12_6=ev["hit_10d_12_6"]))
        r_rej, r_adm, h_rej, h_adm = cf_stores[key]
        if is_rej:
            r_rej.append(ev["ret_t2"])
            if ev["hit_10d_12_6"] is not None:
                h_rej.append(ev["hit_10d_12_6"])
        else:
            r_adm.append(ev["ret_t2"])
            if ev["hit_10d_12_6"] is not None:
                h_adm.append(ev["hit_10d_12_6"])

    # Precompute daily candidate lists for B0 and B1/B2
    cands_b0 = build_cands_185_ref(bundle_183, pools)
    cands_b1 = build_cands_186(feat_186, pools, temp_eng, ledger=ledger, pool_key="pool_186_clean")

    def _eval_by_win(ci: int, d1: int, fill_px: float, wins_active: list[tuple[str, int]], u_dates, u_codes, u_ilook, u_mats) -> dict[str, dict]:
        cache_cap: dict[int, dict | None] = {}
        out_w: dict[str, dict] = {}
        for wn, wcap in wins_active:
            if wcap not in cache_cap:
                cache_cap[wcap] = _forward_eval_paths(ci, d1, fill_px, u_dates, u_codes, u_ilook, ledger, u_mats, end_idx_cap=wcap)
            ev_w = cache_cap[wcap]
            if ev_w is not None:
                out_w[wn] = ev_w
        return out_w

    # B0 reference Layer 1 evaluated cleanly on frozen bundle_183 + ilook_185_full
    i0_183 = int(np.searchsorted(dates_183, "20170103"))
    i1_183 = int(np.searchsorted(dates_183, "20261030"))
    win_bounds_183 = [
        ("CLEAN10Y_20170103_20261030", "20170103", "20261030", int(np.searchsorted(dates_183, "20261030"))),
        ("IS_2017_2022", "20170103", "20221230", int(np.searchsorted(dates_183, "20221230"))),
        ("VAL_2023", "20230103", "20231229", int(np.searchsorted(dates_183, "20231229"))),
        ("OOS_2024_2026", "20240102", "20261030", int(np.searchsorted(dates_183, "20261030"))),
    ]
    for s in range(i0_183, i1_183 - 1):
        dt_s = str(dates_183[s])
        d1 = s + 1
        wins_hit_183 = [(wn, wcap) for wn, ds, de, wcap in win_bounds_183 if ds <= dt_s <= de]
        for c in cands_b0.get(s, []):
            ci = c["i"]
            if eng185._is_tail_sneak(ilook_185_full, ci, c["kk_idx"]):
                continue
            r_d1 = ilook_185_full.get(ci, d1)
            r_s = ilook_185_full.get(ci, s)
            if r_d1 is None or r_s is None or (not bool(r_d1[ilook_185_full.c_can_buy_0946])):
                continue
            v945 = float(r_d1[ilook_185_full.c_vol_0945]); vma5 = float(r_d1[ilook_185_full.c_vol_0945_ma5_lag1])
            vr_ok = (v945 / vma5 >= 1.20) if (np.isfinite(vma5) and vma5 > 0) else (v945 >= 0.15 * float(r_s[ilook_185_full.c_raw_vol_shares]))
            if (
                bool(r_d1[ilook_185_full.c_has_bar_0945]) and vr_ok
                and float(r_d1[ilook_185_full.c_px_0945]) >= float(r_d1[ilook_185_full.c_vwap_0945])
                and float(r_d1[ilook_185_full.c_px_0945]) >= float(r_d1[ilook_185_full.c_raw_pre_close_eff])
            ):
                ev_map = _eval_by_win(ci, d1, float(r_d1[ilook_185_full.c_vwap_0946]), wins_hit_183, dates_183, codes_183, ilook_185_full, mats_183)
                for wn, ev in ev_map.items():
                    _add_l1(wn, "B0_REF_185_A0", {"sig_date": dt_s, "score": c["score"], **ev})

    for s in range(i0, i1 - 1):
        dt_s = str(dates[s])
        d1 = s + 1
        dt_d1 = int(dates[d1])
        wins_hit = [(wn, wcap) for wn, ds, de, wcap in win_bounds if ds <= dt_s <= de]

        # B1 / B2 / B3 Layer 1 + counterfactuals on pool_186_clean
        b2_entered_0946: set[int] = set()
        b3_entered_0946: set[int] = set()
        for c in cands_b1.get(s, []):
            ci = c["i"]
            r_d1 = ilook.get(ci, d1)
            r_s = ilook.get(ci, s)
            if r_d1 is None or r_s is None:
                continue
            r_kk_186 = ilook.get(ci, c["kk_idx"]) if c["kk_idx"] >= 0 else None
            has_kk_min = (r_kk_186 is not None) and np.isfinite(float(r_kk_186[ilook.c_tail_vol_share_1430]))
            sneak186 = is_tail_sneak_186(ilook, ci, c["kk_idx"])
            rpc = float(r_d1[ilook.c_raw_pre_close_eff])
            px_op = float(r_d1[ilook.c_px_open])
            lim_up = float(r_d1[ilook.c_lim_up_px])
            sig_l_raw = float(r_s[ilook.c_raw_low])
            for av, bv, _ in ledger.today_events(str(codes[ci]), dt_d1):
                sig_l_raw = av * sig_l_raw + bv

            # 09:46 VWAP lane evaluation
            if bool(r_d1[ilook.c_can_buy_0946]) and np.isfinite(rpc) and rpc > 0 and np.isfinite(px_op):
                vw946 = float(r_d1[ilook.c_vwap_0946])
                ev946_map = _eval_by_win(ci, d1, vw946, wins_hit, dates, codes, ilook, mats)
                ev946_clean = ev946_map.get("CLEAN10Y_20170103_20261030")
                if ev946_clean is not None:
                    px945 = float(r_d1[ilook.c_px_0945])
                    vw945 = float(r_d1[ilook.c_vwap_0945])
                    open_ret = px_op / rpc - 1.0
                    base_0945_ok = (
                        bool(r_d1[ilook.c_has_bar_0945])
                        and np.isfinite(px945) and np.isfinite(vw945)
                        and (px945 >= vw945) and (px945 >= sig_l_raw)
                        and np.isfinite(lim_up) and (px945 < lim_up - 1e-6)
                        and (open_ret >= -0.035)
                    )
                    if base_0945_ok and open_ret <= 0.020 and has_kk_min:
                        _rec_cf("CF_KEYK_TAIL_SNEAK_186", sneak186, ev946_clean)
                    if (not sneak186) and base_0945_ok:
                        if open_ret <= 0.020:
                            for wn, ev in ev946_map.items():
                                _add_l1(wn, "B1_CLEAN_POOL_NO_BLEED", {"sig_date": dt_s, "score": c["score"], **ev})
                        cap_hi = 0.015 if c["temperament"] == "FIERCE_SHAKEOUT" else 0.020
                        is_b2_0946 = (
                            (c["temperament"] == "SMOOTH_TREND" and c["near_wl"])
                            or (c["temperament"] == "FIERCE_SHAKEOUT" and c["pre_deep_wash"])
                        )
                        if is_b2_0946:
                            _rec_cf("CF_GAP_CAP_CHASE_0946", open_ret > cap_hi, ev946_clean)
                            b3_entered_0946.add(ci)
                            for wn, ev in ev946_map.items():
                                _add_l1(wn, "B3_NO_GAP_CAP_CTRL", {"sig_date": dt_s, "score": c["score"], **ev})
                            if open_ret <= cap_hi:
                                b2_entered_0946.add(ci)
                                for wn, ev in ev946_map.items():
                                    _add_l1(wn, "B2_TEMPERAMENT_DUAL_ROUTE", {"sig_date": dt_s, "score": c["score"], **ev})
                                    if c["temperament"] == "SMOOTH_TREND":
                                        _add_l1(wn, "B2_ROUTE_SMOOTH_0946", {"sig_date": dt_s, "score": c["score"], **ev})
                                    else:
                                        _add_l1(wn, "B2_ROUTE_FIERCE_DEEPWASH_0946", {"sig_date": dt_s, "score": c["score"], **ev})

                        if open_ret <= 0.020:
                            is_sm_ok = (c["temperament"] == "SMOOTH_TREND") and c["near_wl"]
                            _rec_cf("CF_ROUTE_SMOOTH_0946", not is_sm_ok, ev946_clean)

            # 10:31 VWAP lane evaluation (FIERCE_SHAKEOUT underwater washout)
            if (not sneak186) and bool(r_d1[ilook.c_can_buy_1031]) and np.isfinite(rpc) and rpc > 0 and np.isfinite(px_op):
                vw1031 = float(r_d1[ilook.c_vwap_1031])
                ev1031_map = _eval_by_win(ci, d1, vw1031, wins_hit, dates, codes, ilook, mats)
                ev1031_clean = ev1031_map.get("CLEAN10Y_20170103_20261030")
                if ev1031_clean is not None:
                    open_ret = px_op / rpc - 1.0
                    lo1015 = float(r_d1[ilook.c_low_1015]); vw1015 = float(r_d1[ilook.c_vwap_1015])
                    px1030 = float(r_d1[ilook.c_px_1030]); vw1030 = float(r_d1[ilook.c_vwap_1030])
                    v1030 = float(r_d1[ilook.c_vol_1030]); vma5_1030 = float(r_d1[ilook.c_vol_1030_ma5_lag1])
                    vr_1030 = (v1030 / vma5_1030 >= 1.05) if (np.isfinite(vma5_1030) and vma5_1030 > 0) else (v1030 >= 0.28 * float(r_s[ilook.c_raw_vol_shares]))
                    wash_ok = (
                        bool(r_d1[ilook.c_has_bar_1015]) and bool(r_d1[ilook.c_has_bar_1030])
                        and np.isfinite(lo1015) and np.isfinite(vw1015) and np.isfinite(px1030) and np.isfinite(vw1030)
                        and (open_ret >= -0.035)
                        and (lo1015 < rpc * 0.995) and (lo1015 < vw1015 * 0.995)
                        and (px1030 >= vw1030) and np.isfinite(lim_up) and (px1030 < lim_up - 1e-6)
                        and vr_1030
                    )
                    if wash_ok:
                        if c["temperament"] == "FIERCE_SHAKEOUT":
                            if ci not in b3_entered_0946:
                                _rec_cf("CF_GAP_CAP_CHASE_1031", open_ret > 0.015, ev1031_clean)
                                for wn, ev in ev1031_map.items():
                                    _add_l1(wn, "B3_NO_GAP_CAP_CTRL", {"sig_date": dt_s, "score": c["score"], **ev})
                            if (open_ret <= 0.015) and (ci not in b2_entered_0946):
                                for wn, ev in ev1031_map.items():
                                    _add_l1(wn, "B2_TEMPERAMENT_DUAL_ROUTE", {"sig_date": dt_s, "score": c["score"], **ev})
                                    _add_l1(wn, "B2_ROUTE_FIERCE_WASH_1031", {"sig_date": dt_s, "score": c["score"], **ev})
                        if (open_ret <= 0.015) and (ci not in b2_entered_0946):
                            _rec_cf("CF_ROUTE_FIERCE_1031", c["temperament"] != "FIERCE_SHAKEOUT", ev1031_clean)

        # Single-gate hard-filter counterfactuals (same 09:46 VWAP ruler, strictly bounded by i1)
        for cf_name, r_mask_key in (
            ("CF_HARD_12D_S1", "relax_s1_only"),
            ("CF_HARD_J_LT80", "relax_j_only"),
            ("CF_HARD_BY_15PCT", "relax_by_only"),
            ("CF_HARD_PIT_HYG", "relax_pit_only"),
        ):
            for ci_np in np.where(pools[r_mask_key][s])[0]:
                ci = int(ci_np)
                kk = int(pools["keyk_idx_186"][s, ci])
                if is_tail_sneak_186(ilook_cf, ci, kk):
                    continue
                r_d1 = ilook_cf.get(ci, d1)
                r_s = ilook_cf.get(ci, s)
                if r_d1 is None or r_s is None or (not bool(r_d1[ilook_cf.c_can_buy_0946])) or (not bool(r_d1[ilook_cf.c_has_bar_0945])):
                    continue
                rpc = float(r_d1[ilook_cf.c_raw_pre_close_eff])
                px_op = float(r_d1[ilook_cf.c_px_open])
                lim_up = float(r_d1[ilook_cf.c_lim_up_px])
                px945 = float(r_d1[ilook_cf.c_px_0945])
                vw945 = float(r_d1[ilook_cf.c_vwap_0945])
                if not (np.isfinite(rpc) and rpc > 0 and np.isfinite(px_op) and np.isfinite(px945) and np.isfinite(vw945)):
                    continue
                open_ret = px_op / rpc - 1.0
                sig_l_raw = float(r_s[ilook_cf.c_raw_low])
                for av, bv, _ in ledger.today_events(str(codes[ci]), dt_d1):
                    sig_l_raw = av * sig_l_raw + bv
                if (-0.035 <= open_ret <= 0.020) and (px945 >= vw945) and (px945 >= sig_l_raw) and (px945 < lim_up - 1e-6):
                    ev = _forward_eval_paths(ci, d1, float(r_d1[ilook_cf.c_vwap_0946]), dates, codes, ilook_cf, ledger, mats, end_idx_cap=i1)
                    if ev is not None:
                        _rec_cf(cf_name, True, ev)

        # Populate admitted side for all 4 hard-gate counterfactuals from B1_CLEAN_POOL_NO_BLEED
        for rec in l1_buckets.get(("CLEAN10Y_20170103_20261030", "B1_CLEAN_POOL_NO_BLEED"), []):
            if rec["sig_date"] == dt_s:
                for cf_name in ("CF_HARD_12D_S1", "CF_HARD_J_LT80", "CF_HARD_BY_15PCT", "CF_HARD_PIT_HYG"):
                    _rec_cf(cf_name, False, rec)

    # Summarize Layer 1
    l1_rows = []
    for (wn, grp), recs in sorted(l1_buckets.items()):
        rets = np.array([r["ret_t2"] for r in recs], dtype=np.float64)
        hits = [r["hit_10d_12_6"] for r in recs if r["hit_10d_12_6"] is not None]
        # Daily mean NDCG@5 based on T+2 rank relevance (shifted positive) AND 10d +12%/-6% breakout hit
        by_day: dict[str, list[dict]] = {}
        for r in recs:
            by_day.setdefault(r["sig_date"], []).append(r)
        ndcgs_t2 = []
        ndcgs_10d = []
        for d_recs in by_day.values():
            if len(d_recs) < 2:
                continue
            vals_t2 = [max(0.0, x["ret_t2"] * 100.0 + 10.0) for x in d_recs]
            by_score_t2 = [x[1] for x in sorted(zip(d_recs, vals_t2), key=lambda z: -z[0]["score"])][:5]
            idcg_t2 = _dcg(sorted(vals_t2, reverse=True)[:5])
            if idcg_t2 > 1e-12:
                ndcgs_t2.append(_dcg(by_score_t2) / idcg_t2)
            hits_d = [float(x["hit_10d_12_6"]) for x in d_recs if x["hit_10d_12_6"] is not None]
            if len(hits_d) == len(d_recs) and sum(hits_d) > 0.0:
                by_score_10d = [x[1] for x in sorted(zip(d_recs, hits_d), key=lambda z: -z[0]["score"])][:5]
                idcg_10d = _dcg(sorted(hits_d, reverse=True)[:5])
                if idcg_10d > 1e-12:
                    ndcgs_10d.append(_dcg(by_score_10d) / idcg_10d)
        l1_rows.append({
            "window": wn,
            "group": grp,
            "n_signals": int(len(recs)),
            "t2_net60_mean_bp": round(float(np.mean(rets)) * 10000.0, 2) if len(recs) else np.nan,
            "t2_net60_win_pct": round(float(np.mean(rets > 0.0)) * 100.0, 2) if len(recs) else np.nan,
            "hit_10d_12_6_n": int(len(hits)),
            "hit_10d_12_6_pct": round(float(np.mean(hits)) * 100.0, 2) if hits else np.nan,
            "mean_ndcg5": round(float(np.mean(ndcgs_t2)), 4) if ndcgs_t2 else np.nan,
            "mean_ndcg5_10d_12_6": round(float(np.mean(ndcgs_10d)), 4) if ndcgs_10d else np.nan,
        })

    # Summarize Counterfactuals
    denom_map = {
        "CF_HARD_12D_S1": "vwap_0946",
        "CF_HARD_J_LT80": "vwap_0946",
        "CF_HARD_BY_15PCT": "vwap_0946",
        "CF_HARD_PIT_HYG": "vwap_0946",
        "CF_KEYK_TAIL_SNEAK_186": "vwap_0946",
        "CF_GAP_CAP_CHASE_0946": "vwap_0946",
        "CF_GAP_CAP_CHASE_1031": "vwap_1031",
        "CF_ROUTE_SMOOTH_0946": "vwap_0946",
        "CF_ROUTE_FIERCE_1031": "vwap_1031",
    }
    cf_rows = []
    for k, (r_rej, r_adm, h_rej, h_adm) in cf_stores.items():
        rm = float(np.mean(r_rej)) * 10000.0 if r_rej else np.nan
        am = float(np.mean(r_adm)) * 10000.0 if r_adm else np.nan
        hr = float(np.mean(h_rej)) * 100.0 if h_rej else np.nan
        ha = float(np.mean(h_adm)) * 100.0 if h_adm else np.nan
        cf_rows.append({
            "filter": k,
            "exec_denom": denom_map[k],
            "rejected_n": len(r_rej),
            "rejected_10d_n": len(h_rej),
            "rejected_t2_mean_bp": round(rm, 2) if np.isfinite(rm) else np.nan,
            "rejected_10d_hit_pct": round(hr, 2) if np.isfinite(hr) else np.nan,
            "admitted_n": len(r_adm),
            "admitted_10d_n": len(h_adm),
            "admitted_t2_mean_bp": round(am, 2) if np.isfinite(am) else np.nan,
            "admitted_10d_hit_pct": round(ha, 2) if np.isfinite(ha) else np.nan,
            "delta_rej_minus_adm_bp": round(rm - am, 2) if (np.isfinite(rm) and np.isfinite(am)) else np.nan,
        })

    pd.DataFrame(label_rows).to_csv(OUT_DIR/"QGQM_187_SIGNAL_LABELS.csv",index=False)
    pd.DataFrame(cf_labels).to_csv(OUT_DIR/"QGQM_187_CF_LABELS.csv",index=False)
    return pd.DataFrame(l1_rows), pd.DataFrame(cf_rows)


def compute_block_bootstrap_186(
    runs_by_arm: dict[str, dict],
    win_name: str,
    n_reps: int = BOOT_REPS,
    block_len: int = BOOT_BLOCK,
) -> dict:
    seed = int(BOOT_SEEDS[win_name])
    rng = np.random.default_rng(seed)
    rb0 = runs_by_arm["B0_REF_185_A0"]["daily_rets"]
    rb1 = runs_by_arm["B1_CLEAN_POOL_NO_BLEED"]["daily_rets"]
    rb2 = runs_by_arm["B2_TEMPERAMENT_DUAL_ROUTE"]["daily_rets"]
    rb3 = runs_by_arm["B3_NO_GAP_CAP_CTRL"]["daily_rets"]
    n = len(rb1)
    n_blocks = int(np.ceil(n / block_len))
    max_start = max(1, n - block_len + 1)

    cagr, sh = {k: [] for k in ("B0", "B1", "B2", "B3")}, {k: [] for k in ("B0", "B1", "B2", "B3")}
    d21_bp, d23_bp, d10_bp = [], [], []
    for _ in range(n_reps):
        starts = rng.integers(0, max_start, size=n_blocks)
        idx = np.concatenate([np.arange(si, si + block_len) for si in starts])[:n]
        s0, s1, s2, s3 = rb0[idx], rb1[idx], rb2[idx], rb3[idx]
        for lbl, arr in (("B0", s0), ("B1", s1), ("B2", s2), ("B3", s3)):
            nv = float(np.prod(1.0 + arr))
            cagr[lbl].append(((nv ** (252.0 / n)) - 1.0) * 100.0 if nv > 0 else -100.0)
            sd = float(np.std(arr, ddof=1))
            sh[lbl].append((float(np.mean(arr)) / sd) * np.sqrt(252.0) if sd > 1e-12 else 0.0)
        d21_bp.append(float(np.mean(s2 - s1)) * 10000.0)
        d23_bp.append(float(np.mean(s2 - s3)) * 10000.0)
        d10_bp.append(float(np.mean(s1 - s0)) * 10000.0)

    def _ci(vals: list[float], dec: int = 2) -> list[float]:
        lo, hi = np.quantile(vals, [0.025, 0.975])
        return [round(float(lo), dec), round(float(hi), dec)]

    return {
        "window": win_name,
        "seed": seed,
        "n_days": int(n),
        "block_len": block_len,
        "reps": n_reps,
        "B0_cagr_ci95": _ci(cagr["B0"], 2),
        "B1_cagr_ci95": _ci(cagr["B1"], 2),
        "B2_cagr_ci95": _ci(cagr["B2"], 2),
        "B3_cagr_ci95": _ci(cagr["B3"], 2),
        "B0_sharpe_ci95": _ci(sh["B0"], 3),
        "B1_sharpe_ci95": _ci(sh["B1"], 3),
        "B2_sharpe_ci95": _ci(sh["B2"], 3),
        "B3_sharpe_ci95": _ci(sh["B3"], 3),
        "B2_minus_B1_daily_bp_ci95": _ci(d21_bp, 2),
        "B2_minus_B3_daily_bp_ci95": _ci(d23_bp, 2),
        "B1_minus_B0_daily_bp_ci95": _ci(d10_bp, 2),
    }


def _attach_b0_mfe(
    rr_b0: dict,
    bundle: dict,
    ilook: FastLookup186,
    ledger: adj186.AdjLedger,
) -> None:
    """Populate corporate-action-adjusted MFE (%) on B0_REF_185_A0 trades for apples-to-apples LossOfWinner."""
    mats = bundle["mats183"]
    dates = mats["dates"]
    codes = mats["codes"]
    date_to_i = {str(d): i for i, d in enumerate(dates)}
    code_to_i = {str(c): i for i, c in enumerate(codes)}
    for tr in rr_b0["trades"]:
        ci = code_to_i[str(tr["ts_code"])]
        d_ent = date_to_i[str(tr["entry_date"])]
        d_ex = date_to_i[str(tr["exit_date"])]
        epx = float(tr["entry_px"])
        tc = str(codes[ci])
        sh, cdiv = 1.0, 0.0
        peak = epx
        for k in range(d_ent, d_ex + 1):
            if k > d_ent:
                for av, bv, vav in ledger.today_events(tc, int(dates[k])):
                    if bv <= 1e-6:
                        cdiv += sh * ((-bv / av) if (bv < -1e-9 and av > 1e-9) else 0.0)
                        sh *= vav
            rk = ilook.get(ci, k)
            if k == d_ent:
                if rk is not None and np.isfinite(float(rk[ilook.c_high_from_0946])):
                    hk = float(rk[ilook.c_high_from_0946])
                else:
                    hk = epx
            elif k == d_ex:
                rsn = str(tr["reason"])
                if rsn.startswith("DIDI_1455"):
                    hk = float(rk[ilook.c_high_until_1456]) if (rk is not None and np.isfinite(float(rk[ilook.c_high_until_1456]))) else float(tr["exit_px"])
                elif rsn == "INTRA_0937_WEAK_CUT":
                    hk = float(rk[ilook.c_high_0937]) if (rk is not None and np.isfinite(float(rk[ilook.c_high_0937]))) else float(tr["exit_px"])
                elif rsn == "MTM_END":
                    hk = float(rk[ilook.c_raw_high]) if rk is not None else float(tr["exit_px"])
                else:
                    hk = float(tr["exit_px"])
            elif rk is not None:
                hk = float(rk[ilook.c_raw_high])
            elif bool(mats["active"][k, ci]):
                A_g, B_g, _ = ledger.qfq_forward_params(tc, int(dates[k]))
                hk = (float(mats["high"][k, ci]) - B_g) / max(A_g, 1e-9)
            else:
                continue
            if np.isfinite(hk):
                peak = max(peak, sh * hk + cdiv)
        tr["mfe_pct"] = round((peak / max(epx, 1e-9) - 1.0) * 100.0, 3)


def _compute_loss_of_winner(trades: list[dict]) -> tuple[int, float]:
    winners = [t for t in trades if float(t.get("mfe_pct", 0.0)) >= 12.0]
    if not winners:
        return 0, float("nan")
    lost = sum(1 for t in winners if float(t["ret"]) < 0.0)
    return len(winners), round(100.0 * lost / len(winners), 2)


def main() -> None:
    t0 = time.monotonic()
    q187_guard.enforce_guard(require_sources=True, verify_selector_sha=False)
    bundle_183, feat_186, df_sum_185, df_sum_186_exec, df_sum_186_cf, pools, ledger = dist186.build_and_cache_distillation_186(force_rebuild=False)
    mats = feat_186["raw_mats"]
    ilook = FastLookup186(df_sum_186_exec)
    ilook_cf = FastLookup186(df_sum_186_cf)
    ilook_185 = eng185.FastLookup(df_sum_185)
    ilook_185_full = FastLookup186(df_sum_185)
    prev_bar_183 = eng179.build_prev_valid_indices(bundle_183["mats183"]["active"])
    prev_bar = feat_186["prev_bar"]
    temp_eng = temp186.AllMarketTemperamentEngine(mats, ledger)

    cands_185 = build_cands_185_ref(bundle_183, pools)
    cands_186 = build_cands_186(feat_186, pools, temp_eng, ledger=ledger, pool_key="pool_186_clean")

    # Track Key-K minute bar coverage across CLEAN10Y pool_186_clean
    i0_kk = int(np.searchsorted(feat_186["dates_s"], "20170103"))
    i1_kk = int(np.searchsorted(feat_186["dates_s"], "20261030"))
    ts_kk, cs_kk = np.where(pools["pool_186_clean"][i0_kk : i1_kk + 1])
    ts_kk += i0_kk
    kk_total = int(len(ts_kk))
    kk_missing = 0
    for tk, ck in zip(ts_kk, cs_kk):
        rk = ilook.get(int(ck), int(pools["keyk_idx_186"][tk, ck]))
        if rk is None or (not np.isfinite(float(rk[ilook.c_tail_vol_share_1430]))):
            kk_missing += 1
    kk_cov_info = {
        "total": kk_total,
        "missing": int(kk_missing),
        "coverage_pct": round(100.0 * (kk_total - kk_missing) / max(kk_total, 1), 2),
    }

    arm_specs = [
        ("B0_REF_185_A0", "REF185", False, True),
        ("B1_CLEAN_POOL_NO_BLEED", "MOD186", False, True),
        ("B2_TEMPERAMENT_DUAL_ROUTE", "MOD186", True, True),
        ("B3_NO_GAP_CAP_CTRL", "MOD186", True, False),
    ]
    raw_runs = {}
    for arm, mode, f_temp, f_gap in arm_specs:
        for wname, s0, v1 in EXAM_WINDOWS:
            if mode == "REF185":
                rr_ref = eng185.run_arm_window_185(
                    arm, wname, s0, v1, bundle_183, ilook_185, ledger, prev_bar_183, cands_185,
                    use_persona_entry=False, use_persona_exit=False, record_details=True,
                )
                _attach_b0_mfe(rr_ref, bundle_183, ilook_185_full, ledger)
                raw_runs[(arm, wname)] = rr_ref
            else:
                raw_runs[(arm, wname)] = run_arm_window_186(
                    arm, wname, s0, v1, feat_186, ilook, ledger, prev_bar, cands_186,
                    use_temperament_route=f_temp, apply_gap_cap=f_gap, record_details=True,
                    ld_rate_arr=pools["LDRate_186"],
                )

    arm_names = [sp[0] for sp in arm_specs]
    all_wins = [w[0] for w in EXAM_WINDOWS]
    perf_rows, yearly_rows, tr_rows, exit_attr_rows = [], [], [], []

    for wname in all_wins:
        srs_w = []
        for arm in arm_names:
            dr = raw_runs[(arm, wname)]["daily_rets"]
            sd = float(np.std(dr, ddof=1)) if len(dr) > 1 else 0.0
            srs_w.append(float(np.mean(dr) / sd) if sd > 1e-12 else 0.0)
        trial_std_daily = float(np.std(srs_w, ddof=1)) if len(srs_w) > 1 else 0.02

        for arm in arm_names:
            rr = raw_runs[(arm, wname)]
            m = eng179.compute_portfolio_metrics(
                rr["daily_rets"], rr["daily_dates"], rr["daily_utils"], rr["trades"],
                rr["cand_hits"], rr["cand_exp"], rr["exec_hits"], rr["exec_exp"],
                trial_sr_std_daily=trial_std_daily, n_trials=N_TRIALS_CUM,
            )
            yr_list, pos_yrs, tot_yrs = eng184.compute_yearly_stats(rr["daily_rets"], rr["daily_dates"], arm, wname)
            if wname == "CLEAN10Y_20170103_20261030":
                yearly_rows.extend(yr_list)
            mfe12_n, low_pct = _compute_loss_of_winner(rr["trades"])
            m["arm"] = arm
            m["window"] = wname
            m["pos_years"] = pos_yrs
            m["total_years"] = tot_yrs
            m["ann_turnover_x"] = rr["ann_turnover_x"]
            m["ann_friction_pct"] = rr["ann_friction_pct"]
            m["forbid_entry_pct"] = rr["forbid_entry_pct"]
            m["zero_pos_pct"] = rr["zero_pos_pct"]
            m["ex_div_crossings_held"] = rr["ex_div_crossings_held"]
            m["cash_div_total"] = rr["cash_div_total"]
            m["mfe12_trades"] = mfe12_n
            m["loss_of_winner_pct"] = low_pct
            perf_rows.append(m)

            for tr in rr["trades"]:
                r_tr = dict(tr)
                r_tr["arm"] = arm
                r_tr["window"] = wname
                r_tr["ret_pct"] = round(r_tr["ret"] * 100.0, 3)
                tr_rows.append(r_tr)

    cols_order = [
        "window", "arm", "days", "ann_ret_pct", "ann_vol_pct", "sharpe", "sortino",
        "calmar", "max_dd_pct", "dsr", "monthly_win_pct", "pos_years", "total_years",
        "ann_turnover_x", "ann_friction_pct", "avg_util_pct", "forbid_entry_pct",
        "zero_pos_pct", "ex_div_crossings_held", "cash_div_total", "trades",
        "trade_win_pct", "payoff_ratio", "trade_mean_ret_pct", "avg_hold_days",
        "mfe12_trades", "loss_of_winner_pct", "exec_top200_hits", "exec_top200_lift", "cand_top200_lift",
    ]
    df_perf = pd.DataFrame(perf_rows)[cols_order]
    df_perf.to_csv(OUT_DIR / "QGQM_187_METRICS.csv", index=False)
    pd.DataFrame(yearly_rows).to_csv(OUT_DIR / "QGQM_187_YEARLY.csv", index=False)
    pd.DataFrame(tr_rows).to_csv(OUT_DIR / "QGQM_187_TRADES.csv", index=False)


    from q187_diagnostics import export
    export(raw_runs,feat_186,pools,ledger,df_sum_185,df_sum_186_exec,df_perf,arm_names)
    # Fixed-seed 1000x Block Bootstrap
    boot_all = {
        wn: compute_block_bootstrap_186({a: raw_runs[(a, wn)] for a in arm_names}, wn)
        for wn in ("CLEAN10Y_20170103_20261030", "IS_2017_2022", "VAL_2023", "OOS_2024_2026")
    }

    # Dual 199x Permutations (standalone per window so actuals match QGQM_187_METRICS.csv 1:1!)
    t_perm0 = time.monotonic()
    perm_specs = [
        ("CLEAN10Y_20170103_20261030", "20170103", "20261030"),
        ("IS_2017_2022", "20170103", "20221230"),
        ("VAL_2023", "20230103", "20231229"),
        ("OOS_2024_2026", "20240102", "20261030"),
    ]

    perm_results = {}
    for mode_nm, strat_kind, seed_base in (
        ("perm_unstratified", "CAND_UNSTRAT", PERM_SEED_UNSTRAT),
        ("perm_liq_stratified", "CAND_LIQ", PERM_SEED_STRAT),
        ("perm_umkt_donor_stratified", "UMKT_LIQ", PERM_SEED_UMKT),
    ):
        null_col = {wn: {"sharpe": [], "ann_ret_pct": [], "max_dd_pct": []} for wn, _, _ in perm_specs}
        for k in range(1, N_PERM + 1):
            if strat_kind == "UMKT_LIQ":
                c_shuf = permute_cands_umkt_donors_186(cands_186, temp_eng, seed=seed_base + k)
            else:
                c_shuf = permute_cands_same_day_186(cands_186, seed=seed_base + k, stratified_liq=(strat_kind == "CAND_LIQ"))
            for wn, d_s, d_e in perm_specs:
                rr_p = run_arm_window_186(
                    f"{mode_nm}_{k}", wn, d_s, d_e,
                    feat_186, ilook, ledger, prev_bar, c_shuf,
                    use_temperament_route=True, apply_gap_cap=True, record_details=False,
                    ld_rate_arr=pools["LDRate_186"],
                )
                st_p = eng185._slice_stats(rr_p["daily_rets"], rr_p["daily_dates"], d_s, d_e)
                null_col[wn]["sharpe"].append(st_p["sharpe"])
                null_col[wn]["ann_ret_pct"].append(st_p["ann_ret_pct"])
                null_col[wn]["max_dd_pct"].append(st_p["max_dd_pct"])

        mode_out = {}
        for wn, d_s, d_e in perm_specs:
            rr_act = raw_runs[("B2_TEMPERAMENT_DUAL_ROUTE", wn)]
            act_st = eng185._slice_stats(rr_act["daily_rets"], rr_act["daily_dates"], d_s, d_e)
            n_sh = np.array(null_col[wn]["sharpe"], dtype=np.float64)
            n_cg = np.array(null_col[wn]["ann_ret_pct"], dtype=np.float64)
            n_dd = np.array(null_col[wn]["max_dd_pct"], dtype=np.float64)
            b_sh = int(np.sum(n_sh >= act_st["sharpe"]))
            b_cg = int(np.sum(n_cg >= act_st["ann_ret_pct"]))
            b_dd = int(np.sum(n_dd <= act_st["max_dd_pct"]))
            sd_sh = float(np.std(n_sh, ddof=1))
            z_sh = (act_st["sharpe"] - float(np.mean(n_sh))) / sd_sh if sd_sh > 1e-9 else 0.0
            mode_out[wn] = {
                "actual_ann_ret_pct": round(act_st["ann_ret_pct"], 2),
                "actual_sharpe": round(act_st["sharpe"], 3),
                "actual_max_dd_pct": round(act_st["max_dd_pct"], 2),
                "perm_p_sharpe": round((1.0 + b_sh) / (N_PERM + 1.0), 4),
                "perm_p_cagr": round((1.0 + b_cg) / (N_PERM + 1.0), 4),
                "perm_p_maxdd": round((1.0 + b_dd) / (N_PERM + 1.0), 4),
                "b_ge_actual_sharpe": b_sh,
                "b_ge_actual_cagr": b_cg,
                "b_le_actual_maxdd": b_dd,
                "z_sharpe": round(z_sh, 3),
                "null_sharpe_p05": round(float(np.quantile(n_sh, 0.05)), 3),
                "null_sharpe_p50": round(float(np.quantile(n_sh, 0.50)), 3),
                "null_sharpe_p95": round(float(np.quantile(n_sh, 0.95)), 3),
                "null_cagr_p05": round(float(np.quantile(n_cg, 0.05)), 2),
                "null_cagr_p50": round(float(np.quantile(n_cg, 0.50)), 2),
                "null_cagr_p95": round(float(np.quantile(n_cg, 0.95)), 2),
                "null_maxdd_p05": round(float(np.quantile(n_dd, 0.05)), 2),
                "null_maxdd_p50": round(float(np.quantile(n_dd, 0.50)), 2),
                "null_maxdd_p95": round(float(np.quantile(n_dd, 0.95)), 2),
                "iter_sharpe": [round(float(v), 4) for v in n_sh],
                "iter_cagr": [round(float(v), 4) for v in n_cg],
                "iter_maxdd": [round(float(v), 4) for v in n_dd],
            }
        perm_results[mode_nm] = mode_out

    perm_summary = {
        "target_arm": "B2_TEMPERAMENT_DUAL_ROUTE",
        "n_permutations": N_PERM,
        "seed_base_unstratified": PERM_SEED_UNSTRAT,
        "seed_base_liq_stratified": PERM_SEED_STRAT,
        "seed_base_umkt_donor_stratified": PERM_SEED_UMKT,
        "elapsed_s": round(time.monotonic() - t_perm0, 2),
        "results": perm_results,
    }
    (OUT_DIR / "QGQM_187_PERM_199X.json").write_text(json.dumps(perm_summary, indent=2, ensure_ascii=False), encoding="utf-8")

    # Layer 1 & Aligned Counterfactuals
    df_l1, df_cf = compute_layer1_and_counterfactuals_186(
        bundle_183, feat_186, pools, ilook_185_full, ilook, ledger, temp_eng, ilook_cf=ilook_cf,
    )
    df_l1.to_csv(OUT_DIR / "QGQM_187_LAYER1_SELECTION.csv", index=False)
    df_cf.to_csv(OUT_DIR / "QGQM_187_COUNTERFACTUALS.csv", index=False)

    cache_meta = json.loads(dist186.CACHE_META_JSON.read_text(encoding="utf-8")) if dist186.CACHE_META_JSON.exists() else {}
    perm_summary_compact = {
        m_k: {w_k: {kk: vv for kk, vv in w_v.items() if not kk.startswith("iter_")} for w_k, w_v in m_v.items()}
        for m_k, m_v in perm_summary["results"].items()
    }
    eng_sum = {
        "generated_at_bjt": datetime.now(BJT).isoformat(),
        "elapsed_s": round(time.monotonic() - t0, 2),
        "engine_py_sha256": q187_guard.sha256_file(Path(__file__).resolve()),
        "raw_panel_py_sha256": q187_guard.sha256_file(Path(__file__).with_name("q187_raw_panel.py")),
        "temperament_py_sha256": q187_guard.sha256_file(Path(__file__).with_name("q187_temperament.py")),
        "adj_py_sha256": q187_guard.sha256_file(Path(__file__).with_name("q187_adj.py")),
        "pool_py_sha256": q187_guard.sha256_file(Path(__file__).with_name("q187_pool.py")),
        "distill_cache_meta": cache_meta,
        "keyk_minute_coverage_clean10y": kk_cov_info,
        "keyk_missing_fail_closed_n": int(kk_missing),
        "n_trials_cum": N_TRIALS_CUM,
        "free_param_count": 0,
        "bootstrap": boot_all,
        "perm_199x_summary": perm_summary_compact,
    }
    (OUT_DIR / "private" / "engine_187_summary.json").write_text(json.dumps(eng_sum, indent=2, ensure_ascii=False), encoding="utf-8")

    print("=== QGQM-187 METRICS ===")
    print(df_perf[["window", "arm", "ann_ret_pct", "sharpe", "calmar", "max_dd_pct", "ann_turnover_x", "avg_util_pct", "trades", "trade_win_pct", "loss_of_winner_pct", "exec_top200_lift"]].to_string(index=False))
    print("=== LAYER 1 SELECTION ===")
    print(df_l1.to_string(index=False))
    print("=== COUNTERFACTUALS ===")
    print(df_cf.to_string(index=False))
    print("=== 199X PERMUTATION (COMPACT) ===")
    print(json.dumps(perm_summary_compact, ensure_ascii=False, indent=2))
    q187_guard.enforce_guard(require_sources=True, verify_selector_sha=False)


if __name__ == "__main__":
    main()
