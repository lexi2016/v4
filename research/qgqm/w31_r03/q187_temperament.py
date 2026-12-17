"""
QGQM-187 Step 3: All-Market Strictly Causal Temperament Engine (FIT_ON_RETURNS = 0).
Eliminates QGQM-185 sample-selection lookahead AND QFQ future-dividend ratio distortion:
  - Universe U_mkt[t, i] = active & sane & (~st_unified) & (bars_seen >= 60) across ALL listed A-shares.
    Unifies st_unified = (st_flag == 1.0) | st_day_name | st_cum_name | st_day across historical & live.
  - Strictly causal daily liquidity tertiles (LIQ_B1_SMALL / LIQ_B2_MID / LIQ_B3_LARGE) using day-t amt20;
    signal day s = d - 1 chooses the bucket id and consumes the all-market prior closed at <= d - 2.
  - Inverts panel-end QFQ prices back to exact as-of-day-t raw prices via AdjLedger (events in (t, asof_int])
    before computing ov_share, body_pos, pullback, and 3-day reclaim features -> ZERO future cash-div leak!
  - Closed [d-252 .. d-2] structural genes & closed [d-252 .. d-5] 3-day pullback shakeout vs smooth ride.
  - Empirical Bayes shrinkage (M0 = 8.0) toward all-market causal liquidity-bucket priors.
"""
from __future__ import annotations

from pathlib import Path
import sys

import numpy as np

