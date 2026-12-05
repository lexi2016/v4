"""In-memory synthetic oracles for the inactive HK-017 contract."""
from dataclasses import dataclass
from datetime import date, datetime
import re

import numpy as np

from factors import HKT, FACTOR_NAMES, _aware, _rank, _visible, valid_hash

ACTIVATION = None
PRICE_BANDS = np.array([0.5, 10.0, 20.0, 50.0])
SOURCE_STATUSES = dict(zip(FACTOR_NAMES, ("CLEAN_READY",) * 5 + ("BLOCKED_MISSING_FEED",) * 3, strict=True))
SEATS = ("P2_B", "P2_C", "A_HARD_POOL_EQUAL", "RANGE20D_Q5_EQUAL", *FACTOR_NAMES,
         "q5_stealth_ohlcv_score", "Z_LEGACY_8_POINTS")
BLACKLIST = {
    "E1_E3": frozenset({"dynamic_exit_e1_e2_e3"}),
    "M3_05_DISTRIBUTION_RISK": frozenset({"distribution_risk_hard_veto"}),
    "P2_FLOOR_RELAX": frozenset({"p2_price_or_amount_relax"}),
    "P3": frozenset({"anchor_spike", "subsequent_low_volume_price_floor"}),
    "H20_PEAD_NDDR": frozenset({"release_event_h20_pead_nddr"}),
    "US2_PLATFORM_BREAKOUT": frozenset({"platform_breakout_trigger"}),
    "P2_TP15": frozenset({"p2_tp15_execution_exit"}),
    "US3_SINGLE_DAY_LOWER_SHADOW": frozenset({"one_day_crash", "lower_wick_trigger"}),
    "US4_PURE_LOW_RSI": frozenset({"pure_low_rsi_trigger"}),
}
SIGNATURES = dict(zip(FACTOR_NAMES, map(frozenset, (
    ("edge_ratio_windows", "raw_tick_band"),
    ("multi_day_fip_path", "penalize_single_pulse"),
    ("multi_day_clv", "body_efficiency", "amihud_asymmetry"),
    ("multi_day_volume_entropy", "penalize_single_pulse"),
    ("multi_day_giveback_slope", "weighted_entry_score"),
    ("designated_short_only", "short_turnover_ratio", "multi_day_clv"),
    ("settlement_pit", "ex_southbound", "custody_shock_penalty"),
    ("settlement_pit", "southbound_buyable_only", "flow_persistence"),
)), strict=True))


def activation_allowed(_requested=None):
    """There is no authorized natural route through this module."""
    return False


def blacklist_overlap(signature):
    signature = frozenset(signature)
    return {code: sorted(rule & signature) for code, rule in BLACKLIST.items() if rule <= signature}


def blacklist_matrix():
    matrix = []
    for factor in FACTOR_NAMES:
        signature = SIGNATURES[factor]
        matches = blacklist_overlap(signature)
        for name, rule in BLACKLIST.items():
            matrix.append({
                "factor": factor, "blacklist": name, "factor_atoms": sorted(signature),
                "required_atoms": sorted(rule), "matched_atoms": sorted(rule & signature),
                "mechanical_status": "OVERLAP_REJECT" if name in matches else "NO_STRUCTURAL_MATCH",
            })
    return matrix


def _ticker(code):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{1,5}", code):
        raise ValueError("Expected one- to five-digit HK ticker")
    return code.zfill(5)


def _score_rank(value):
    out = np.full(len(value), np.nan)
    good = np.isfinite(value)
    if good.any():
        out[good] = _rank(value[good]) / np.count_nonzero(good)
    return out


def _rank_z(value):
    ranks = _score_rank(value)
    ok = np.isfinite(ranks)
    if ok.sum() < 2 or ranks[ok].std() <= 1e-12:
        return np.full(len(value), np.nan)
    ranks[ok] = (ranks[ok] - ranks[ok].mean()) / ranks[ok].std()
    return ranks


def _residual_rank(value, design):
    ok = np.isfinite(value) & np.isfinite(design).all(axis=1)
    out = np.full(len(value), np.nan)
    if np.count_nonzero(ok) < design.shape[1] + 2:
        return out
    y = value[ok]
    y = np.clip(y, *np.quantile(y, [0.01, 0.99]))
    x = design[ok].copy()
    x[:, 1:] = (x[:, 1:] - x[:, 1:].mean(axis=0))
    scale = x[:, 1:].std(axis=0)
    if np.any(scale <= 1e-12):
        return out
    x[:, 1:] /= scale
    coeff, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
    if rank != x.shape[1] or np.std(y - x @ coeff) <= 1e-12:
        return out
    out[ok] = _rank_z(y - x @ coeff)
    return out


def _top(codes, scores):
    qualified = ((code, score) for code, score in zip(codes, scores, strict=True) if np.isfinite(score))
    return tuple(code for code, _ in sorted(qualified, key=lambda row: (-row[1], row[0]))[:5])


