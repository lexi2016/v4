"""
QGQM-187 Step 2: Candidate Pool Builder.
Unbinds QGQM-183 Track B and over-freezing weather lock; keeps ONLY:
  - Bull-trend main track (white > yellow, close >= 0.99 * yellow, ~weekly_bear, 20d key-K anchor, B1/B2)
  - Four hard daily filters (12d_S1 == 0, J < 80, bY <= +15%, strict PIT/non-ST hygiene + R1>=0.50)
  - Extreme circuit breaker ONLY: LDRate < 3.0% (no 60% cash-lock freeze).
Also emits single-gate relaxation masks for aligned counterfactual diagnostics,
and preserves exact QGQM-185 pool_185_ref for B0_REF_185_A0 zero-drift verification.
"""
from __future__ import annotations

from pathlib import Path
import sys

import numpy as np

from q187_paths import D179_DIR
from q187_paths import D180_DIR
from q187_paths import D183_DIR
from q187_paths import D184_DIR
from q187_paths import OUT_DIR, BASE

for _p in (str(OUT_DIR), str(D184_DIR), str(D183_DIR), str(D180_DIR), str(D179_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import q183_features as feat183  # noqa: E402
import q184_distill as dist184  # noqa: E402
import q187_adj as adj186  # noqa: E402
import q187_raw_panel as rawp  # noqa: E402


def compute_pools_186(
    feat_186: dict,
    bundle_183: dict | None = None,
    skip_185_ref: bool = False,
) -> dict:
    """Build QGQM-185 reference pool (for B0_REF_185_A0 only) and 100% raw-causal QGQM-187 bull pool & relax masks."""
    if (not skip_185_ref) and (bundle_183 is not None):
        pools_185 = dist184.compute_frozen_pool_184(bundle_183)
    else:
        pools_185 = {"pool_clean": None, "pool_full_last": None}

    mats = feat_186["raw_mats"]
    raw_d = feat_186["raw_d"]
    dates = feat_186["dates_s"]
    t_last = len(dates) - 1

    op = raw_d["op"]
    hi = raw_d["hi"]
    lo = raw_d["lo"]
    cl = raw_d["cl"]
    wl = raw_d["wl"]
    yl = raw_d["yl"]
    r = raw_d["r_raw"]
    sane_raw = raw_d["sane_raw"]
    st_m = raw_d["st_mask_raw"]
    A_gt = raw_d["A_gt"]
    B_gt = raw_d["B_gt"]

    wb = np.asarray(mats["weekly_bear"], dtype=bool)
    act = np.asarray(mats["active"], dtype=bool)
    is_excl = np.asarray(mats["is_excl"], dtype=bool)

    e_clean_186 = feat_186["e_clean_raw"]
    ld_rate_186 = feat_186["LDRate_186"]
    lim_eff_186 = feat_186["lim_eff_186"]
    no_melt = np.isfinite(ld_rate_186) & (ld_rate_186 < 0.030)
    ov5_186 = feat_186["overlap5_186"]
    share_rk60_186 = feat_186["share_rk60_186"]
    keyk_idx_186 = feat_186["keyk_idx_186"]
    pct_yy20_raw = feat_186["pct_yy20_raw"]
    r1_mkt_pct_raw = feat_186["r1_mkt_pct_raw"]
    b2_raw = feat_186["b2_raw"]

    by = np.where(np.isfinite(yl) & (yl > 0.0) & np.isfinite(cl), cl / yl - 1.0, np.nan)
    ret5 = np.full_like(cl, np.nan)
    cl_qfq = np.asarray(mats["close"], dtype=np.float64)
    inv_at = 1.0 / np.maximum(A_gt[5:], 1e-9)
    cl_tm5_at_t = np.round((cl_qfq[:-5] - B_gt[5:]) * inv_at, 8)
    ret5[5:] = np.where(
        act[:-5] & np.isfinite(cl_tm5_at_t) & (cl_tm5_at_t > 0.0) & np.isfinite(cl[5:]),
        cl[5:] / np.maximum(cl_tm5_at_t, 1e-8) - 1.0,
        np.nan,
    )

    bull_struct = (
        np.isfinite(wl) & np.isfinite(yl) & (yl > 0.0)
        & (wl > yl)
        & (cl >= 0.99 * yl)
        & (~wb)
    )
    vol = np.asarray(mats["volume"], dtype=np.float64)
    amt20 = np.asarray(mats["amt20"], dtype=np.float64)
    j_val = np.asarray(mats["J"], dtype=np.float64)

    has_kk = keyk_idx_186 >= 0
    rng_t = hi - lo
    pos_rng = np.isfinite(rng_t) & (rng_t > 1e-8)
    body_ratio_t = np.where(pos_rng, np.abs(cl - op) / np.maximum(rng_t, 1e-8), np.nan)
    kk_idx_safe = np.maximum(keyk_idx_186, 0)
    ci_grid = np.arange(cl.shape[1])[None, :]
    kk_vol = np.where(has_kk, vol[kk_idx_safe, ci_grid], np.nan)
    b1_raw = (
        np.isfinite(j_val) & (j_val <= 13.0)
        & np.isfinite(kk_vol) & (kk_vol > 0)
        & (vol / np.maximum(kk_vol, 1e-8) <= 0.45)
        & np.isfinite(body_ratio_t) & (body_ratio_t <= 0.45)
    )

    # Strictly 100% raw-derived B1|B2 (zero upstream QFQ mats["B1"] / mats["B2"]!)
    b12_raw = b1_raw | b2_raw
    r1_ok = np.isfinite(r1_mkt_pct_raw) & (r1_mkt_pct_raw >= 0.50)

    base_other = (
        e_clean_186
        & np.isfinite(amt20) & (amt20 >= 1.5e8)
        & np.isfinite(r) & (r > -0.06) & np.isfinite(lim_eff_186) & (r > -lim_eff_186 + 0.002)
        & np.isfinite(ret5) & (ret5 < 0.25)
        & np.isfinite(ov5_186) & (ov5_186 < 0.65)
        & np.isfinite(share_rk60_186) & (share_rk60_186 >= 0.50)
        & np.isfinite(pct_yy20_raw) & (pct_yy20_raw < 0.80)
        & bull_struct
        & has_kk
        & b12_raw
        & r1_ok
        & no_melt[:, None]
    )
    g_s1 = feat_186["s1_clean_12d"]
    g_j = np.isfinite(j_val) & (j_val < 80.0)
    g_by = np.isfinite(by) & (by <= 0.15)
    g_pit = feat_186["pit_pass_strict"]

    pool_186_clean = base_other & g_s1 & g_j & g_by & g_pit
    relax_s1_only = base_other & (~g_s1) & g_j & g_by & g_pit
    relax_j_only = base_other & g_s1 & np.isfinite(j_val) & (~g_j) & g_by & g_pit
    relax_by_only = base_other & g_s1 & g_j & (~g_by) & g_pit
    relax_pit_only = base_other & g_s1 & g_j & g_by & (~g_pit)
    j_high_band = pool_186_clean & (j_val >= 60.0)

    # Live observation pool MUST match historical pool_186_clean rules 1:1 (including amt>=45e6 & bars_seen>=60)
    pool_186_full_last = pool_186_clean[t_last].copy()

    return {
        "pool_185_clean": pools_185["pool_clean"],
        "pool_185_full_last": pools_185["pool_full_last"],
        "pool_186_clean": pool_186_clean,
        "pool_186_full_last": pool_186_full_last,
        "no_melt": no_melt,
        "bull_struct": bull_struct,
        "by_ratio": by,
        "b1_raw": b1_raw,
        "b2_raw": b2_raw,
        "b12_raw": b12_raw,
        "keyk_idx_186": keyk_idx_186,
        "LDRate_186": ld_rate_186,
        "lim_eff_186": lim_eff_186,
        "relax_s1_only": relax_s1_only,
        "relax_j_only": relax_j_only,
        "relax_by_only": relax_by_only,
        "relax_pit_only": relax_pit_only,
        "j_high_band": j_high_band,
    }


def load_bundle_and_pools(
    force_rebuild_183: bool = False,
    force_rebuild_raw: bool = False,
) -> tuple[dict, dict, dict]:
    if force_rebuild_183:
        raise ValueError("read-only reference")
    bundle_183 = load_ref()
    raw_mats = rawp.load_unfiltered_panel_186(force_rebuild=force_rebuild_raw)
    ledger = adj186.AdjLedger(panel_asof_int=20261216)
    feat_186 = rawp.compute_causal_features_from_raw_panel(raw_mats, ledger)
    pools = compute_pools_186(feat_186, bundle_183=bundle_183, skip_185_ref=False)
    return bundle_183, feat_186, pools


def load_ref():
    """Load the exact 185 reference with no 183 receipt or cache writes."""
    f=feat183
    with np.load(f.feat_mod.FEATURES_NPZ, allow_pickle=True) as z:
        m={k:z[k] for k in z.files}
    for key in ("dates","codes","names_last"):
        m[key]=m[key].astype(str)
    with np.load(f.st_mod.ST_CACHE_NPZ, allow_pickle=False) as z:
        for key in ("dates","codes"):
            assert np.array_equal(z[key].astype(str),m[key])
        st={k:z[k].astype(bool) for k in ("st_day","st_cum")}
    a=f.st_mod.apply_st_filter(m,st)
    a["lim_eff"]=f.fix_board_lim(a["lim"],a["dates"],a["codes"],st["st_day"])
    a["s1_clean_12d"],a["s1_cnt_12d_exact"]=f.compute_s1_12d_exact(a["s1"],a["active"])
    sig=f._compute_cache_sig(f.q183_guard.sha256_file(f.pit183.SRC_PARQUET),m["dates"],m["codes"])
    with np.load(f.CACHE_183_NPZ, allow_pickle=False) as z:
        assert str(z["cache_sig"][0])==sig
        d={k:z[k] for k in z.files}
    return dict(mats=m,mats183=a,st_masks=st,d183=d)