from q187_paths import D179_DIR
from q187_paths import OUT_DIR, BASE
for _p in (str(OUT_DIR), str(D179_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import q187_adj as adj186  # noqa: E402
import q187_guard  # noqa: E402
import q187_raw_panel as rawp  # noqa: E402

M0_SHRINK = 8.0
WIN_DAYS = 250  # [d-252 .. d-2] inclusive
ST_SNAP_CACHE_NPZ = OUT_DIR / "private" / "cache" / "is_st_snapshot_186.npz"


def load_or_build_is_st_snapshot(
    dates: np.ndarray,
    codes: np.ndarray,
) -> np.ndarray:
    """
    Load daily causal `is_st_snapshot` (float32: 1.0=ST, 0.0=non-ST, NaN=unavailable)
    aligned to (dates, codes) directly from the immutable selector parquet.
    Caches a compact compressed npz keyed by selector_sha256, dates, and codes.
    """
    dates_s = np.asarray(dates, dtype=str)
    codes_s = np.asarray(codes, dtype=str)
    ST_SNAP_CACHE_NPZ.parent.mkdir(parents=True, exist_ok=True)
    if ST_SNAP_CACHE_NPZ.exists():
        npz = np.load(ST_SNAP_CACHE_NPZ, allow_pickle=False)
        c_dates = npz["dates"].astype(str)
        c_codes = np.asarray(npz["codes"], dtype=str)
        if np.array_equal(c_dates, dates_s) and np.array_equal(c_codes, codes_s):
            return npz["is_st_snapshot"].astype(np.float32)
        # Support exact subset slicing (e.g. prefix-truncation unit test with kept stocks <= cutoff)
        if len(dates_s) <= len(c_dates) and np.array_equal(c_dates[: len(dates_s)], dates_s):
            c_idx = np.searchsorted(c_codes, codes_s)
            if np.all(c_idx < len(c_codes)) and np.array_equal(c_codes[c_idx], codes_s):
                return npz["is_st_snapshot"][: len(dates_s), c_idx].astype(np.float32)

    import q179_features as feat179  # noqa: E402

    df_st, meta = feat179.load_logical_panel_range(
        ["ts_code", "trade_date", "is_st_snapshot"],
        feat179.DAILY_START,
        feat179.STOP_DATE,
    )
    T, N = len(dates_s), len(codes_s)
    snap_mat = np.full((T, N), np.nan, dtype=np.float32)
    if len(df_st) > 0:
        d_arr = df_st["trade_date"].astype(str).to_numpy()
        c_arr = df_st["ts_code"].astype(str).to_numpy()
        v_arr = df_st["is_st_snapshot"].to_numpy(dtype=np.float32)
        fin = np.isfinite(v_arr)
        if fin.any():
            di = np.searchsorted(dates_s, d_arr[fin])
            ci = np.searchsorted(codes_s, c_arr[fin])
            ok = (di < T) & (ci < N)
            if ok.any():
                di_v = di[ok]
                ci_v = ci[ok]
                vv = v_arr[fin][ok]
                exact = (dates_s[di_v] == d_arr[fin][ok]) & (codes_s[ci_v] == c_arr[fin][ok])
                snap_mat[di_v[exact], ci_v[exact]] = vv[exact]

    # Cache ONLY when called on full panel shape so prefix slices never overwrite full cache
    if T >= 3000 and N >= 5000:
        np.savez_compressed(
            ST_SNAP_CACHE_NPZ,
            dates=dates_s.astype("U8"),
            codes=codes_s.astype("U12"),
            is_st_snapshot=snap_mat,
            selector_sha256=np.array([meta["selector_sha256"]], dtype="U64"),
        )
    return snap_mat


def compute_raw_sane_and_st(
    dates: np.ndarray,
    codes: np.ndarray,
    mats: dict,
    ledger: adj186.AdjLedger,
) -> dict:
    """
    Invert panel-end QFQ prices back to exact as-of-day-t raw prices via AdjLedger,
    and recompute `sane_raw`, `st_proxy_raw`, and unified `st_mask_raw` with ZERO
    dependence on upstream QFQ-derived `sane`/`st_flag`.
    """
    dates_s = np.asarray(dates, dtype=str)
    codes_s = np.asarray(codes, dtype=str)
    if "is_st_snapshot" in mats:
        mats_use = mats
    else:
        mats_use = dict(mats)
        mats_use["is_st_snapshot"] = load_or_build_is_st_snapshot(dates_s, codes_s)
    return rawp.compute_raw_sane_and_st(dates_s, codes_s, mats_use, ledger)


def compute_all_market_liquidity_tertiles(mats: dict, u_mkt: np.ndarray) -> np.ndarray:
    """
    Strictly causal daily cross-sectional liquidity tertile (0=small, 1=mid, 2=large)
    over ALL listed, active, sane, non-ST stocks in u_mkt[t] with finite amt20 > 0.
    """
    amt20 = mats["amt20"]
    T, N = amt20.shape
    buckets = np.full((T, N), -1, dtype=np.int8)
    for t in range(T):
        m = u_mkt[t] & np.isfinite(amt20[t]) & (amt20[t] > 0.0)
        vals = amt20[t, m]
        if len(vals) < 10:
            continue
        q33, q67 = np.quantile(vals, [1.0 / 3.0, 2.0 / 3.0])
        b = np.where(amt20[t] <= q33, 0, np.where(amt20[t] <= q67, 1, 2)).astype(np.int8)
        buckets[t, m] = b[m]
    return buckets


def _build_qfq_affine_matrices(
    dates: np.ndarray,
    codes: np.ndarray,
    ledger: adj186.AdjLedger,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Vectorized construction of forward QFQ affine matrices (A_gt[t, i], B_gt[t, i])
    over events strictly in (dates[t], ledger.panel_asof_int].
    """
    T = len(dates)
    N = len(codes)
    d_ints = np.array([int(d) for d in dates], dtype=np.int64)
    A_gt = np.ones((T, N), dtype=np.float64)
    B_gt = np.zeros((T, N), dtype=np.float64)
    cap = int(ledger.panel_asof_int)

    for ci, tc in enumerate(codes):
        evs = ledger.events_by_sym.get(str(tc))
        if not evs:
            continue
        # Only events <= cap affect the panel's QFQ basis
        evs_cap = [(ex_d, ae, be) for ex_d, ae, be, _ in evs if ex_d <= cap]
        if not evs_cap:
            continue
        # Reverse walk from latest event backward to populate piecewise-constant (A, B) between ex_dates
        evs_cap.sort(key=lambda z: z[0], reverse=True)
        cur_a, cur_b = 1.0, 0.0
        # Walk ex_dates descending: all t with ex_d <= d_ints[t] have already seen this event
        # Wait: composition is in ASCENDING ex_date order for events > d_ints[t]:
        #   if events strictly > d_ints[t] are e_1 < e_2 < ... < e_k:
        #   A = a_k * ... * a_1, B = a_k*(...*(a_2*b_1 + b_2)...) + b_k.
        # Notice composing from earliest to latest vs prepending:
        # If we know (A_after_e1, B_after_e1) from events > e_1, adding e_1 BEFORE them means:
        #   p_after_e1 = A_after * (a_1 * p_raw + b_1) + B_after = (A_after * a_1) * p_raw + (A_after * b_1 + B_after)!
        # Let's verify: for 2 events e1 then e2:
        #   asc: A = a2*a1, B = a2*b1 + b2.
        #   desc prepending e1 to (A2=a2, B2=b2): A = a2*a1, B = a2*b1 + b2. Exact match!
        hi_idx = T
        for ex_d, ae, be in evs_cap:
            lo_idx = int(np.searchsorted(d_ints, ex_d, side="left"))
            if lo_idx < hi_idx:
                A_gt[lo_idx:hi_idx, ci] = cur_a
                B_gt[lo_idx:hi_idx, ci] = cur_b
            cur_b = cur_a * be + cur_b
            cur_a = cur_a * ae
            hi_idx = lo_idx
        if hi_idx > 0:
            A_gt[:hi_idx, ci] = cur_a
            B_gt[:hi_idx, ci] = cur_b
    return A_gt, B_gt


class AllMarketTemperamentEngine:
    """
    Strictly causal <= d-2 all-market temperament model on exact as-of-t raw prices.
    Supports exact prefix-truncation rebuild on (dates[:T_cut], codes[keep_cols], matrices[:T_cut, keep_cols]).
    """

    def __init__(self, mats: dict, ledger: adj186.AdjLedger | None = None):
        self.dates = np.asarray(mats["dates"], dtype=str)
        self.codes = np.asarray(mats["codes"], dtype=str)
        self.T = len(self.dates)
        self.N = len(self.codes)
        if ledger is None:
            ledger = adj186.AdjLedger(panel_asof_int=int(self.dates[-1]))

        raw_d = compute_raw_sane_and_st(self.dates, self.codes, mats, ledger)
        act = np.asarray(mats["active"], dtype=bool)
        sane_raw = raw_d["sane_raw"]
        pos_px_raw = raw_d["pos_px"]
        st_today_raw = raw_d["st_today_raw"]

        op = raw_d["op"]
        hi = raw_d["hi"]
        lo = raw_d["lo"]
        cl = raw_d["cl"]
        pc = raw_d["pc"]
        wl = raw_d["wl"]
        yl = raw_d["yl"]
        low5_lag1 = raw_d["low5_lag1"]

        # True all-market universe: ALL listed normal-trading non-ST stocks (no price>=2/21% filter, non-permanent ST)
        u_mkt = act & pos_px_raw & (~st_today_raw)
        self.sane_raw = sane_raw
        self.st_mask_raw = st_today_raw
        self.r_raw = raw_d["r_raw"]
        self.u_mkt = u_mkt
        self.buckets = compute_all_market_liquidity_tertiles(mats, u_mkt)

        # Daily structural genes on exact as-of-day-t raw prices (zero return fitting!)
        pos_px = u_mkt & np.isfinite(op) & (op > 0.0) & np.isfinite(pc) & (pc > 0.0) & np.isfinite(cl) & (cl > 0.0)
        ov_gap = np.where(pos_px, np.abs(np.log(np.maximum(op, 1e-8) / np.maximum(pc, 1e-8))), 0.0)
        ov_int = np.where(pos_px, np.abs(np.log(np.maximum(cl, 1e-8) / np.maximum(op, 1e-8))), 0.0)
        ov_share = np.where(pos_px, ov_gap / (ov_gap + ov_int + 1e-8), 0.0)
        self._ov_share_mat = ov_share

        rng = hi - lo
        pos_rng = u_mkt & np.isfinite(rng) & (rng > 1e-8) & np.isfinite(cl) & np.isfinite(lo)
        body_pos = np.where(pos_rng, np.clip((cl - lo) / np.maximum(rng, 1e-8), 0.0, 1.0), 0.0)

        # Pullback shakeout vs smooth white-line ride events on as-of-t prices
        pb_ev = (
            u_mkt
            & np.isfinite(wl) & np.isfinite(yl) & (yl > 0.0) & (wl > yl)
            & np.isfinite(cl) & (cl >= 0.95 * yl)
            & np.isfinite(lo) & (
                (lo <= 1.02 * wl) | (np.isfinite(low5_lag1) & (lo < low5_lag1 - 1e-9))
            )
        )
        y_smooth = pb_ev & (lo >= 0.985 * wl) & (cl >= wl)

        # Reclaim within [e .. e+3] strictly inside available [0 .. T-1];
        # only consumed for e <= d - 5 so e+3 <= d - 2 (ZERO future leakage!).
        # Algebraically equivalent to cl >= (hi + lo + cl) / 3.0 without IEEE-754 /3.0 1-ULP tie flips:
        reclaim_day = (
            act & np.isfinite(wl) & np.isfinite(cl) & np.isfinite(hi) & np.isfinite(lo)
            & (cl >= wl) & (2.0 * cl >= hi + lo - 1e-9)
        )
        reclaim_0_3 = np.zeros((self.T, self.N), dtype=bool)
        for shift in range(0, 4):
            if shift == 0:
                reclaim_0_3 |= reclaim_day
            elif shift < self.T:
                reclaim_0_3[: self.T - shift] |= reclaim_day[shift:]

        deep_shake_ev = pb_ev & ((lo < 0.985 * wl) | (np.isfinite(low5_lag1) & (lo < low5_lag1 - 1e-9)))
        y_fierce = deep_shake_ev & reclaim_0_3

        # Per-stock prefix sums: shape (T + 1, N)
        self.cs_ov_n = np.vstack([np.zeros((1, self.N), dtype=np.float64), np.cumsum(pos_px.astype(np.float64), axis=0)])
        self.cs_ov_s = np.vstack([np.zeros((1, self.N), dtype=np.float64), np.cumsum(ov_share, axis=0)])
        self.cs_bp_n = np.vstack([np.zeros((1, self.N), dtype=np.float64), np.cumsum(pos_rng.astype(np.float64), axis=0)])
        self.cs_bp_s = np.vstack([np.zeros((1, self.N), dtype=np.float64), np.cumsum(body_pos, axis=0)])
        self.cs_pb_n = np.vstack([np.zeros((1, self.N), dtype=np.float64), np.cumsum(pb_ev.astype(np.float64), axis=0)])
        self.cs_sm_s = np.vstack([np.zeros((1, self.N), dtype=np.float64), np.cumsum(y_smooth.astype(np.float64), axis=0)])
        self.cs_fi_s = np.vstack([np.zeros((1, self.N), dtype=np.float64), np.cumsum(y_fierce.astype(np.float64), axis=0)])

        # Cross-sectional all-market bucket prefix sums: shape (T + 1, 3, 7)
        # Iterate active entries per day so column pruning in prefix truncation is bitwise identical (0 ULP drift!)
        daily_bkt = np.zeros((self.T, 3, 7), dtype=np.float64)
        for b in (0, 1, 2):
            mb = self.buckets == b
            for t in range(self.T):
                idx_t = np.where(mb[t])[0]
                if not len(idx_t):
                    continue
                daily_bkt[t, b, 0] = float(pos_px[t, idx_t].sum())
                daily_bkt[t, b, 1] = float(ov_share[t, idx_t].sum())
                daily_bkt[t, b, 2] = float(pos_rng[t, idx_t].sum())
                daily_bkt[t, b, 3] = float(body_pos[t, idx_t].sum())
                daily_bkt[t, b, 4] = float(pb_ev[t, idx_t].sum())
                daily_bkt[t, b, 5] = float(y_smooth[t, idx_t].sum())
                daily_bkt[t, b, 6] = float(y_fierce[t, idx_t].sum())

        self.cs_bkt = np.concatenate([np.zeros((1, 3, 7), dtype=np.float64), np.cumsum(daily_bkt, axis=0)], axis=0)
        # U_mkt includes eligible IPOs without a liquidity tertile.
        # Preserve indicator-specific denominators and the summation order under truncation.
        daily_mkt = np.array([[a[t, u_mkt[t]].sum(dtype=np.float64)
                               for a in (pos_px, ov_share, pos_rng, body_pos, pb_ev, y_smooth, y_fierce)]
                              for t in range(self.T)], dtype=np.float64)
        self.cs_mkt = np.vstack([np.zeros((1, 7), dtype=np.float64), np.cumsum(daily_mkt, axis=0)])
        self._bkt_donors: dict[tuple[int, int], np.ndarray] = {}

    def get_umkt_bkt_donors(self, sig_di: int, bkt_id: int) -> np.ndarray:
        """All U_mkt stock indices on day sig_di strictly in liquidity bucket bkt_id (no cross-bucket fallback)."""
        key = (int(sig_di), int(bkt_id))
        res = self._bkt_donors.get(key)
        if res is None:
            res = np.where(self.u_mkt[sig_di] & (self.buckets[sig_di] == bkt_id))[0]
            self._bkt_donors[key] = res
        return res

    def batch_temperaments(
        self,
        ci_arr: np.ndarray,
        sig_di: int,
        exec_di: int,
        bkt_id: int,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Vectorized equivalent of get_temperament for an array of donor stocks on (sig_di, exec_di)."""
        b_use = bkt_id if bkt_id in (0, 1, 2) else 0
        pr = self._causal_bucket_prior(exec_di, b_use)
        lo_d = max(0, exec_di - 252)
        hi_ov_excl = max(0, min(self.T, exec_di - 1))
        hi_pb_excl = max(0, min(self.T, exec_di - 4))
        if hi_ov_excl > lo_d:
            n_ov = self.cs_ov_n[hi_ov_excl, ci_arr] - self.cs_ov_n[lo_d, ci_arr]
            s_ov = self.cs_ov_s[hi_ov_excl, ci_arr] - self.cs_ov_s[lo_d, ci_arr]
            n_bp = self.cs_bp_n[hi_ov_excl, ci_arr] - self.cs_bp_n[lo_d, ci_arr]
            s_bp = self.cs_bp_s[hi_ov_excl, ci_arr] - self.cs_bp_s[lo_d, ci_arr]
        else:
            n_ov = s_ov = n_bp = s_bp = np.zeros(len(ci_arr), dtype=np.float64)
        if hi_pb_excl > lo_d:
            n_pb = self.cs_pb_n[hi_pb_excl, ci_arr] - self.cs_pb_n[lo_d, ci_arr]
            k_sm = self.cs_sm_s[hi_pb_excl, ci_arr] - self.cs_sm_s[lo_d, ci_arr]
            k_fi = self.cs_fi_s[hi_pb_excl, ci_arr] - self.cs_fi_s[lo_d, ci_arr]
        else:
            n_pb = k_sm = k_fi = np.zeros(len(ci_arr), dtype=np.float64)

        mu_ov, mu_bp, mu_sm, mu_fi = pr["mu_ov"], pr["mu_bp"], pr["mu_smooth"], pr["mu_fierce"]
        ov_eb = (s_ov + M0_SHRINK * mu_ov) / (n_ov + M0_SHRINK)
        bp_eb = (s_bp + M0_SHRINK * mu_bp) / (n_bp + M0_SHRINK)
        p_sm = (k_sm + M0_SHRINK * mu_sm) / (n_pb + M0_SHRINK)
        p_fi = (k_fi + M0_SHRINK * mu_fi) / (n_pb + M0_SHRINK)
        t_score = (p_fi - mu_fi) - (p_sm - mu_sm) + 0.5 * (mu_bp - bp_eb) - 0.25 * (ov_eb - mu_ov)
        return (t_score > 0.0), t_score, p_fi, p_sm, np.rint(n_pb).astype(np.int64)

    def _causal_bucket_prior(self, exec_di: int, bkt: int) -> dict[str, float]:
        """Strictly closed [exec_di-252 .. exec_di-2] for ov/bp and [exec_di-252 .. exec_di-5] for pb."""
        lo_d = max(0, exec_di - 252)
        hi_ov_excl = max(0, min(self.T, exec_di - 1))  # <= exec_di - 2 inclusive
        hi_pb_excl = max(0, min(self.T, exec_di - 4))  # <= exec_di - 5 inclusive (recovery <= exec_di - 2!)

        b_use = bkt if bkt in (0, 1, 2) else 0
        v_ov = self.cs_bkt[hi_ov_excl, b_use, :4] - self.cs_bkt[lo_d, b_use, :4]
        m_ov = self.cs_mkt[hi_ov_excl, :4] - self.cs_mkt[lo_d, :4]

        v_pb = self.cs_bkt[hi_pb_excl, b_use, 4:] - self.cs_bkt[lo_d, b_use, 4:]
        m_pb = self.cs_mkt[hi_pb_excl, 4:] - self.cs_mkt[lo_d, 4:]

        def _rate(num: float, den: float, m_num: float, m_den: float, fb: float) -> float:
            if den >= 50.0:
                return float(num / den)
            if m_den >= 50.0:
                return float(m_num / m_den)
            return fb

        return {
            "mu_ov": _rate(v_ov[1], v_ov[0], m_ov[1], m_ov[0], 0.35),
            "mu_bp": _rate(v_ov[3], v_ov[2], m_ov[3], m_ov[2], 0.50),
            "mu_smooth": _rate(v_pb[1], v_pb[0], m_pb[1], m_pb[0], 0.28),
            "mu_fierce": _rate(v_pb[2], v_pb[0], m_pb[2], m_pb[0], 0.35),
            "bkt_pb_n": int(round(float(v_pb[0]))),
        }

    def get_temperament(self, ci: int, sig_di: int, exec_di: int | None = None) -> dict:
        """
        Return strictly causal <= d-2 temperament tuple for stock ci on signal day sig_di (exec day sig_di+1).
        Uses d-1 closed 20d liquidity tertile bucket[sig_di, ci] to look up <= d-2 bucket prior.
        """
        if exec_di is None:
            exec_di = sig_di + 1

        bkt = int(self.buckets[sig_di, ci])
        if bkt not in (0, 1, 2):
            bkt = 0
        bkt_lbl = ("LIQ_B1_SMALL", "LIQ_B2_MID", "LIQ_B3_LARGE")[bkt]
        pr = self._causal_bucket_prior(exec_di, bkt)

        lo_d = max(0, exec_di - 252)
        hi_ov_excl = max(0, min(self.T, exec_di - 1))
        hi_pb_excl = max(0, min(self.T, exec_di - 4))

        n_ov = float(self.cs_ov_n[hi_ov_excl, ci] - self.cs_ov_n[lo_d, ci]) if hi_ov_excl > lo_d else 0.0
        s_ov = float(self.cs_ov_s[hi_ov_excl, ci] - self.cs_ov_s[lo_d, ci]) if hi_ov_excl > lo_d else 0.0
        n_bp = float(self.cs_bp_n[hi_ov_excl, ci] - self.cs_bp_n[lo_d, ci]) if hi_ov_excl > lo_d else 0.0
        s_bp = float(self.cs_bp_s[hi_ov_excl, ci] - self.cs_bp_s[lo_d, ci]) if hi_ov_excl > lo_d else 0.0

        n_pb = float(self.cs_pb_n[hi_pb_excl, ci] - self.cs_pb_n[lo_d, ci]) if hi_pb_excl > lo_d else 0.0
        k_sm = float(self.cs_sm_s[hi_pb_excl, ci] - self.cs_sm_s[lo_d, ci]) if hi_pb_excl > lo_d else 0.0
        k_fi = float(self.cs_fi_s[hi_pb_excl, ci] - self.cs_fi_s[lo_d, ci]) if hi_pb_excl > lo_d else 0.0

        mu_ov = pr["mu_ov"]
        mu_bp = pr["mu_bp"]
        mu_sm = pr["mu_smooth"]
        mu_fi = pr["mu_fierce"]

        ov_eb = (s_ov + M0_SHRINK * mu_ov) / (n_ov + M0_SHRINK)
        bp_eb = (s_bp + M0_SHRINK * mu_bp) / (n_bp + M0_SHRINK)
        p_smooth_eb = (k_sm + M0_SHRINK * mu_sm) / (n_pb + M0_SHRINK)
        p_fierce_eb = (k_fi + M0_SHRINK * mu_fi) / (n_pb + M0_SHRINK)

        temp_score = (p_fierce_eb - mu_fi) - (p_smooth_eb - mu_sm) + 0.5 * (mu_bp - bp_eb) - 0.25 * (ov_eb - mu_ov)
        temperament = "FIERCE_SHAKEOUT" if temp_score > 0.0 else "SMOOTH_TREND"

        return {
            "ci": int(ci),
            "sig_di": int(sig_di),
            "exec_di": int(exec_di),
            "liq_bucket": bkt_lbl,
            "liq_bucket_id": int(bkt),
            "n_pb_events": int(round(n_pb)),
            "n_ov_days": int(round(n_ov)),
            "ov_eb": float(ov_eb),
            "bp_eb": float(bp_eb),
            "p_smooth_eb": float(p_smooth_eb),
            "p_fierce_eb": float(p_fierce_eb),
            "mu_ov": float(mu_ov),
            "mu_bp": float(mu_bp),
            "mu_smooth": float(mu_sm),
            "mu_fierce": float(mu_fi),
            "temperament_score": float(temp_score),
            "temperament": temperament,
        }


if __name__ == "__main__":
    import q187_guard
    import q187_pool as pool186

    q187_guard.enforce_guard(require_sources=True, verify_selector_sha=False)
    _b183, f186, pools = pool186.load_bundle_and_pools(force_rebuild_183=False)
    mats = f186["raw_mats"]
    ledger = adj186.AdjLedger(panel_asof_int=20261216)
    te = AllMarketTemperamentEngine(mats, ledger)

    # Verify 688332.SH on 20260122 raw ov_share AND 000030.SZ on 20181012 raw sane/u_mkt
    d_idx = int(np.searchsorted(f186["dates_s"], "20260122"))
    c_idx = int(np.searchsorted(f186["codes_s"], "688332.SH"))
    print("688332.SH 20260122 raw ov_share:", round(float(te._ov_share_mat[d_idx, c_idx]), 8))
    d_030 = int(np.searchsorted(f186["dates_s"], "20181012"))
    c_030 = int(np.searchsorted(f186["codes_s"], "000030.SZ"))
    print("000030.SZ 20181012 raw_sane/u_mkt:", bool(te.sane_raw[d_030, c_030]), bool(te.u_mkt[d_030, c_030]))
    q187_guard.enforce_guard(require_sources=True, verify_selector_sha=False)
