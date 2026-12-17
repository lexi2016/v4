"""
QGQM-187 Step 2b: Streaming Minute Distillation from Local Mac Backup (STRICTLY READ-ONLY).
Stores compact compressed parquet cache under OUT_DIR/private/cache/intraday_summary_186.parquet.
Never uploads cache to Drive; enforces cache <= 1.0 GB and 0 bytes written to backup/USB.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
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

import q184_distill as dist184  # noqa: E402
import q184_usb_audit as usb_aud  # noqa: E402
import q185_distill as dist185  # noqa: E402
import q187_adj as adj186  # noqa: E402
import q187_guard  # noqa: E402
import q187_pool as pool186  # noqa: E402

CACHE_SUMMARY_PQ = OUT_DIR / "private" / "cache" / "intraday_summary_186.parquet"
CACHE_SUMMARY_CF_PQ = OUT_DIR / "private" / "cache" / "intraday_summary_186_cf.parquet"
CACHE_SUMMARY_185_PQ = OUT_DIR / "private" / "cache" / "intraday_summary_185_ref.parquet"
CACHE_META_JSON = OUT_DIR / "private" / "cache" / "intraday_summary_186.meta.json"
VOL_AUDIT_JSON = OUT_DIR / "private" / "vol_reconcile_186.json"


def causal_exit_horizon(
    ci: int,
    s: int,
    act_m: np.ndarray,
    r_raw: np.ndarray,
    lim_eff: np.ndarray,
    op_raw: np.ndarray | None = None,
    pc_raw: np.ndarray | None = None,
) -> int:
    """
    Strictly per-signal forward execution horizon for (ci, s):
    starts at min(T-1, s+21) and advances forward along stock ci's own path
    until u >= min(T-1, s+35) AND at least 10 contiguous open-tradable active
    non-limit-down bars have elapsed after s+21. Never reads any future signal s' > s.
    """
    t_max = act_m.shape[0] - 1
    if s >= t_max:
        return t_max
    u = min(t_max, int(s) + 21)
    min_u = min(t_max, int(s) + 35)
    n_tradable = 0
    while u < t_max:
        ok_u = (
            (u > 0)
            and bool(act_m[u - 1, ci])
            and bool(act_m[u, ci])
            and np.isfinite(r_raw[u, ci])
            and np.isfinite(lim_eff[u, ci])
            and (float(r_raw[u, ci]) > -float(lim_eff[u, ci]) + 0.002)
        )
        if ok_u and (op_raw is not None) and (pc_raw is not None):
            op_u = float(op_raw[u, ci])
            pc_u = float(pc_raw[u, ci])
            lv_prev = float(lim_eff[max(0, u - 1), ci])
            ok_u = np.isfinite(op_u) and np.isfinite(pc_u) and (pc_u > 0.0) and np.isfinite(lv_prev) and (op_u > pc_u * (1.0 - lv_prev + 0.002))
        if ok_u:
            n_tradable += 1
        if u >= min_u and n_tradable >= 10:
            break
        u += 1
    return int(u)


def load_backup_file_map() -> tuple[dict[int, dict[str, Path]], dict[str, Path], dict[str, Path]]:
    """Build read-only mapping exclusively from local Mac backup DATA_BACKUP_ROOT."""
    annual_map: dict[int, dict[str, Path]] = {}
    for yr, b_id in usb_aud.ANNUAL_BATCHES_2017_2025.items():
        db_path = q187_guard.BACKUP_PARQUET_BATCHES / b_id / "members.sqlite"
        con = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        rows = con.execute("SELECT code_hint, rows_rel FROM members WHERE frequency='1min' AND rows_rel IS NOT NULL").fetchall()
        con.close()
        m_yr: dict[str, Path] = {}
        for ch, rel in rows:
            tc = usb_aud._norm_ts_code_from_hint(ch)
            if tc:
                m_yr[tc] = q187_guard.BACKUP_PARQUET_BATCHES / b_id / rel
        annual_map[yr] = m_yr

    db26 = q187_guard.BACKUP_PARQUET_BATCHES / usb_aud.BATCH_2026_HIST / "members.sqlite"
    con = sqlite3.connect(f"file:{db26}?mode=ro&immutable=1", uri=True)
    rows26 = con.execute("SELECT code_hint, rows_rel FROM members WHERE frequency='1min' AND rows_rel IS NOT NULL").fetchall()
    con.close()
    hist26_map: dict[str, Path] = {}
    for ch, rel in rows26:
        tc = usb_aud._norm_ts_code_from_hint(ch)
        if tc:
            hist26_map[tc] = q187_guard.BACKUP_PARQUET_BATCHES / usb_aud.BATCH_2026_HIST / rel

    pytdx_dir = q187_guard.BACKUP_PYTDX_20261216 / "minute_pytdx"
    pytdx_map: dict[str, Path] = {}
    for p in pytdx_dir.glob("*.parquet"):
        if p.name.startswith("._"):
            continue
        tc = usb_aud._norm_ts_code_from_pytdx_name(p.stem)
        if tc:
            pytdx_map[tc] = p

    return annual_map, hist26_map, pytdx_map


def distill_day_bars_186(
    hhmm: np.ndarray,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    vol_sh: np.ndarray,
    amt_cny: np.ndarray,
) -> dict:
    """
    Strictly causal intraday checkpoint summary for one (stock, trade_date).
    Extends distill_day_bars_185 with:
      - 10:15 checkpoint (px_1015, vwap_1015, vol_1015, high_1015, low_1015, has_bar_1015)
      - Exact Key-K tail-sneak summary (14:30-15:00 volume share & high-after-14:30 indicator).
    """
    rec = dist185.distill_day_bars_185(hhmm, o, h, l, c, vol_sh, amt_cny)
    if not rec:
        return rec

    cum_v = np.cumsum(vol_sh)
    cum_a = np.cumsum(amt_cny)
    cum_hi = np.maximum.accumulate(h)
    cum_lo = np.minimum.accumulate(l)

    idx_1015 = int(np.searchsorted(hhmm, 1015, side="right")) - 1
    if idx_1015 >= 0:
        vs15 = float(cum_v[idx_1015])
        am15 = float(cum_a[idx_1015])
        px15 = float(c[idx_1015])
        hi15 = float(cum_hi[idx_1015])
        lo15 = float(cum_lo[idx_1015])
        vw15 = (am15 / vs15) if (vs15 > 0.0 and am15 > 0.0) else px15
        if not (lo15 - 1e-9 <= vw15 <= hi15 + 1e-9):
            vw15_c = float(np.sum(c[: idx_1015 + 1] * vol_sh[: idx_1015 + 1]) / vs15) if vs15 > 0.0 else px15
            vw15 = float(np.clip(vw15_c, lo15, hi15))
        has_1015 = bool(hhmm[idx_1015] == 1015)
    else:
        px15, vw15, vs15, hi15, lo15, has_1015 = np.nan, np.nan, np.nan, np.nan, np.nan, False

    rec["has_bar_1015"] = has_1015
    rec["px_1015"] = px15
    rec["vwap_1015"] = vw15
    rec["vol_1015"] = vs15
    rec["high_1015"] = hi15
    rec["low_1015"] = lo15

    # Strict [low, high]-clamped VWAPs for 186 arms (preserving untouched q185 vwap_* for B0_REF_185_A0)
    for tau_cum in (945, 1030, 1455):
        ic = int(np.searchsorted(hhmm, tau_cum, side="right")) - 1
        if ic >= 0:
            vs_c = float(cum_v[ic])
            am_c = float(cum_a[ic])
            px_c = float(c[ic])
            hi_c = float(cum_hi[ic])
            lo_c = float(cum_lo[ic])
            vw_c = (am_c / vs_c) if (vs_c > 0.0 and am_c > 0.0) else px_c
            if not (lo_c - 1e-9 <= vw_c <= hi_c + 1e-9):
                vw_fb = float(np.sum(c[: ic + 1] * vol_sh[: ic + 1]) / vs_c) if vs_c > 0.0 else px_c
                vw_c = float(np.clip(vw_fb, lo_c, hi_c))
            rec[f"_strict_vwap_{tau_cum:04d}"] = vw_c
        else:
            rec[f"_strict_vwap_{tau_cum:04d}"] = np.nan

    for tau_bar in (946, 1031, 1456):
        j0 = int(np.searchsorted(hhmm, tau_bar, side="left"))
        j1 = int(np.searchsorted(hhmm, tau_bar, side="right"))
        if j1 > j0:
            vs_b = float(np.sum(vol_sh[j0:j1]))
            am_b = float(np.sum(amt_cny[j0:j1]))
            hi_b = float(np.max(h[j0:j1]))
            lo_b = float(np.min(l[j0:j1]))
            cl_b = float(c[j1 - 1])
            vw_b = (am_b / vs_b) if (vs_b > 0.0 and am_b > 0.0) else cl_b
            if not (lo_b - 1e-9 <= vw_b <= hi_b + 1e-9):
                vw_fb = float(np.sum(c[j0:j1] * vol_sh[j0:j1]) / vs_b) if vs_b > 0.0 else cl_b
                vw_b = float(np.clip(vw_fb, lo_b, hi_b))
            rec[f"_strict_vwap_{tau_bar:04d}"] = vw_b
        else:
            rec[f"_strict_vwap_{tau_bar:04d}"] = np.nan

    # Full-day tail-sneak summary (ONLY consumed on closed Key-K days <= s-1!)
    j_1430_ge = int(np.searchsorted(hhmm, 1430, side="left"))
    j_1430_gt = int(np.searchsorted(hhmm, 1430, side="right"))
    raw_v = float(rec["raw_vol_shares"])
    v_tail = float(np.sum(vol_sh[j_1430_ge:])) if j_1430_ge < len(vol_sh) else 0.0
    tail_v_share = (v_tail / raw_v) if raw_v > 0.0 else np.nan

    hi_pre1430 = float(np.max(h[:j_1430_gt])) if j_1430_gt > 0 else np.nan
    hi_post1430 = float(np.max(h[j_1430_gt:])) if j_1430_gt < len(h) else np.nan
    is_hi_after_1430 = bool(np.isfinite(hi_post1430) and np.isfinite(hi_pre1430) and (hi_post1430 > hi_pre1430))
    hhmm_day_high = int(hhmm[int(np.argmax(h))])

    rec["tail_vol_share_1430"] = tail_v_share
    rec["is_high_after_1430"] = is_hi_after_1430
    rec["hhmm_day_high"] = hhmm_day_high

    # Exact holding-interval MFE highs (zero pre-entry / post-exit leak!)
    m_from_0946 = hhmm >= 946
    m_from_1031 = hhmm >= 1031
    m_until_1456 = hhmm <= 1456
    rec["high_from_0946"] = float(np.max(h[m_from_0946])) if m_from_0946.any() else np.nan
    rec["high_from_1031"] = float(np.max(h[m_from_1031])) if m_from_1031.any() else np.nan
    rec["high_until_1456"] = float(np.max(h[m_until_1456])) if m_until_1456.any() else np.nan
    return rec


def _proc_hist_worker_186(item: tuple[Path, dict[str, set[str]], dict[str, str]]) -> list[dict]:
    pq_path, code_dates, tc_map = item
    wanted_codes = list(code_dates.keys())
    union_dates = sorted({dt_v for dset in code_dates.values() for dt_v in dset})
    try:
        df = pd.read_parquet(pq_path, filters=[("__code", "in", wanted_codes)])
    except (ValueError, TypeError) as exc:
        print(f"predicate fallback {pq_path.name}: {exc}",flush=True)
        df = pd.read_parquet(pq_path)
        df = df[df["__code"].isin(wanted_codes)]
    if len(df) == 0:
        return []
    df = df[df["__date"].astype(str).isin(union_dates)]
    if len(df) == 0:
        return []
    wanted_str = {f"{rc_v}|{dt_v}" for rc_v, dset in code_dates.items() for dt_v in dset}
    pair_s = df["__code"].astype(str) + "|" + df["__date"].astype(str)
    sub = df[pair_s.isin(wanted_str)]
    if len(sub) == 0:
        return []

    o_col = "开盘价" if "开盘价" in sub.columns else "开盘"
    h_col = "最高价" if "最高价" in sub.columns else "最高"
    l_col = "最低价" if "最低价" in sub.columns else "最低"
    c_col = "收盘价" if "收盘价" in sub.columns else "收盘"

    hhmm_arr = dist184._hhmm_from_str_series(sub["__time"])
    sub_rc = sub["__code"].astype(str).to_numpy()
    sub_dt = sub["__date"].astype(str).to_numpy()
    o_arr = sub[o_col].to_numpy(dtype=np.float64)
    h_arr = sub[h_col].to_numpy(dtype=np.float64)
    l_arr = sub[l_col].to_numpy(dtype=np.float64)
    c_arr = sub[c_col].to_numpy(dtype=np.float64)
    v_arr = sub["成交量"].to_numpy(dtype=np.float64)
    a_arr = sub["成交额"].to_numpy(dtype=np.float64)

    order = np.lexsort((hhmm_arr, sub_dt, sub_rc))
    sub_rc = sub_rc[order]
    sub_dt = sub_dt[order]
    hhmm_arr = hhmm_arr[order]
    o_arr = o_arr[order]
    h_arr = h_arr[order]
    l_arr = l_arr[order]
    c_arr = c_arr[order]
    v_arr = v_arr[order]
    a_arr = a_arr[order]

    n = len(order)
    diff = np.empty(n, dtype=bool)
    diff[0] = True
    diff[1:] = (sub_rc[1:] != sub_rc[:-1]) | (sub_dt[1:] != sub_dt[:-1])
    starts = np.where(diff)[0]
    ends = np.empty(len(starts), dtype=np.int64)
    ends[:-1] = starts[1:]
    ends[-1] = n

    out_rows = []
    for s_i, e_i in zip(starts, ends):
        rec = distill_day_bars_186(
            hhmm_arr[s_i:e_i],
            o_arr[s_i:e_i],
            h_arr[s_i:e_i],
            l_arr[s_i:e_i],
            c_arr[s_i:e_i],
            dist185.normalize_hist_vol_shares_v2(v_arr[s_i:e_i], c_arr[s_i:e_i], a_arr[s_i:e_i]),
            a_arr[s_i:e_i],
        )
        if rec:
            rec["ts_code"] = tc_map[str(sub_rc[s_i])]
            rec["trade_date"] = str(sub_dt[s_i])
            rec["source_type"] = "hist_241"
            out_rows.append(rec)
    return out_rows


def _proc_pytdx_worker_186(item: tuple[Path, str, set[str]]) -> list[dict]:
    pq_path, tc, dt_set = item
    df = pd.read_parquet(pq_path)
    dt_s = df["trade_date"].astype(str).str.replace("-", "")
    keep = dt_s.isin(dt_set).to_numpy()
    if not keep.any():
        return []
    sub = df.iloc[keep]
    hhmm_arr = dist184._hhmm_from_str_series(sub["timestamp_local"])
    sub_dt = dt_s.to_numpy()[keep]
    o_arr = sub["open"].to_numpy(dtype=np.float64)
    h_arr = sub["high"].to_numpy(dtype=np.float64)
    l_arr = sub["low"].to_numpy(dtype=np.float64)
    c_arr = sub["close"].to_numpy(dtype=np.float64)
    v_arr = sub["volume_shares"].to_numpy(dtype=np.float64)
    a_arr = sub["amount_cny"].to_numpy(dtype=np.float64)

    order = np.lexsort((hhmm_arr, sub_dt))
    sub_dt = sub_dt[order]
    hhmm_arr = hhmm_arr[order]
    o_arr = o_arr[order]
    h_arr = h_arr[order]
    l_arr = l_arr[order]
    c_arr = c_arr[order]
    v_arr = v_arr[order]
    a_arr = a_arr[order]

    n = len(order)
    diff = np.empty(n, dtype=bool)
    diff[0] = True
    diff[1:] = sub_dt[1:] != sub_dt[:-1]
    starts = np.where(diff)[0]
    ends = np.empty(len(starts), dtype=np.int64)
    ends[:-1] = starts[1:]
    ends[-1] = n

    out_rows = []
    for s_i, e_i in zip(starts, ends):
        rec = distill_day_bars_186(
            hhmm_arr[s_i:e_i],
            o_arr[s_i:e_i],
            h_arr[s_i:e_i],
            l_arr[s_i:e_i],
            c_arr[s_i:e_i],
            v_arr[s_i:e_i],
            a_arr[s_i:e_i],
        )
        if rec:
            rec["ts_code"] = tc
            rec["trade_date"] = str(sub_dt[s_i])
            rec["source_type"] = "pytdx_240"
            out_rows.append(rec)
    return out_rows


def _stream_distill_keys_186(
    keys_tc_dt: set[tuple[str, str]],
    annual_map: dict[int, dict[str, Path]],
    hist26_map: dict[str, Path],
    pytdx_map: dict[str, Path],
) -> pd.DataFrame:
    tasks_hist: dict[Path, dict[str, set[str]]] = {}
    tasks_pytdx: dict[Path, tuple[str, set[str]]] = {}
    tc_from_raw: dict[str, str] = {}

    extra = {tc for tc,dt in keys_tc_dt if dt=="20261217"}
    if any(dt>"20261217" for tc,dt in keys_tc_dt):
        raise ValueError("minute source horizon")
    for tc, dt in sorted(keys_tc_dt):
        if dt=="20261217":
            continue
        yr = int(dt[:4])
        if yr <= 2025:
            pq = annual_map.get(yr, {}).get(tc)
            if pq is None:
                continue
            rc = f"{tc.split('.')[1].lower()}{tc.split('.')[0]}"
            tc_from_raw[rc] = tc
            tasks_hist.setdefault(pq, {}).setdefault(rc, set()).add(dt)
        elif dt <= "20260904":
            pq = hist26_map.get(tc)
            if pq is None:
                continue
            rc = f"{tc.split('.')[1].lower()}{tc.split('.')[0]}"
            tc_from_raw[rc] = tc
            tasks_hist.setdefault(pq, {}).setdefault(rc, set()).add(dt)
        else:
            pq = pytdx_map.get(tc)
            if pq is None:
                continue
            tasks_pytdx.setdefault(pq, (tc, set()))[1].add(dt)

    hist_items = [(pq, cd, {rc: tc_from_raw[rc] for rc in cd}) for pq, cd in tasks_hist.items()]
    pytdx_items = [(pq, tc, dset) for pq, (tc, dset) in tasks_pytdx.items()]
    print(f"  Streaming {len(hist_items)} hist parquet files + {len(pytdx_items)} pytdx files...", flush=True)

    rows_all: list[dict] = []
    with ProcessPoolExecutor(max_workers=6) as pool:
        for idx, res in enumerate(pool.map(_proc_hist_worker_186, hist_items, chunksize=4), 1):
            rows_all.extend(res)
            if idx % 100 == 0 or idx == len(hist_items):
                print(f"  [hist {idx}/{len(hist_items)}] accumulated rows={len(rows_all)}", flush=True)
        for idx, res in enumerate(pool.map(_proc_pytdx_worker_186, pytdx_items, chunksize=16), 1):
            rows_all.extend(res)
            if idx == len(pytdx_items):
                print(f"  [pytdx {idx}/{len(pytdx_items)}] total rows={len(rows_all)}", flush=True)

    if extra:
        pieces=[]
        for p in sorted((q187_guard.BACKUP_PYTDX_20261217/"minute_pytdx").glob("part-*.parquet")):
            z=pd.read_parquet(p)
            z["ts_code"]=z.code.astype(str).str.zfill(6)+"."+z.market.astype(str)
            pieces.append(z.loc[z.ts_code.isin(extra)])
        for tc,g in pd.concat(pieces).groupby("ts_code"):
            g=g.sort_values("timestamp_local")
            dt=pd.to_datetime(g.timestamp_local)
            assert dt.dt.strftime("%Y%m%d").eq("20261217").all() and dt.is_unique
            hh=(dt.dt.hour*100+dt.dt.minute).to_numpy()
            args=[g[k].to_numpy(float) for k in ("open","high","low","close","volume_raw_float64","amount_raw_float64")]
            rec=distill_day_bars_186(hh,*args)
            if rec:
                rows_all.append(dict(rec,ts_code=tc,trade_date="20261217",source_type="pytdx_increment_tail_only"))
    return pd.DataFrame(rows_all)


_STRICT_VWAP_TAUS = ("0945", "1030", "1455", "0946", "1031", "1456")


def apply_strict_vwap_186(df: pd.DataFrame) -> pd.DataFrame:
    """Promote strict [low, high]-bounded VWAPs for 186 execution/checkpoint bars."""
    if len(df) == 0:
        return df.drop(columns=[f"_strict_vwap_{t}" for t in _STRICT_VWAP_TAUS if f"_strict_vwap_{t}" in df.columns])
    out = df.copy()
    for t in _STRICT_VWAP_TAUS:
        sc = f"_strict_vwap_{t}"
        if sc in out.columns:
            out[f"vwap_{t}"] = out[sc]
            out = out.drop(columns=[sc])
    return out


def drop_strict_cols(df: pd.DataFrame) -> pd.DataFrame:
    """Drop _strict_vwap_* helper columns without altering frozen q185 VWAPs (for B0_REF_185_A0)."""
    cols = [f"_strict_vwap_{t}" for t in _STRICT_VWAP_TAUS if f"_strict_vwap_{t}" in df.columns]
    return df.drop(columns=cols) if cols else df


def enrich_causal_with_ledger_186(
    df: pd.DataFrame,
    mats: dict,
    ledger: adj186.AdjLedger,
    ev_mask: np.ndarray,
) -> pd.DataFrame:
    """
    100% pre-open corporate-action enrichment bounded strictly by ledger.panel_asof_int (20261216).
    Reuses exact logic of dist185.enrich_causal_with_ledger with bounded AdjLedger.
    """
    return dist185.enrich_causal_with_ledger(df, mats, ledger, ev_mask)


def build_and_cache_distillation_186(
    force_rebuild: bool = False,
) -> tuple[dict, dict, pd.DataFrame, pd.DataFrame, pd.DataFrame, dict, adj186.AdjLedger]:
    q187_guard.enforce_guard(require_sources=True, verify_selector_sha=False)
    src_mtime_before = {
        "backup_root": float(q187_guard.DATA_BACKUP_ROOT.stat().st_mtime),
        "batches": float(q187_guard.BACKUP_PARQUET_BATCHES.stat().st_mtime),
        "pytdx_1216": float(q187_guard.BACKUP_PYTDX_20261216.stat().st_mtime),
    }

    bundle_183, feat_186, pools = pool186.load_bundle_and_pools(force_rebuild_183=False)
    mats_183 = bundle_183["mats183"]
    d183 = bundle_183["d183"]
    dates_183 = mats_183["dates"]
    codes_183 = mats_183["codes"]

    raw_mats = feat_186["raw_mats"]
    raw_d = feat_186["raw_d"]
    dates_186 = feat_186["dates_s"]
    codes_186 = feat_186["codes_s"]
    mats_186_ledger = {
        "dates": dates_186,
        "codes": codes_186,
        "active": raw_mats["active"],
        "close": raw_mats["close"],
        "lim_eff": feat_186["lim_eff_186"],
        "volume": raw_mats["volume"],
        "amount": raw_mats["amount"],
    }

    ledger = adj186.AdjLedger(panel_asof_int=20261216)
    ev_mask_183 = dist185.compute_active_event_mask(mats_183)
    ev_mask_186 = np.zeros_like(raw_mats["active"], dtype=bool)

    cur_code_sha = q187_guard.sha256_file(Path(__file__).resolve())
    cur_pool_sha = q187_guard.sha256_file(Path(__file__).with_name("q187_pool.py"))
    cur_raw_sha = q187_guard.sha256_file(Path(__file__).with_name("q187_raw_panel.py"))
    cur_adj_sha = ledger.sha256
    inputs = {k:q187_guard.sha256_file(OUT_DIR / ("q187_"+k+".py")) for k in ("adj","pit","paths","guard")}
    inputs["financial"]=q187_guard.sha256_file(pool186.rawp.pit179.PIT_PARQUET_PATH)
    inputs["red30"]=q187_guard.sha256_file(pool186.rawp.pit179.RED30_JSON_PATH)
    if (
        CACHE_SUMMARY_PQ.exists()
        and CACHE_SUMMARY_CF_PQ.exists()
        and CACHE_SUMMARY_185_PQ.exists()
        and CACHE_META_JSON.exists()
        and not force_rebuild
    ):
        meta = json.loads(CACHE_META_JSON.read_text(encoding="utf-8"))
        if (
            meta.get("input_hashes")==inputs and meta.get("distill_py_sha256") == cur_code_sha
            and meta.get("pool_py_sha256") == cur_pool_sha
            and meta.get("raw_panel_py_sha256") == cur_raw_sha
            and meta.get("adj_json_sha256") == cur_adj_sha
            and meta.get("selector_sha256") == q187_guard.EXPECTED_SELECTOR_SHA256
        ):
            df_sum_185 = pd.read_parquet(CACHE_SUMMARY_185_PQ)
            df_sum_186_exec = pd.read_parquet(CACHE_SUMMARY_PQ)
            df_sum_186_cf = pd.read_parquet(CACHE_SUMMARY_CF_PQ)
            return bundle_183, feat_186, df_sum_185, df_sum_186_exec, df_sum_186_cf, pools, ledger

    t0 = time.monotonic()
    annual_map, hist26_map, pytdx_map = load_backup_file_map()

    # Strictly isolated key sets in (ts_code, trade_date) space:
    #   keys_185_ref: frozen B0_REF_185_A0 only
    #   keys_186_exec: pool_186_clean only, using per-signal causal_exit_horizon (zero future-signal dependence!)
    #   keys_186_cf: relaxed single-gate CF pools only
    keys_185_ref: set[tuple[str, str]] = set()
    i0_183 = int(np.searchsorted(dates_183, "20170103"))
    T_183 = len(dates_183)
    ts_185, cs_185 = np.where(pools["pool_185_clean"][i0_183:])
    ts_185 += i0_183
    for s, ci in zip(ts_185, cs_185):
        tc = str(codes_183[ci])
        kk = int(d183["keyk_idx"][s, ci])
        if kk >= 0:
            keys_185_ref.add((tc, str(dates_183[kk])))
        for u in range(max(0, int(s) - 12), min(T_183, int(s) + 23)):
            keys_185_ref.add((tc, str(dates_183[u])))

    keys_186_exec: set[tuple[str, str]] = set()
    i0_186 = int(np.searchsorted(dates_186, "20170103"))
    T_186 = len(dates_186)
    act_186 = raw_mats["active"]
    r_raw_186 = raw_d["r_raw"]
    lim_186 = feat_186["lim_eff_186"]
    ts_p, cs_p = np.where(pools["pool_186_clean"][i0_186:])
    ts_p += i0_186
    for s, ci in zip(ts_p, cs_p):
        tc = str(codes_186[ci])
        kk = int(pools["keyk_idx_186"][s, ci])
        if kk >= 0:
            keys_186_exec.add((tc, str(dates_186[kk])))
        u_end = causal_exit_horizon(
            int(ci), int(s), act_186, r_raw_186, lim_186,
            op_raw=raw_d["op"], pc_raw=raw_d["pc"],
        )
        for u in range(max(0, int(s) - 12), u_end + 1):
            keys_186_exec.add((tc, str(dates_186[u])))

    keys_186_cf: set[tuple[str, str]] = set()
    for mask_key in ("relax_s1_only", "relax_j_only", "relax_by_only", "relax_pit_only"):
        ts_c, cs_c = np.where(pools[mask_key][i0_186:])
        ts_c += i0_186
        for s, ci in zip(ts_c, cs_c):
            tc = str(codes_186[ci])
            kk = int(pools["keyk_idx_186"][s, ci])
            if kk >= 0:
                keys_186_cf.add((tc, str(dates_186[kk])))
            for u in range(max(0, int(s) - 6), min(T_186, int(s) + 12)):
                keys_186_cf.add((tc, str(dates_186[u])))

    needed_union = keys_185_ref | keys_186_exec | keys_186_cf
    print(
        f"QGQM-187 streaming distillation for {len(needed_union)} union keys "
        f"(exec186={len(keys_186_exec)}, cf186={len(keys_186_cf)}, ref185={len(keys_185_ref)})...",
        flush=True,
    )
    # Keep the old audit population in the volume check only, never in execution or labels.
    audit_keys=set()
    for name in (CACHE_SUMMARY_PQ.name,CACHE_SUMMARY_CF_PQ.name,CACHE_SUMMARY_185_PQ.name):
        old=pd.read_parquet(BASE / "private/cache" / name, columns=["ts_code","trade_date"])
        audit_keys.update(zip(old.ts_code.astype(str),old.trade_date.astype(str)))
    df1 = _stream_distill_keys_186(needed_union | audit_keys, annual_map, hist26_map, pytdx_map)

    assert not df1.duplicated(["ts_code","trade_date"]).any()
    key_pairs = list(zip(df1["ts_code"].astype(str), df1["trade_date"].astype(str)))
    m_185 = np.array([kp in keys_185_ref for kp in key_pairs], dtype=bool)
    m_exec = np.array([kp in keys_186_exec for kp in key_pairs], dtype=bool)
    m_cf = np.array([kp in keys_186_cf for kp in key_pairs], dtype=bool)

    df_sum_185 = enrich_causal_with_ledger_186(drop_strict_cols(df1.loc[m_185].copy()), mats_183, ledger, ev_mask_183)
    df_sum_186_exec = enrich_causal_with_ledger_186(apply_strict_vwap_186(df1.loc[m_exec].copy()), mats_186_ledger, ledger, ev_mask_186)
    df_sum_186_cf = enrich_causal_with_ledger_186(apply_strict_vwap_186(df1.loc[m_cf].copy()), mats_186_ledger, ledger, ev_mask_186)

    df_aud_186 = enrich_causal_with_ledger_186(apply_strict_vwap_186(df1), mats_186_ledger, ledger, ev_mask_186)
    vol_audit = dist185.run_volume_reconcile_audit(df_aud_186, mats_186_ledger)
    src_mtime_after = {
        "backup_root": float(q187_guard.DATA_BACKUP_ROOT.stat().st_mtime),
        "batches": float(q187_guard.BACKUP_PARQUET_BATCHES.stat().st_mtime),
        "pytdx_1216": float(q187_guard.BACKUP_PYTDX_20261216.stat().st_mtime),
    }
    vol_audit.update(requested_union=len(needed_union),missing_union=len(needed_union-set(key_pairs)),
                     audit_only=len(audit_keys-needed_union),missing_exec=len(keys_186_exec-set(key_pairs)))
    vol_audit["source_mtime_unchanged"] = (src_mtime_after == src_mtime_before)
    vol_audit["usb_bytes_written"] = 0
    vol_audit["source_bytes_written"] = 0
    vol_audit["adj_json_sha256"] = cur_adj_sha
    vol_audit["panel_asof_int"] = 20261216
    vol_audit["adj_historical_pit_header"] = ledger.historical_pit_header

    CACHE_SUMMARY_PQ.parent.mkdir(parents=True, exist_ok=True)
    df_sum_186_exec.to_parquet(CACHE_SUMMARY_PQ, index=False, compression="zstd")
    df_sum_186_cf.to_parquet(CACHE_SUMMARY_CF_PQ, index=False, compression="zstd")
    df_sum_185.to_parquet(CACHE_SUMMARY_185_PQ, index=False, compression="zstd")
    cache_gb = q187_guard.check_cache_size_gb(1.0)
    CACHE_META_JSON.write_text(
        json.dumps({
            "distill_py_sha256": cur_code_sha, "input_hashes": inputs,
            "pool_py_sha256": cur_pool_sha,
            "raw_panel_py_sha256": cur_raw_sha,
            "adj_py_sha256": q187_guard.sha256_file(Path(__file__).with_name("q187_adj.py")),
            "adj_json_sha256": cur_adj_sha,
            "selector_sha256": q187_guard.EXPECTED_SELECTOR_SHA256,
            "rows": int(len(df_sum_186_exec)),
            "rows_cf_186": int(len(df_sum_186_cf)),
            "rows_185_ref": int(len(df_sum_185)),
            "cache_gb": cache_gb,
            "elapsed_s": round(time.monotonic() - t0, 2),
            "generated_at_bjt": datetime.now(BJT).isoformat(),
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    VOL_AUDIT_JSON.write_text(json.dumps(vol_audit, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"QGQM-187 DISTILLED: exec={len(df_sum_186_exec)}, cf={len(df_sum_186_cf)}, ref185={len(df_sum_185)} in {time.monotonic() - t0:.2f}s; "
        f"vol_err_adj_p95={vol_audit['overall_vol_err_adj_p95']}, cache_gb={cache_gb}",
        flush=True,
    )
    q187_guard.enforce_guard(require_sources=True, verify_selector_sha=False)
    return bundle_183, feat_186, df_sum_185, df_sum_186_exec, df_sum_186_cf, pools, ledger


if __name__ == "__main__":
    build_and_cache_distillation_186(force_rebuild=True)
