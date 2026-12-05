"""ACT-126 fixed paired family using the frozen ACT-125 statistics kernel."""

from hashlib import sha256

import numpy as np

from bull_patch import STRATEGY
from stats_aggregation import (
    BLOCK_LENGTH, CONTROLS, NET_MEAN, PRIMARY, RESAMPLES, SEED, STAGE,
    _block_statistics, _calendar_index, _finite_number,
)

R5_CONTROLS = (STAGE, *CONTROLS)
FAMILY = tuple(f"{STRATEGY}_vs_{control}" for control in R5_CONTROLS)
CALENDAR_DAYS = 2431
FIXED_PAIRED_DAYS = 2394


def holm_primary(raw_p_values):
    """Apply the step-down Holm adjustment to the fixed three comparisons."""
    if set(raw_p_values) != set(FAMILY):
        raise ValueError("The fixed ACT-126 primary family contains exactly three comparisons.")
    available = []
    for name in FAMILY:
        value = raw_p_values[name]
        if value is not None:
            if not _finite_number(value) or not 0 <= value <= 1:
                raise ValueError("Raw p value must be null or in [0, 1].")
            available.append((value, name))
    adjusted = dict.fromkeys(FAMILY)
    running = 0.0
    for rank, (value, name) in enumerate(sorted(available)):
        running = max(running, min(1.0, (len(FAMILY) - rank) * value))
        adjusted[name] = running
    return adjusted


def _daily_arrays(mapping, positions):
    hit = np.full(len(positions), np.nan)
    net = np.full(len(positions), np.nan)
    for day, record in mapping.items():
        if day not in positions:
            raise ValueError("Daily statistics date is outside the fixed development calendar.")
        if record is None:
            continue
        i = positions[day]
        hit_value = record[PRIMARY]
        net_value = record["horizons"]["H5"][NET_MEAN]
        if hit_value is not None:
            if not _finite_number(hit_value) or not 0 <= hit_value <= 1:
                raise ValueError("Daily hit rate must be null or in [0, 1].")
            hit[i] = hit_value
        if net_value is not None:
            if not _finite_number(net_value):
                raise ValueError("Daily mean net return must be null or finite.")
            net[i] = net_value
    return hit, net


def compare_family(exchange_dates, daily_by_arm, fixed_common_dates):
    """Replay fixed common days on their original calendar positions."""
    calendar, positions = _calendar_index(exchange_dates)
    if len(calendar) != CALENDAR_DAYS or (calendar[0], calendar[-1]) != ("2015-01-05", "2024-12-31"):
        raise ValueError("Expected the unchanged 2,431-session ACT-125 development calendar.")
    if set(daily_by_arm) != {STRATEGY, *R5_CONTROLS}:
        raise ValueError("Expected the candidate and the three fixed ACT-125 arms.")

    fixed = tuple(fixed_common_dates)
    if len(fixed) != FIXED_PAIRED_DAYS or fixed != tuple(sorted(set(fixed))) or not set(fixed) <= positions.keys():
        raise ValueError("Expected the sorted, unique 2,394 fixed ACT-125 common days.")

    paired = np.isin(calendar, fixed)
    arrays = {name: _daily_arrays(records, positions) for name, records in daily_by_arm.items()}
    original_paired = np.isfinite(np.stack([arrays[name][0] for name in R5_CONTROLS])).all(axis=0)
    if not np.array_equal(original_paired, paired):
        raise ValueError("The supplied ACT-125 common dates do not reproduce from the frozen arms.")

    candidate_hit, candidate_net = arrays[STRATEGY]
    missing = paired & ~np.isfinite(candidate_hit)
    if missing.any():
        examples = [calendar[i] for i in np.flatnonzero(missing)[:5]]
        raise ValueError(f"Candidate loses {int(missing.sum())} fixed ACT-125 paired days: {examples}")

    starts = np.arange(0, len(calendar), BLOCK_LENGTH)
    block_sizes = np.diff(np.append(starts, len(calendar))).tolist()
    draws = np.random.Generator(np.random.PCG64(SEED)).integers(0, len(starts), size=(RESAMPLES, len(starts)))
    primary = {}
    secondary = {}
    for control, comparison in zip(R5_CONTROLS, FAMILY, strict=True):
        control_hit, control_net = arrays[control]
        daily_hit_spread = np.where(paired, candidate_hit - control_hit, np.nan)
        daily_net_spread = np.where(paired, candidate_net - control_net, np.nan)
        primary[comparison] = _block_statistics(daily_hit_spread, starts, draws, primary=True)
        result = _block_statistics(daily_net_spread, starts, draws, primary=False)
        result["coverage"] = {
            "paired_days": result["paired_days"],
            "common_primary_days": len(fixed),
            "fraction_of_common_primary_days": result["paired_days"] / len(fixed),
        }
        secondary[control] = result

    adjusted = holm_primary({name: result["p_raw"] for name, result in primary.items()})
    for name, result in primary.items():
        result["p_holm"] = adjusted[name]
    return {
        "exchange_days": len(calendar),
        "common_primary_days": len(fixed),
        "fixed_common_eval_dates": list(fixed),
        "formal_primary_family": list(FAMILY),
        "holm_m": len(FAMILY),
        "bootstrap": {
            "rng": "NumPy PCG64",
            "seed": SEED,
            "resamples": RESAMPLES,
            "block_length_exchange_dates": BLOCK_LENGTH,
            "original_block_sizes": block_sizes,
            "draw_indices_shape": list(draws.shape),
            "draw_indices_sha256_int64le": sha256(draws.astype("<i8", copy=False).tobytes(order="C")).hexdigest(),
        },
        "primary": primary,
        "secondary_mean_net_40bp_bps": secondary,
        "annualized_cumulative_approximation_reference_only": True,
    }