def rank_snapshot(rows, *, complete_authority_manifest=False, include_conditionals=False):
    """One homogeneous HKT snapshot. Missing pool-source attestation suppresses all seats."""
    if complete_authority_manifest is not True:
        return {"state": "BLOCKED_INCOMPLETE_MANIFEST", "hard_pool": (), "q5": (), "seats": {}}
    mapped = {}
    key = None
    for code, row in rows:
        if type(row.day) is not date or row.price_cutoff is None or row.financial_cutoff is None:
            raise ValueError("A dated snapshot with an attested cutoff is required")
        stamp = (row.day, row.price_cutoff, row.financial_cutoff)
        if key is not None and stamp != key:
            raise ValueError("Do not compare or fuse different information-time cohorts")
        key = stamp
        ticker = _ticker(code)
        if ticker in mapped:
            raise ValueError("Duplicate code in snapshot")
        mapped[ticker] = row
    pool = tuple(sorted(c for c, row in mapped.items() if row.hard_pool))
    available = [c for c in pool if np.isfinite(mapped[c].range_20d)]
    by_range = np.array([mapped[c].range_20d for c in available])
    q5 = tuple(c for c, p in zip(available, _score_rank(by_range), strict=True) if p > 0.8)
    matrix = np.array([mapped[c].values for c in q5], dtype=float).reshape((-1, len(FACTOR_NAMES)))
    raw = np.array([mapped[c].raw_close for c in q5])
    band = np.searchsorted(PRICE_BANDS, raw, side="left")
    gem = np.full(matrix.shape, np.nan)
    for group in np.unique(band):
        mask = band == group
        gem[mask, 0] = _score_rank(matrix[mask, 0])
    for i in range(1, len(FACTOR_NAMES)):
        gem[:, i] = _score_rank(matrix[:, i])
    other_diagnostic = gem.copy()
    for i, c in enumerate(q5):
        if mapped[c].short_designated is False:
            other_diagnostic[i, 5] = 0.5
        if mapped[c].southbound_status == "SELL_ONLY":
            other_diagnostic[i, 7] = 0.5
    proxy = np.array([mapped[c].amount_proxy for c in q5])
    log_proxy = np.log(proxy, out=np.full(len(proxy), np.nan), where=proxy > 0)
    design = np.column_stack((np.ones(len(q5)), log_proxy,
                              [mapped[c].range_20d for c in q5], [mapped[c].turnover_rate for c in q5]))
    residual = np.column_stack([_residual_rank(matrix[:, i], design) for i in range(len(FACTOR_NAMES))])
    oh = gem[:, :5].mean(axis=1)
    seats = {name: (_top(q5, gem[:, i]) if not blacklist_overlap(SIGNATURES[name]) and
                   (i < 5 or include_conditionals is True) else ())
             for i, name in enumerate(FACTOR_NAMES)}
    seats.update({
        "A_HARD_POOL_EQUAL": pool,
        "RANGE20D_Q5_EQUAL": q5,
        "RANGE20D_Q5_TOP5_OBSERVE": _top(q5, np.array([mapped[c].range_20d for c in q5])),
        "q5_stealth_ohlcv_score": _top(q5, oh),
        "P2_B": (),
        "P2_C": (),
        "Z_LEGACY_8_POINTS": _top(q5, np.array([mapped[c].legacy_z_score if mapped[c].legacy_z_score >= 55 else np.nan
                                               for c in q5])),
    })
    return {"state": "SYNTHETIC_ONLY", "hard_pool": pool, "q5": q5, "seats": seats,
            "gemini_rank": {c: gem[i] for i, c in enumerate(q5)},
            "neutral_fusion_diagnostic": {c: other_diagnostic[i] for i, c in enumerate(q5)},
            "chatgpt_rank_z": {c: residual[i] for i, c in enumerate(q5)},
            "q5_stealth_ohlcv_score": dict(zip(q5, oh, strict=True)),
            "missing_ranges": tuple(c for c in pool if c not in available)}


def legacy_status(score_row, verified_source=False):
    """Only the cleaned Z rule has a synthetic output; custody/float and fitted graph remain locked."""
    z = score_row.legacy_z_score
    return {
        "D1_PRESELECT": ("CONDITIONALLY_BLOCKED_FEED", None),
        "Z_LEGACY_8_POINTS": ("CLEAN_CANDIDATE_FOR_PK", z if verified_source is True and score_row.hard_pool and z >= 55 else None),
        "FAS_D1_ONLY": ("CONDITIONALLY_BLOCKED_FEED", None),
        "LEADLAG_R4": ("REJECT_AFTER_CLEANUP", None),
    }


@dataclass(frozen=True)
class TailObservation:
    day: date
    available_at: datetime
    source_sha256: str
    open_to_low: float


@dataclass(frozen=True)
class OutcomeBar:
    day: date
    raw_open: float
    raw_high: float
    raw_low: float
    raw_close: float
    full_path_verified: bool
    tradeable: bool
    fee_one_side: float
    edge: float
    adjusted_high: float = np.nan
    adjusted_close: float = np.nan
    action_basis_sha256: str | None = None


