"""
QGQM-187 Standalone Unfiltered Raw-Price Panel & Causal Feature Engine.
Eliminates ALL upstream QFQ-derived lookahead from q179_features / q183_features:
  1. Loads SELECTOR_20261216 WITHOUT `close > 0` / `low > 0` / `open > 0` / `pre_close > 0` pre-filtering
     so negative-QFQ historical trading rows (e.g. 30,462 rows like 000895.SZ in 2015-2016) are NEVER dropped.
  2. Inverts panel-end QFQ prices to exact as-of-day-t basis via AdjLedger BEFORE computing:
     - `sane_raw` (OHLC/PC >= 2.0 and |r_raw| <= 0.21)
     - `st_proxy_raw` (5% +/- limit-hit rolling 20 active bars) & `st_mask_raw`
     - `s1_raw` & `s1_clean_12d` (`close >= 0.85 * high_max60_lag1_at_t` on as-of-t basis)
     - `yy20_raw`, `pct_yy20_raw`, `anom_bar_raw`, `l2_raw`, `b2_raw`, `r1_mkt_pct_raw`
     - `weekly_bear` (computed on ALL volume > 0 weekly rows without `close > 0` drop)
     - `is_top200_gainer_raw`, `n_mkt_top200_raw`, `lim_raw`, `lim_eff_186`, `LDRate_186`, `ov5_186`, `share_rk60_186`, `keyk_idx_186`.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import time

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from q187_paths import D179_DIR
from q187_paths import D180_DIR
from q187_paths import D183_DIR
from q187_paths import OUT_DIR, BASE

for _p in (str(OUT_DIR), str(D183_DIR), str(D180_DIR), str(D179_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import q179_features as feat179  # noqa: E402
import q179_pit_fin as pit179  # noqa: E402
import q180_st as st_mod  # noqa: E402
import q183_features as feat183  # noqa: E402
import q187_pit as pit187  # noqa: E402
import q183_ref as ref183  # noqa: E402
import q187_adj as adj186  # noqa: E402
import q187_guard  # noqa: E402

RAW_PANEL_CACHE_PQ = BASE / "private" / "cache" / "raw_panel_186.parquet"
RAW_PANEL_SIDECAR_NPZ = BASE / "private" / "cache" / "raw_panel_186_sidecar.npz"
RAW_PANEL_META_JSON = BASE / "private" / "cache" / "raw_panel_186.meta.json"

RAW_SELECTOR_COLS = [
    "ts_code", "trade_date", "name", "open", "high", "low", "close", "pre_close",
    "volume", "amount", "zge_white_line", "zge_yellow_line", "J", "kdj_k", "kdj_d",
    "BBI", "brick_red_today", "didi_break_prev_low", "is_st_snapshot",
]


def _load_unfiltered_weekly(start_date: str = feat179.WEEKLY_START, stop_date: str = feat179.STOP_DATE, selector=feat179.SELECTOR_20261216, cols=None) -> pd.DataFrame:
    """Load weekly close rows WITHOUT `close > 0` pre-filtering so negative-QFQ historical weeks remain intact."""
    pf = feat179.rp.parquet.ParquetFile(str(selector))
    raw_bytes = selector.read_bytes()
    meta = json.loads(raw_bytes.split(b"\n", 1)[1])
    excl_panel = set(meta.get("excluded_symbols", []))
    codes0 = [s for s in pf.blocks[0]["key_rows"] if s.endswith((".SZ", ".SH")) and s not in excl_panel]
    add = {s for b in meta["blocks"][1:] for s in b.get("symbols", []) if s.endswith((".SZ", ".SH"))}
    allowed = pa.array(sorted((set(codes0) | add) - excl_panel))
    cols = cols or ["ts_code", "trade_date", "volume", "close"]

    def read_blk(i: int):
        with pf._file(i) as f:
            k = f.schema_arrow.names.index("trade_date")
            stats = [f.metadata.row_group(j).column(k).statistics for j in range(f.num_row_groups)]
            if stats and all(x is not None and x.has_min_max and (x.min > stop_date or x.max < start_date) for x in stats):
                return None
            b = pf.blocks[i]
            if i == 0:
                groups = [
                    j for j in range(f.num_row_groups)
                    if stats[j] is None or not stats[j].has_min_max or (stats[j].max >= start_date and stats[j].min <= stop_date)
                ]
            else:
                groups = sorted({g for s in b["key_rows"] if str(s).endswith((".SZ", ".SH")) for g in b["key_rows"][s]})
            if not groups:
                return None
            x = pf._scope(pf._align(f.read_row_groups(groups, columns=cols, use_threads=False), cols), b)
            x = x.filter(
                pc.and_(
                    pc.is_in(x["ts_code"], value_set=allowed),
                    pc.and_(pc.greater_equal(x["trade_date"], start_date), pc.less_equal(x["trade_date"], stop_date)),
                )
            )
            return x.to_pandas(ignore_metadata=True) if x.num_rows else None

    with ThreadPoolExecutor(max_workers=8) as pool:
        parts = [q for q in pool.map(read_blk, range(1, len(pf.blocks))) if q is not None and len(q)]
    base = read_blk(0)
    keys = ["ts_code", "trade_date"]
    if base is not None and parts:
        extra = pd.concat(parts, ignore_index=True).drop_duplicates(keys, keep="last")
        s = base["ts_code"].isin(extra["ts_code"].unique())
        if s.any():
            idx = base[s].set_index(keys).index.isin(extra.set_index(keys).index)
            base = base.drop(index=base.index[s][idx])
        out = pd.concat([base, extra], ignore_index=True)
    elif base is not None:
        out = base
    else:
        out = pd.concat(parts, ignore_index=True)
    out["trade_date"] = out["trade_date"].astype(str)
    return out.drop_duplicates(keys, keep="last").reset_index(drop=True)


def compute_weekly_bear_unfiltered(w_df: pd.DataFrame, dates: np.ndarray, codes: np.ndarray) -> np.ndarray:
    """Exact weekly_bear over all `volume > 0` weeks without `close > 0` pre-filtering."""
    x = w_df.loc[
        (w_df["volume"] > 0) & np.isfinite(w_df["close"]),
        ["ts_code", "trade_date", "close"],
    ].sort_values(["ts_code", "trade_date"]).copy()
    x["week"] = pd.to_datetime(x["trade_date"], format="%Y%m%d").dt.to_period("W-FRI").astype("int64")
    g = x.drop_duplicates(["ts_code", "week"], keep="last")[["ts_code", "week", "close"]].copy()
    g["weeks"] = g.groupby("ts_code", sort=False).cumcount() + 1
    for n in (20, 55, 144, 233):
        g[f"ma{n}"] = g.groupby("ts_code", sort=False)["close"].transform(lambda s, k=n: s.shift().rolling(k - 1).sum())
    sub = x.loc[x["trade_date"] >= dates[0]].merge(g.drop(columns="close"), on=["ts_code", "week"], validate="m:1")
    ma20 = (sub["ma20"] + sub["close"]) / 20.0
    ma55 = (sub["ma55"] + sub["close"]) / 55.0
    ma144 = (sub["ma144"] + sub["close"]) / 144.0
    ma233 = (sub["ma233"] + sub["close"]) / 233.0
    # Note: (maA - B)/A < (maB - B)/A <=> maA < maB for positive scale A regardless of affine shift B
    bear_val = np.where(
        sub["weeks"] >= 233,
        (ma55 < ma144) & (ma144 < ma233),
        np.where(sub["weeks"] >= 55, ma20 < ma55, False),
    )
    mat = np.full((len(dates), len(codes)), False, dtype=bool)
    di = np.searchsorted(dates, sub["trade_date"].to_numpy())
    ci = np.searchsorted(codes, sub["ts_code"].to_numpy())
    ok = (di < len(dates)) & (ci < len(codes))
    if ok.any():
        mat[di[ok], ci[ok]] = bear_val[ok]
    return mat


def compute_st_last_known_name_from_df(
    df_names: pd.DataFrame,
    dates: np.ndarray,
    codes: np.ndarray,
) -> np.ndarray:
    """
    Strictly causal non-permanent ST-name matrix:
      updates state on days where `name` is non-empty (so stocks leaving ST return to False),
      and carries forward the last known non-empty name across blank-name incremental rows.
    """
    T, N = len(dates), len(codes)
    has_name = np.zeros((T, N), dtype=bool)
    is_st = np.zeros((T, N), dtype=bool)
    if len(df_names) > 0:
        d_arr = df_names["trade_date"].astype(str).to_numpy()
        c_arr = df_names["ts_code"].astype(str).to_numpy()
        n_str = df_names["name"].fillna("").astype(str).to_numpy()
        non_empty = np.array([bool(s and s.lower() not in ("nan", "none")) for s in n_str], dtype=bool)
        if non_empty.any():
            di = np.searchsorted(dates, d_arr[non_empty])
            ci = np.searchsorted(codes, c_arr[non_empty])
            ok = (di < T) & (ci < N)
            if ok.any():
                di_v = di[ok]
                ci_v = ci[ok]
                ns_v = n_str[non_empty][ok]
                exact = (dates[di_v] == d_arr[non_empty][ok]) & (codes[ci_v] == c_arr[non_empty][ok])
                if exact.any():
                    de = di_v[exact]
                    ce = ci_v[exact]
                    nse = ns_v[exact]
                    has_name[de, ce] = True
                    st_v = np.array([bool(st_mod.ST_NAME_REGEX.search(s)) for s in nse], dtype=bool)
                    is_st[de, ce] = st_v
    out = np.zeros((T, N), dtype=bool)
    cur = np.zeros(N, dtype=bool)
    for t in range(T):
        m = has_name[t]
        if m.any():
            cur[m] = is_st[t, m]
        out[t] = cur
    return out


def _assemble_raw_mats_from_base_df(
    x_df: pd.DataFrame,
    dates: np.ndarray,
    codes: np.ndarray,
    st_day_name: np.ndarray,
    st_cum_name: np.ndarray,
    is_excl: np.ndarray,
    weekly_bear: np.ndarray,
    sig_indices: np.ndarray,
    st_last_known_name: np.ndarray | None = None,
) -> dict:
    """Compute strictly causal rolling windows on unfiltered active rows and pivot into (T, N) float64 matrices."""
    g = x_df.groupby("ci", sort=False)
    o_arr = x_df["open"].to_numpy(dtype=np.float64)
    h_arr = x_df["high"].to_numpy(dtype=np.float64)
    l_arr = x_df["low"].to_numpy(dtype=np.float64)
    c_arr = x_df["close"].to_numpy(dtype=np.float64)
    pc_arr = x_df["pre_close"].to_numpy(dtype=np.float64)
    v_arr = x_df["volume"].to_numpy(dtype=np.float64)

    bars_seen = (g.cumcount() + 1).to_numpy(dtype=np.float64)
    amt20 = g["amount"].rolling(20, min_periods=15).mean().droplevel(0).to_numpy(dtype=np.float64)
    vol_ma20_lag1 = g["volume"].rolling(20, min_periods=15).mean().droplevel(0).groupby(x_df["ci"], sort=False).shift(1).to_numpy(dtype=np.float64)
    low5_lag1 = g["low"].rolling(5, min_periods=3).min().droplevel(0).groupby(x_df["ci"], sort=False).shift(1).to_numpy(dtype=np.float64)
    high_max60_lag1 = g["high"].rolling(60, min_periods=20).max().droplevel(0).groupby(x_df["ci"], sort=False).shift(1).to_numpy(dtype=np.float64)
    tr_yuan = pd.Series(np.maximum.reduce([h_arr - l_arr, np.abs(h_arr - pc_arr), np.abs(l_arr - pc_arr)]), index=x_df.index)
    atr14_qfq = tr_yuan.groupby(x_df["ci"], sort=False).rolling(14, min_periods=10).mean().droplevel(0).to_numpy(dtype=np.float64)
    prev_amt = g["amount"].shift(1).to_numpy(dtype=np.float64)
    amt5_lag1 = g["amount"].rolling(5, min_periods=3).mean().droplevel(0).groupby(x_df["ci"], sort=False).shift(1).to_numpy(dtype=np.float64)

    upv = pd.Series(np.where(c_arr > o_arr, v_arr, 0.0), index=x_df.index)
    dnv = pd.Series(np.where(c_arr < o_arr, v_arr, 0.0), index=x_df.index)
    up20 = upv.groupby(x_df["ci"], sort=False).rolling(20, min_periods=10).sum().droplevel(0).to_numpy(dtype=np.float64)
    dn20 = dnv.groupby(x_df["ci"], sort=False).rolling(20, min_periods=10).sum().droplevel(0).to_numpy(dtype=np.float64)
    yy20_raw = np.where(dn20 > 0.0, up20 / np.maximum(dn20, 1e-12), np.nan)

    T, N = len(dates), len(codes)
    di = x_df["di"].to_numpy(dtype=np.intp)
    ci = x_df["ci"].to_numpy(dtype=np.intp)

    def piv_arr(arr: np.ndarray, fill=np.nan, dtype=np.float64) -> np.ndarray:
        m = np.full((T, N), fill, dtype=dtype)
        m[di, ci] = np.asarray(arr, dtype=dtype)
        return m

    raw_mats = {
        "dates": dates,
        "codes": codes,
        "open": piv_arr(o_arr),
        "high": piv_arr(h_arr),
        "low": piv_arr(l_arr),
        "close": piv_arr(c_arr),
        "pre_close": piv_arr(pc_arr),
        "volume": piv_arr(v_arr),
        "amount": piv_arr(x_df["amount"].to_numpy(dtype=np.float64)),
        "zge_white_line": piv_arr(x_df["zge_white_line"].to_numpy(dtype=np.float64)),
        "zge_yellow_line": piv_arr(x_df["zge_yellow_line"].to_numpy(dtype=np.float64)),
        "J": piv_arr(x_df["J"].to_numpy(dtype=np.float64)),
        "kdj_k": piv_arr(x_df["kdj_k"].to_numpy(dtype=np.float64)),
        "kdj_d": piv_arr(x_df["kdj_d"].to_numpy(dtype=np.float64)),
        "BBI": piv_arr(x_df["BBI"].to_numpy(dtype=np.float64)),
        "brick_red_today": piv_arr(x_df["brick_red_today"].to_numpy(dtype=np.float64)),
        "didi_break_prev_low": piv_arr(x_df["didi_break_prev_low"].to_numpy(dtype=np.float64)),
        "is_st_snapshot": piv_arr(x_df["is_st_snapshot"].to_numpy(dtype=np.float32), dtype=np.float32),
        "bars_seen": piv_arr(bars_seen),
        "amt20": piv_arr(amt20),
        "vol_ma20_lag1": piv_arr(vol_ma20_lag1),
        "low5_lag1": piv_arr(low5_lag1),
        "high_max60_lag1": piv_arr(high_max60_lag1),
        "atr14_qfq": piv_arr(atr14_qfq),
        "prev_amt": piv_arr(prev_amt),
        "amt5_lag1": piv_arr(amt5_lag1),
        "yy20_raw": piv_arr(yy20_raw),
    }
    act = np.zeros((T, N), dtype=bool)
    act[di, ci] = True
    raw_mats["active"] = act
    raw_mats["st_day_name"] = st_day_name
    raw_mats["st_cum_name"] = st_cum_name
    raw_mats["st_last_known_name"] = st_last_known_name if st_last_known_name is not None else st_day_name
    raw_mats["is_excl"] = is_excl
    raw_mats["weekly_bear"] = weekly_bear
    raw_mats["sig_indices"] = sig_indices
    return raw_mats


def load_unfiltered_panel_186(force_rebuild: bool = False) -> dict:
    """
    Load unfiltered daily matrices from SELECTOR_20261216 (only volume>0 & amount>0 & high>=low).
    Preserves ALL negative-QFQ historical trading rows (30,462 rows like 000895.SZ).
    Uses compact columnar zstd Parquet caching to stay well under the 1.0 GB cache cap.
    """
    q187_guard.enforce_guard(require_sources=False, verify_selector_sha=False)
    cur_code_sha = q187_guard.sha256_file(BASE / "q186_raw_panel.py")
    assert cur_code_sha == json.loads((OUT_DIR / "inputs/BASE_SHA.json").read_text())["q186_raw_panel.py"]
    if (
        RAW_PANEL_CACHE_PQ.exists()
        and RAW_PANEL_SIDECAR_NPZ.exists()
        and RAW_PANEL_META_JSON.exists()
        and not force_rebuild
    ):
        meta = json.loads(RAW_PANEL_META_JSON.read_text(encoding="utf-8"))
        if (
            meta.get("raw_panel_py_sha256") == cur_code_sha
            and meta.get("selector_sha256") == q187_guard.EXPECTED_SELECTOR_SHA256
        ):
            sc = np.load(RAW_PANEL_SIDECAR_NPZ, allow_pickle=False)
            x_df = pd.read_parquet(RAW_PANEL_CACHE_PQ)
            return _assemble_raw_mats_from_base_df(
                x_df,
                sc["dates"], sc["codes"],
                sc["st_day_name"], sc["st_cum_name"],
                sc["is_excl"], sc["weekly_bear"], sc["sig_indices"],
                st_last_known_name=(sc["st_last_known_name"] if "st_last_known_name" in sc.files else None),
            )

    raise RuntimeError("Frozen daily cache unavailable or mismatched. No upstream writes.")


def assemble_selector(selector, stop):
    df_daily = _load_unfiltered_weekly(feat179.DAILY_START, stop, selector, RAW_SELECTOR_COLS)
    df_weekly = _load_unfiltered_weekly(feat179.WEEKLY_START, stop, selector)
    valid_trade = (
        (df_daily["volume"] > 0)
        & (df_daily["amount"] > 0)
        & (df_daily["high"] >= df_daily["low"])
        & np.isfinite(df_daily["open"])
        & np.isfinite(df_daily["high"])
        & np.isfinite(df_daily["low"])
        & np.isfinite(df_daily["close"])
        & np.isfinite(df_daily["pre_close"])
    )
    x = df_daily.loc[valid_trade].sort_values(["ts_code", "trade_date"]).reset_index(drop=True).copy()
    del df_daily

    dates = np.sort(x["trade_date"].unique()).astype("U8")
    codes = np.sort(x["ts_code"].unique()).astype("U12")
    T, N = len(dates), len(codes)
    di = np.searchsorted(dates, x["trade_date"].to_numpy()).astype(np.int16)
    ci = np.searchsorted(codes, x["ts_code"].to_numpy()).astype(np.int16)

    st_day_name, st_cum_name = st_mod.compute_st_name_matrices_from_df(x[["ts_code", "trade_date", "name"]], dates, codes)
    st_last_known_name = compute_st_last_known_name_from_df(x[["ts_code", "trade_date", "name"]], dates, codes)
    excl_raw = json.loads(feat179.EXCLUSIONS_PATH.read_text(encoding="utf-8"))
    excl_set = set(excl_raw["CLEAN_EXCLUSION_SET"])
    is_excl = np.isin(codes, list(excl_set))
    weekly_bear = compute_weekly_bear_unfiltered(df_weekly, dates, codes)
    sig_indices = np.where((dates >= feat179.SIGNAL_START) & (dates <= stop))[0].astype(np.int32)
    del df_weekly

    x_cache = pd.DataFrame({
        "di": di,
        "ci": ci,
        "open": x["open"].to_numpy(dtype=np.float64),
        "high": x["high"].to_numpy(dtype=np.float64),
        "low": x["low"].to_numpy(dtype=np.float64),
        "close": x["close"].to_numpy(dtype=np.float64),
        "pre_close": x["pre_close"].to_numpy(dtype=np.float64),
        "volume": x["volume"].to_numpy(dtype=np.float64),
        "amount": x["amount"].to_numpy(dtype=np.float64),
        "zge_white_line": x["zge_white_line"].to_numpy(dtype=np.float64),
        "zge_yellow_line": x["zge_yellow_line"].to_numpy(dtype=np.float64),
        "J": x["J"].to_numpy(dtype=np.float64),
        "kdj_k": x["kdj_k"].to_numpy(dtype=np.float32),
        "kdj_d": x["kdj_d"].to_numpy(dtype=np.float32),
        "BBI": x["BBI"].to_numpy(dtype=np.float64),
        "brick_red_today": np.where(np.isfinite(x["brick_red_today"]), x["brick_red_today"], 0).astype(np.int8),
        "didi_break_prev_low": np.where(np.isfinite(x["didi_break_prev_low"]), x["didi_break_prev_low"], 0).astype(np.int8),
        "is_st_snapshot": x["is_st_snapshot"].to_numpy(dtype=np.float32),
    })
    del x

    raw_mats = _assemble_raw_mats_from_base_df(
        x_cache, dates, codes, st_day_name, st_cum_name, is_excl, weekly_bear, sig_indices,
        st_last_known_name=st_last_known_name,
    )
    del x_cache
    return raw_mats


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
        evs_cap = [(ex_d, ae, be) for ex_d, ae, be, _ in evs if ex_d <= cap]
        if not evs_cap:
            continue
        evs_cap.sort(key=lambda z: z[0], reverse=True)
        cur_a, cur_b = 1.0, 0.0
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


def compute_raw_sane_and_st(
    dates: np.ndarray,
    codes: np.ndarray,
    mats: dict,
    ledger: adj186.AdjLedger,
) -> dict:
    """
    Invert panel-end QFQ prices back to exact as-of-day-t raw prices via AdjLedger,
    and recompute `sane_raw`, `st_proxy_raw`, and unified `st_mask_raw` directly from raw prices.
    """
    dates_s = np.asarray(dates, dtype=str)
    codes_s = np.asarray(codes, dtype=str)
    act = np.asarray(mats["active"], dtype=bool)
    A_gt, B_gt = _build_qfq_affine_matrices(dates_s, codes_s, ledger)
    inv_a = 1.0 / np.maximum(A_gt, 1e-9)

    op = np.round((np.asarray(mats["open"], dtype=np.float64) - B_gt) * inv_a, 8)
    hi = np.round((np.asarray(mats["high"], dtype=np.float64) - B_gt) * inv_a, 8)
    lo = np.round((np.asarray(mats["low"], dtype=np.float64) - B_gt) * inv_a, 8)
    cl = np.round((np.asarray(mats["close"], dtype=np.float64) - B_gt) * inv_a, 8)
    pc = np.round((np.asarray(mats["pre_close"], dtype=np.float64) - B_gt) * inv_a, 8)
    wl = np.round((np.asarray(mats["zge_white_line"], dtype=np.float64) - B_gt) * inv_a, 8)
    yl = np.round((np.asarray(mats["zge_yellow_line"], dtype=np.float64) - B_gt) * inv_a, 8)
    bbi = np.round((np.asarray(mats["BBI"], dtype=np.float64) - B_gt) * inv_a, 8) if "BBI" in mats else np.full_like(cl, np.nan)
    low5_lag1 = np.round((np.asarray(mats["low5_lag1"], dtype=np.float64) - B_gt) * inv_a, 8)
    high_max60_lag1 = (
        np.round((np.asarray(mats["high_max60_lag1"], dtype=np.float64) - B_gt) * inv_a, 8)
        if "high_max60_lag1" in mats else np.full_like(cl, np.nan)
    )
    atr14_raw = (
        np.round(np.asarray(mats["atr14_qfq"], dtype=np.float64) * inv_a, 8)
        if "atr14_qfq" in mats else np.round(np.asarray(mats["atr14"], dtype=np.float64) * inv_a, 8)
    )

    r_raw = np.where(
        act & np.isfinite(cl) & np.isfinite(pc) & (pc > 0.0),
        cl / np.maximum(pc, 1e-8) - 1.0,
        np.nan,
    )
    pos_px = (
        act
        & np.isfinite(op) & np.isfinite(hi) & np.isfinite(lo) & np.isfinite(cl) & np.isfinite(pc)
        & (op > 0.0) & (hi >= lo) & (lo > 0.0) & (cl > 0.0) & (pc > 0.0)
    )
    sane_raw = (
        pos_px
        & (np.minimum.reduce([op, hi, lo, cl, pc]) >= 2.0)
        & np.isfinite(r_raw)
        & (np.abs(r_raw) <= 0.21)
    )

    at_lim5 = (np.abs(cl - hi) <= 1e-6 * np.maximum(cl, 1e-8)) | (np.abs(cl - lo) <= 1e-6 * np.maximum(cl, 1e-8))
    hit5 = pos_px & np.isfinite(r_raw) & (np.abs(r_raw) >= 0.045) & (np.abs(r_raw) <= 0.055) & at_lim5
    ov55 = pos_px & np.isfinite(r_raw) & (np.abs(r_raw) > 0.055)
    st_proxy_raw = np.zeros_like(act, dtype=bool)
    for ci in np.where(hit5.any(axis=0))[0]:
        ar = np.where(act[:, ci])[0]
        if not len(ar):
            continue
        h_cs = np.cumsum(hit5[ar, ci].astype(np.int32))
        o_cs = np.cumsum(ov55[ar, ci].astype(np.int32))
        idx_k = np.arange(len(ar))
        h_lag = np.where(idx_k >= 20, h_cs[np.maximum(0, idx_k - 20)], 0)
        o_lag = np.where(idx_k >= 20, o_cs[np.maximum(0, idx_k - 20)], 0)
        st_proxy_raw[ar, ci] = ((h_cs - h_lag) >= 1) & ((o_cs - o_lag) == 0)

    snap_raw = np.asarray(mats["is_st_snapshot"], dtype=np.float32)
    has_snap = np.isfinite(snap_raw)
    st_fallback = st_proxy_raw.copy()
    for st_k in ("st_day", "st_day_name", "st_last_known_name"):
        if st_k in mats:
            st_fallback = st_fallback | np.asarray(mats[st_k], dtype=bool)
    st_flag_raw = np.where(has_snap, snap_raw == 1.0, st_proxy_raw)
    st_today_raw = np.where(has_snap, snap_raw == 1.0, st_fallback)
    st_mask_raw = st_today_raw.copy()
    if "st_cum_name" in mats:
        st_mask_raw = st_mask_raw | np.asarray(mats["st_cum_name"], dtype=bool)

    return {
        "op": op,
        "hi": hi,
        "lo": lo,
        "cl": cl,
        "pc": pc,
        "wl": wl,
        "yl": yl,
        "bbi": bbi,
        "low5_lag1": low5_lag1,
        "high_max60_lag1": high_max60_lag1,
        "atr14_raw": atr14_raw,
        "r_raw": r_raw,
        "pos_px": pos_px,
        "sane_raw": sane_raw,
        "st_proxy_raw": st_proxy_raw,
        "st_flag_raw": st_flag_raw,
        "st_today_raw": st_today_raw,
        "st_mask_raw": st_mask_raw,
        "A_gt": A_gt,
        "B_gt": B_gt,
    }


def compute_l2_anchors_causal_raw(
    sig_indices: np.ndarray,
    active: np.ndarray,
    low_qfq: np.ndarray,
    close_qfq: np.ndarray,
    cl_raw: np.ndarray,
    yl_raw: np.ndarray,
    anom_bar: np.ndarray,
) -> dict[str, np.ndarray]:
    """
    Causal L2 anchor scanner:
      - Yellow-line hold `cl_raw[u] >= 0.995 * yl_raw[u]` evaluated strictly on day-u raw prices
        so post-u cash dividends cannot affine-distort the 0.995 threshold.
      - Cross-day min/order comparisons (`run_min_low`, `close_qfq[t] >= low_qfq[s]`, `path_min_low >= low_qfq[s]`)
        evaluated on QFQ prices (exact under positive affine shift for events > t AND split-safe across [s, t]).
    """
    T, N = active.shape
    has_anom = np.zeros((T, N), dtype=bool)
    anom_low = np.full((T, N), np.nan, dtype=np.float64)
    path_min_low = np.full((T, N), np.nan, dtype=np.float64)
    hold_low = np.zeros((T, N), dtype=bool)
    hold_yellow = np.zeros((T, N), dtype=bool)

    for t_raw in sig_indices:
        t = int(t_raw)
        best_s = np.full(N, -1, dtype=np.int32)
        run_min_low = np.full(N, np.inf, dtype=np.float64)
        run_all_yellow = np.ones(N, dtype=bool)
        p_min_l = np.full(N, np.nan, dtype=np.float64)
        p_all_yl = np.zeros(N, dtype=bool)

        for lag in range(1, 13):
            u = t - lag + 1
            u_act = active[u]
            u_low_ok = u_act & np.isfinite(low_qfq[u])
            run_min_low = np.where(u_low_ok & (low_qfq[u] < run_min_low), low_qfq[u], run_min_low)
            u_cls_ok = u_act & np.isfinite(cl_raw[u])
            u_hold_yl = (~u_act) | (u_cls_ok & np.isfinite(yl_raw[u]) & (cl_raw[u] >= 0.995 * yl_raw[u]))
            run_all_yellow = run_all_yellow & u_hold_yl

            s = t - lag
            if s < 0:
                break
            take = (best_s < 0) & anom_bar[s]
            if take.any():
                best_s = np.where(take, s, best_s)
                p_min_l = np.where(take, run_min_low, p_min_l)
                p_all_yl = np.where(take, run_all_yellow, p_all_yl)

        found = best_s >= 0
        if found.any():
            ci_f = np.where(found)[0]
            s_f = best_s[ci_f]
            alow = low_qfq[s_f, ci_f]
            ok_hold = np.isfinite(close_qfq[t, ci_f]) & np.isfinite(alow) & (close_qfq[t, ci_f] >= alow)
            ci_ok = ci_f[ok_hold]
            s_ok = s_f[ok_hold]
            has_anom[t, ci_ok] = True
            anom_low[t, ci_ok] = low_qfq[s_ok, ci_ok]
            path_min_low[t, ci_ok] = p_min_l[ci_ok]
            hold_low[t, ci_ok] = p_min_l[ci_ok] >= low_qfq[s_ok, ci_ok]
            hold_yellow[t, ci_ok] = p_all_yl[ci_ok]

    return {
        "anom_low_recent": anom_low,
        "path_min_low": path_min_low,
        "L2_FULL_PATH_KEYK_HOLD": has_anom & hold_low & hold_yellow,
    }


def compute_causal_features_from_raw_panel(
    raw_mats: dict,
    ledger: adj186.AdjLedger,
    sig_indices_override: np.ndarray | None = None,
    pit_df: pd.DataFrame | None = None,
    red30: set[str] | None = None,
    cutoff_date_str: str | None = None,
    include_pit: bool = True,
) -> dict:
    """
    Build 100% raw-price-derived causal feature matrices on raw_mats (zero q179_features QFQ derived fields!):
      s1_raw, s1_clean_12d, pct_yy20_raw, r1_mkt_pct_raw, overlap5_186, share_rk60_186,
      keyk_idx_186, LDRate_186, lim_eff_186, is_top200_gainer_raw, n_mkt_top200_raw, pit_pass_strict.
    """
    dates = np.asarray(raw_mats["dates"], dtype="U8")
    codes = np.asarray(raw_mats["codes"], dtype="U12")
    T, N = len(dates), len(codes)
    act = np.asarray(raw_mats["active"], dtype=bool)
    raw_d = compute_raw_sane_and_st(dates, codes, raw_mats, ledger)

    op = raw_d["op"]
    hi = raw_d["hi"]
    lo = raw_d["lo"]
    cl = raw_d["cl"]
    pc = raw_d["pc"]
    wl = raw_d["wl"]
    yl = raw_d["yl"]
    bbi = raw_d["bbi"]
    r_raw = raw_d["r_raw"]
    sane_raw = raw_d["sane_raw"]
    st_mask_raw = raw_d["st_mask_raw"]
    st_flag_raw = raw_d["st_flag_raw"]
    A_gt = raw_d["A_gt"]
    B_gt = raw_d["B_gt"]

    vol = np.asarray(raw_mats["volume"], dtype=np.float64)
    amt = np.asarray(raw_mats["amount"], dtype=np.float64)
    vma20 = np.asarray(raw_mats["vol_ma20_lag1"], dtype=np.float64)
    bars_seen = np.asarray(raw_mats["bars_seen"], dtype=np.float64)
    is_excl = np.asarray(raw_mats["is_excl"], dtype=bool)

    # Exact raw S1 and 12d clean S1
    rng_t = hi - lo
    up_sh_raw = np.where(np.isfinite(rng_t) & (rng_t > 1e-8), (hi - np.maximum(op, cl)) / np.maximum(rng_t, 1e-8), 0.0)
    h60 = raw_d["high_max60_lag1"]
    s1_bool = (
        act
        & np.isfinite(vma20) & (vol >= 2.0 * vma20)
        & np.isfinite(h60) & np.isfinite(cl) & (cl >= 0.85 * h60)
        & ((cl < op) | ((up_sh_raw >= 0.5) & np.isfinite(r_raw) & (r_raw <= 0.02)))
    )
    s1_raw = np.where(act & np.isfinite(vma20) & np.isfinite(h60), s1_bool.astype(np.float64), np.nan)
    s1_clean_12d, _ = feat183.compute_s1_12d_exact(s1_raw, act)

    # Raw board limit, E_mkt / E_clean, LDRate, overlap5
    is_star = np.array([str(c).startswith(("688", "689")) for c in codes])[None, :]
    is_gem = np.array([str(c).startswith(("300", "301", "302")) for c in codes])[None, :]
    lim_raw = np.where(
        st_flag_raw,
        0.05,
        np.where(is_star, 0.20, np.where(is_gem & (dates[:, None] >= "20200824"), 0.20, 0.10)),
    )
    st_today_raw = np.asarray(raw_d["st_today_raw"], dtype=bool)
    lim_eff_186 = feat183.fix_board_lim(lim_raw, dates, codes, st_today_raw)

    e_mkt_raw = act & sane_raw & (~st_mask_raw) & (amt >= 45e6) & np.isfinite(bars_seen) & (bars_seen >= 60.0)
    e_clean_raw = e_mkt_raw & (~is_excl[None, :])
    weather_186 = ref183.compute_knife1_weather_183(
        e_mkt_raw, cl, pc, hi, lo, amt, lim_eff_186, st_day=st_today_raw,
    )
    ld_rate_186 = weather_186["LDRate"]
    hi_qfq = np.asarray(raw_mats["high"], dtype=np.float64)
    lo_qfq = np.asarray(raw_mats["low"], dtype=np.float64)
    cl_qfq = np.asarray(raw_mats["close"], dtype=np.float64)
    ov5_186 = overlap_raw(hi, lo)

    if sig_indices_override is None:
        sig_idx = np.asarray(raw_mats["sig_indices"], dtype=np.int32)
    else:
        sig_idx = np.asarray(sig_indices_override, dtype=np.int32)
    t_last = T - 1
    if t_last >= 0 and t_last not in set(int(z) for z in sig_idx):
        sig_idx = np.unique(np.append(sig_idx, np.int32(t_last)))

    share_rk60_186 = feat183.compute_share_rk60(amt, e_mkt_raw, act, sig_idx)
    kk_186 = feat183.compute_earliest_keyk_20d(sig_idx, act, sane_raw, hi_qfq, lo_qfq, cl_qfq, r_raw, vol, vma20)
    keyk_idx_186 = kk_186["keyk_idx"]

    # Raw pct_yy20 & raw L2 & raw B2 & raw R1_mkt_pct
    pct_yy20_raw = feat179.cs_pct_on_mask(raw_mats["yy20_raw"], e_mkt_raw, sig_idx)
    prev_amt = np.asarray(raw_mats["prev_amt"], dtype=np.float64)
    amt5_l1 = np.asarray(raw_mats["amt5_lag1"], dtype=np.float64)
    anom_bar_raw = (
        sane_raw
        & (cl > op)
        & np.isfinite(r_raw) & (r_raw >= 0.025)
        & ((np.isfinite(prev_amt) & (amt >= 1.7 * prev_amt)) | (np.isfinite(amt5_l1) & (amt >= 1.5 * amt5_l1)))
    )
    l2_raw = compute_l2_anchors_causal_raw(
        sig_idx, act, lo_qfq, cl_qfq, cl, yl, anom_bar_raw,
    )

    op_qfq = np.asarray(raw_mats["open"], dtype=np.float64)
    inv_a1 = 1.0 / np.maximum(A_gt[1:], 1e-9)
    op_prev_at_t = np.round((op_qfq[:-1] - B_gt[1:]) * inv_a1, 8)
    cl_prev_at_t = np.round((cl_qfq[:-1] - B_gt[1:]) * inv_a1, 8)
    rng_prev = hi[:-1] - lo[:-1]
    pos_rng_prev = np.isfinite(rng_prev) & (rng_prev > 1e-8)
    star_prev = pos_rng_prev & (np.abs(cl[:-1] - op[:-1]) / np.maximum(rng_prev, 1e-8) <= 0.10)
    yin_prev = cl[:-1] < op[:-1]
    pos_rng_t = np.isfinite(rng_t) & (rng_t > 1e-8)
    clv_t = feat183.compute_clv_01(cl, hi, lo)
    b2_raw = np.zeros((T, N), dtype=bool)
    b2_raw[1:] = (
        act[:-1]
        & (yin_prev | star_prev)
        & np.isfinite(vma20[:-1]) & (vol[:-1] <= vma20[:-1])
        & np.isfinite(op_prev_at_t) & np.isfinite(cl_prev_at_t)
        & (cl[1:] > np.maximum(op_prev_at_t, cl_prev_at_t))
        & np.isfinite(vol[:-1]) & (vol[1:] >= 1.5 * vol[:-1])
        & np.isfinite(clv_t[1:]) & (clv_t[1:] >= 0.70)
        & pos_rng_t[1:]
    )

    r1_mkt_pct_raw = np.full((T, N), np.nan, dtype=np.float32)
    for t_raw in sig_idx:
        t = int(t_raw)
        # Convert column-wise (A_gt[t], B_gt[t]) to exact as-of-t basis
        inv_at_vec = 1.0 / np.maximum(A_gt[t], 1e-9)
        pmin_at_t = np.round((l2_raw["path_min_low"][t] - B_gt[t]) * inv_at_vec, 8)
        alow_at_t = np.round((l2_raw["anom_low_recent"][t] - B_gt[t]) * inv_at_vec, 8)
        ratio_low = np.round(pmin_at_t / np.maximum(alow_at_t, 1e-8), 10)

        pct_yy_f = np.where(np.isfinite(pct_yy20_raw[t]), pct_yy20_raw[t].astype(np.float64), 0.5)
        c1 = np.round(1.0 - np.abs(pct_yy_f - (2.0 / 3.0)), 10)
        c2 = np.round(
            np.where(
                l2_raw["L2_FULL_PATH_KEYK_HOLD"][t],
                1.0 + np.clip(ratio_low - 1.0, 0.0, 0.2),
                np.clip(ratio_low - 1.0, -0.5, 0.0),
            ),
            10,
        )
        c3 = (
            (cl[t] >= wl[t]).astype(np.float64)
            + b2_raw[t].astype(np.float64)
            + (cl[t] >= bbi[t]).astype(np.float64)
        )
        ef = e_mkt_raw[t]
        if ef.sum() < 5:
            continue
        p1_e = feat179.cs_rank_pct_vec(c1[ef])
        p2_e = feat179.cs_rank_pct_vec(c2[ef])
        p3_e = feat179.cs_rank_pct_vec(c3[ef])
        r1_e_raw = np.round((p1_e + p2_e + p3_e) / 3.0, 12)
        r1_e_pct = feat179.cs_rank_pct_vec(r1_e_raw)

        p1_all = feat179.eval_vs_dist(c1, c1[ef], 0.5)
        p2_all = feat179.eval_vs_dist(c2, c2[ef], 0.5)
        p3_all = feat179.eval_vs_dist(c3, c3[ef], 0.5)
        r1_all_raw = np.round((p1_all + p2_all + p3_all) / 3.0, 12)
        r1_all_pct = feat179.eval_vs_dist(r1_all_raw, r1_e_raw, 0.5)
        r1_all_pct[ef] = r1_e_pct
        r1_mkt_pct_raw[t] = r1_all_pct.astype(np.float32)

    # Raw Top200 gainer table
    is_top200_raw = np.zeros((T, N), dtype=bool)
    n_mkt_top200_raw = np.zeros(T, dtype=np.int32)
    mkt_elig = act & sane_raw & (~st_mask_raw) & (bars_seen >= 60.0) & np.isfinite(r_raw)
    for t in range(T):
        idx_m = np.where(mkt_elig[t])[0]
        n_mkt_top200_raw[t] = len(idx_m)
        if len(idx_m):
            ord_m = idx_m[np.argsort(-r_raw[t, idx_m], kind="mergesort")]
            is_top200_raw[t, ord_m[:200]] = True

    if include_pit:
        if pit_df is None or red30 is None:
            pit_df, red30 = pit179.load_frozen_pit_financials()
        if cutoff_date_str is not None and "ann_date" in pit_df.columns:
            pit_sub = pit_df[pit_df["ann_date"].astype(str) <= str(cutoff_date_str)].copy()
        else:
            pit_sub = pit_df
        pit_pass_strict = pit187.align(dates, codes, pit_sub, red30)
    else:
        pit_pass_strict = None

    return {
        "raw_mats": raw_mats,
        "raw_d": raw_d,
        "dates": dates,
        "codes": codes,
        "dates_s": dates.astype(str),
        "codes_s": codes.astype(str),
        "s1_raw": s1_raw,
        "s1_clean_12d": s1_clean_12d,
        "lim_raw": lim_raw,
        "lim_eff_186": lim_eff_186,
        "e_mkt_raw": e_mkt_raw,
        "e_clean_raw": e_clean_raw,
        "LDRate_186": ld_rate_186,
        "overlap5_186": ov5_186,
        "share_rk60_186": share_rk60_186,
        "keyk_idx_186": keyk_idx_186,
        "pct_yy20_raw": pct_yy20_raw,
        "b2_raw": b2_raw,
        "r1_mkt_pct_raw": r1_mkt_pct_raw,
        "is_top200_gainer_raw": is_top200_raw,
        "n_mkt_top200_raw": n_mkt_top200_raw,
        "prev_bar": _build_prev_valid_indices(act),
        "pit_pass_strict": pit_pass_strict,
    }


def _build_prev_valid_indices(active: np.ndarray) -> np.ndarray:
    t_len, n_cols = active.shape
    prev = np.full((t_len, n_cols), -1, dtype=np.int32)
    last = np.full(n_cols, -1, dtype=np.int32)
    for t in range(t_len):
        prev[t] = last
        last = np.where(active[t], t, last)
    return prev


if __name__ == "__main__":
    q187_guard.enforce_guard(require_sources=False, verify_selector_sha=False)
    rm = load_unfiltered_panel_186(force_rebuild=False)
    ledger = adj186.AdjLedger(panel_asof_int=20261216)
    f186 = compute_causal_features_from_raw_panel(rm, ledger)
    dates_s = f186["dates_s"]
    codes_s = f186["codes_s"]

    d_1012 = int(np.searchsorted(dates_s, "20181012"))
    c_030 = int(np.searchsorted(codes_s, "000030.SZ"))
    d_0426 = int(np.searchsorted(dates_s, "20180426"))
    d_0825 = int(np.searchsorted(dates_s, "20150825"))
    c_895 = int(np.searchsorted(codes_s, "000895.SZ"))

    print("000030.SZ 20181012 sane_raw:", bool(f186["raw_d"]["sane_raw"][d_1012, c_030]), "raw_low:", round(float(f186["raw_d"]["lo"][d_1012, c_030]), 4))
    print("000030.SZ 20180426 s1_raw:", float(f186["s1_raw"][d_0426, c_030]), "raw_cl:", round(float(f186["raw_d"]["cl"][d_0426, c_030]), 4), "raw_h60:", round(float(f186["raw_d"]["high_max60_lag1"][d_0426, c_030]), 4))
    print("000895.SZ 20150825 active:", bool(rm["active"][d_0825, c_895]), "qfq_cl:", round(float(rm["close"][d_0825, c_895]), 4), "raw_cl:", round(float(f186["raw_d"]["cl"][d_0825, c_895]), 4))
    q187_guard.enforce_guard(require_sources=False, verify_selector_sha=False)


def overlap_raw(hi,lo):
    # Use reconstructed trade-day prices rounded to the source precision.
    with np.errstate(invalid="ignore", divide="ignore"):
        return ref183.compute_overlap5_iou_strict(hi,lo,eps=0.0)