def nuke_threshold(anchor, cutoff, history):
    """5th-percentile loss over the last 60 prior samples, at least 40 certified samples."""
    if not _aware(cutoff) or cutoff.astimezone(HKT).date() != anchor:
        raise ValueError("Tail threshold needs an anchor-day certified cutoff")
    pool = {}
    for row in history:
        if row.day < anchor and _visible(row.available_at, row.source_sha256, row.day, cutoff):
            if row.day in pool:
                raise ValueError("Duplicate tail history date")
            if np.isfinite(row.open_to_low) and -1 < row.open_to_low <= 0:
                pool[row.day] = row.open_to_low
    eligible = [pool[d] for d in sorted(pool)[-60:]]
    return float(np.quantile(eligible, 0.05)) if len(eligible) >= 40 else np.nan


def evaluate_path(anchor, calendar, marks, *, min_one_side_slip, pre_frozen_nuke_threshold=np.nan):
    """A synthetic label oracle, aligned to T+1 close entry and later Connect close exits."""
    if anchor not in calendar.connect or not np.isfinite(min_one_side_slip) or min_one_side_slip < 0:
        raise ValueError("Unknown calendar or minimum cost")
    trade_days = tuple(d for d in calendar.connect if d > anchor)
    missing = {"H2": None, "H3": None, "H5": None, "MFE10": None, "MFE20": None,
               "next_open_to_low": None, "nuke": None}
    if not trade_days:
        return missing
    entry = trade_days[0]
    visible = {}
    for row in marks:
        if row.day not in calendar.market or row.day < entry:
            continue
        if row.day in visible:
            raise ValueError("Duplicate outcome path date")
        visible[row.day] = row

    def valid(row):
        return (row is not None and row.full_path_verified is True and row.tradeable is True
                and all(np.isfinite(x) and x > 0 for x in (row.raw_open, row.raw_high, row.raw_low, row.raw_close))
                and row.raw_low <= min(row.raw_open, row.raw_close) <= max(row.raw_open, row.raw_close) <= row.raw_high)

    def cost(row):
        if not all(np.isfinite(x) and x >= 0 for x in (row.edge, row.fee_one_side)):
            return np.nan
        return max(row.edge / 2, min_one_side_slip) + row.fee_one_side

    first = visible.get(entry)
    if not valid(first):
        return missing
    next_tail = first.raw_low / first.raw_open - 1
    missing.update(next_open_to_low=next_tail,
                   nuke=bool(next_tail <= pre_frozen_nuke_threshold) if np.isfinite(pre_frozen_nuke_threshold) else None)

    def valid_action_basis(row):
        return (valid(row) and valid_hash(row.action_basis_sha256)
                and row.action_basis_sha256 == first.action_basis_sha256
                and np.isfinite(row.adjusted_high) and np.isfinite(row.adjusted_close)
                and 0 < row.adjusted_close <= row.adjusted_high
                and np.isclose(row.adjusted_high / row.adjusted_close, row.raw_high / row.raw_close,
                               rtol=1e-8, atol=1e-10))

    if not valid_action_basis(first):
        return missing
    for h in (2, 3, 5, 10, 20):
        if len(trade_days) <= h:
            continue
        end = trade_days[h]
        path = [visible.get(d) for d in calendar.market if entry < d <= end]
        if not path or not all(valid_action_basis(b) for b in path):
            continue
        high = max(b.adjusted_high for b in path)
        peak = max(0.0, high / first.adjusted_close - 1)
        if h in (10, 20):
            missing[f"MFE{h}"] = peak
            continue
        buy, sell = cost(first), cost(path[-1])
        if not (np.isfinite(buy + sell) and max(buy, sell) < 1):
            continue
        ret = path[-1].adjusted_close * (1 - sell) / (first.adjusted_close * (1 + buy)) - 1
        missing[f"H{h}"] = {"net": ret, "touch_2pct": peak >= 0.02, "touch_5pct": peak >= 0.05}
    return missing


def net_excess(outcomes, frozen_seat, frozen_hard_pool, horizon=5):
    """Reject any incomplete frozen leg, no survivor reweighting."""
    if horizon not in (2, 3, 5):
        raise ValueError("Only three preregistered net-return horizons")
    key = f"H{horizon}"
    if not frozen_seat or not frozen_hard_pool or not set(frozen_seat) <= set(frozen_hard_pool):
        return None
    if len(set(frozen_hard_pool)) != len(frozen_hard_pool) or len(set(frozen_seat)) != len(frozen_seat):
        raise ValueError("Repeated members in frozen cohort")
    for code in frozen_hard_pool:
        mark = outcomes.get(code, {}).get(key)
        if mark is None or not np.isfinite(mark.get("net", np.nan)):
            return None
    return float(np.mean([outcomes[c][key]["net"] for c in frozen_seat])
                 - np.mean([outcomes[c][key]["net"] for c in frozen_hard_pool]))
