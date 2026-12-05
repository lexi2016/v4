"""Daily seat aggregation and paired calendar-block inference for ACT-125-R1."""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from math import isfinite
from numbers import Real
from statistics import mean, median
from typing import Mapping, Optional

import numpy as np


STAGE = "PK_TC_V1_STAGE"
CONTROLS = ("BASE_UNIVERSE_EW", "BASE_ACT117_REF")
ARMS = (STAGE, *CONTROLS)
PRIMARY = "HR_H5_40BP"
STRESS = "HR_H5_60BP"
AUXILIARY = "HR_EQ_H345_AUX"
FORMAL_TEST_NAMES = tuple(f"{STAGE}_vs_{control}" for control in CONTROLS)
HORIZONS = ("H3", "H4", "H5")
NET_MEAN = "mean_net_40bp_bps"
BLOCK_LENGTH = 20
SEED = 20261205
RESAMPLES = 9999

FILLABLE = "FILLABLE_OPEN"
MATURE = "MATURE_EXECUTABLE"
UNFILLABLE = "KNOWN_UNFILLABLE"
UNKNOWN = "UNKNOWN_TICKET"
MISSING = "DATA_MISSING"
IMMATURE = "NOT_MATURED"
UNRESOLVED = (UNKNOWN, MISSING, IMMATURE)
ENTRY_STATUSES = (FILLABLE, UNFILLABLE, UNKNOWN, MISSING)
OUTCOME_STATUSES = (MATURE, *UNRESOLVED)


@dataclass(frozen=True)
class HorizonOutcome:
    status: str
    net_40bp_bps: Optional[float] = None


@dataclass(frozen=True)
class Seat:
    entry_ticket: Optional[str]
    horizons: Mapping[str, HorizonOutcome]
    pre_entry_outcome: Optional[str] = None


def _finite_number(value):
    return isinstance(value, Real) and not isinstance(value, bool) and isfinite(value)


def _validate_seats(arm, seats):
    if arm not in ARMS:
        raise ValueError(f"Unknown arm {arm!r}")
    if not seats or (arm == STAGE and len(seats) != 5):
        raise ValueError("Supply every original seat. The stage requires exactly five.")
    for seat in seats:
        if seat.entry_ticket is None:
            if seat.pre_entry_outcome != IMMATURE or seat.horizons:
                raise ValueError("An absent entry ticket requires a seat-level NOT_MATURED outcome.")
            continue
        if seat.pre_entry_outcome is not None:
            raise ValueError("A seat with an entry ticket cannot have a pre-entry outcome.")
        if seat.entry_ticket not in ENTRY_STATUSES:
            raise ValueError(f"Unknown entry ticket {seat.entry_ticket!r}")
        if seat.entry_ticket != FILLABLE and seat.horizons:
            raise ValueError("Only a fillable entry can have a horizon outcome.")
        for horizon, outcome in seat.horizons.items():
            if horizon not in HORIZONS or outcome.status not in OUTCOME_STATUSES:
                raise ValueError("Unknown horizon or outcome")
            if outcome.status == MATURE:
                if not _finite_number(outcome.net_40bp_bps):
                    raise ValueError("Mature executable outcome requires finite net return.")
            elif outcome.net_40bp_bps is not None:
                raise ValueError("Unresolved outcomes require null net return.")


def _aggregate_horizon(seats, horizon):
    counts = Counter()
    mature_nets = []
    for seat in seats:
        if seat.entry_ticket is None:
            counts[IMMATURE] += 1
            continue
        if seat.entry_ticket != FILLABLE:
            counts[seat.entry_ticket] += 1
            continue
        outcome = seat.horizons.get(horizon)
        if outcome is None:
            counts[MISSING] += 1
            continue
        counts[outcome.status] += 1
        if outcome.status == MATURE:
            mature_nets.append(float(outcome.net_40bp_bps))

    original = len(seats)
    assessed = not any(counts[status] for status in UNRESOLVED)
    result = {
        "status_counts": {status: counts[status] for status in (MATURE, UNFILLABLE, *UNRESOLVED)},
        "hr_40bp": sum(net > 0 for net in mature_nets) / original if assessed else None,
        "matured_rate": counts[MATURE] / original,
        NET_MEAN: mean(mature_nets) if mature_nets else None,
        "median_net_40bp_bps": median(mature_nets) if mature_nets else None,
    }
    if horizon == "H5":
        result["hr_60bp"] = sum(net > 20 for net in mature_nets) / original if assessed else None
    return result


def aggregate_day(arm, original_seats):
    """Aggregate all attempted seats of an arm on one original exchange date."""
    seats = tuple(original_seats)
    _validate_seats(arm, seats)
    fillable = sum(seat.entry_ticket == FILLABLE for seat in seats)
    horizons = {horizon: _aggregate_horizon(seats, horizon) for horizon in HORIZONS}
    hit_rates = [horizons[horizon]["hr_40bp"] for horizon in HORIZONS]
    primary = horizons["H5"]["hr_40bp"]
    return {
        "attempted_seats": len(seats),
        "fillable_open_seats": fillable,
        "fillable_rate": fillable / len(seats),
        "horizons": horizons,
        PRIMARY: primary,
        "HR": primary,
        "HR_PRIMARY": primary,
        STRESS: horizons["H5"]["hr_60bp"],
        AUXILIARY: mean(hit_rates) if all(rate is not None for rate in hit_rates) else None,
    }


def _calendar_index(exchange_dates):
    calendar = tuple(exchange_dates)
    if any(date.fromisoformat(day).isoformat() != day for day in calendar):
        raise ValueError("Exchange calendar dates must use YYYY-MM-DD.")
    if any(left >= right for left, right in zip(calendar, calendar[1:])):
        raise ValueError("Exchange calendar must be strictly increasing.")
    return calendar, {day: index for index, day in enumerate(calendar)}


def _daily_arrays(by_arm, positions):
    hit_rates = np.full((len(ARMS), len(positions)), np.nan)
    mean_nets = np.full_like(hit_rates, np.nan)
    for arm_index, arm in enumerate(ARMS):
        for day, result in by_arm[arm].items():
            if day not in positions:
                raise ValueError(f"{arm} day outside ordered exchange calendar: {day}")
            hr = result[PRIMARY]
            net = result["horizons"]["H5"][NET_MEAN]
            index = positions[day]
            if hr is not None:
                if not _finite_number(hr) or not 0 <= hr <= 1:
                    raise ValueError("Daily hit rate must be null or in [0, 1].")
                hit_rates[arm_index, index] = hr
            if net is not None:
                if not _finite_number(net):
                    raise ValueError("Daily mean net must be null or finite.")
                mean_nets[arm_index, index] = net
    return hit_rates, mean_nets


def _block_statistics(spreads, starts, draws, *, primary):
    usable = np.isfinite(spreads)
    values = np.where(usable, spreads, 0)
    observations = int(usable.sum())
    block_counts = np.add.reduceat(usable.astype(np.int64), starts)
    result = {
        "estimate": None,
        "paired_days": observations,
        "usable_days_per_original_block": block_counts.tolist(),
        "bootstrap_valid_draws": 0,
        "bootstrap_zero_usable_draws": RESAMPLES,
        "ci95": None,
    }
    if primary:
        result["p_raw"] = None
    if not observations:
        return result

    estimate = float(values.sum() / observations)
    result["estimate"] = estimate
    block_values = np.add.reduceat(values, starts)
    draw_counts = block_counts[draws].sum(axis=1)
    have_data = draw_counts > 0
    valid_draws = int(have_data.sum())
    result["bootstrap_valid_draws"] = valid_draws
    result["bootstrap_zero_usable_draws"] = RESAMPLES - valid_draws
    if not valid_draws:
        return result

    sampled_sums = block_values[draws].sum(axis=1)
    sampled_means = sampled_sums[have_data] / draw_counts[have_data]
    result["ci95"] = np.percentile(sampled_means, [2.5, 97.5], method="linear").tolist()
    if primary:
        exceedances = int((np.abs(sampled_means - estimate) >= abs(estimate)).sum())
        result["p_raw"] = (exceedances + 1) / (valid_draws + 1)
    return result


def holm_primary(raw_p_values):
    """Adjust the two frozen primary tests while keeping absent p values null."""
    if set(raw_p_values) != set(FORMAL_TEST_NAMES):
        raise ValueError("Holm requires the frozen formal primary family.")
    available = []
    for name in FORMAL_TEST_NAMES:
        p_value = raw_p_values[name]
        if p_value is not None:
            if not _finite_number(p_value) or not 0 <= p_value <= 1:
                raise ValueError("Raw p value must be null or in [0, 1].")
            available.append((p_value, name))
    adjusted = dict.fromkeys(FORMAL_TEST_NAMES)
    running = 0.0
    for rank, (p_value, name) in enumerate(sorted(available)):
        running = max(running, min(1.0, (len(FORMAL_TEST_NAMES) - rank) * p_value))
        adjusted[name] = running
    return adjusted


def compare_arms(exchange_dates, by_arm):
    """Compare daily arm outputs on the original ordered exchange calendar."""
    if set(by_arm) != set(ARMS):
        raise ValueError("Supply date mappings for all three frozen arms.")
    calendar, positions = _calendar_index(exchange_dates)
    rates, mean_nets = _daily_arrays(by_arm, positions)
    common = np.isfinite(rates).all(axis=0)
    common_days = int(common.sum())

    starts = np.arange(0, len(calendar), BLOCK_LENGTH)
    block_sizes = np.diff(np.append(starts, len(calendar))).tolist()
    draws = np.empty((RESAMPLES, 0), dtype=np.int64)
    if len(starts):
        rng = np.random.Generator(np.random.PCG64(SEED))
        draws = rng.integers(0, len(starts), size=(RESAMPLES, len(starts)))

    primary = {}
    secondary = {}
    for control_index, (control, name) in enumerate(zip(CONTROLS, FORMAL_TEST_NAMES), start=1):
        daily_hr_spread = np.where(common, rates[0] - rates[control_index], np.nan)
        primary[name] = _block_statistics(daily_hr_spread, starts, draws, primary=True)
        daily_net_spread = np.where(common, mean_nets[0] - mean_nets[control_index], np.nan)
        secondary[control] = _block_statistics(daily_net_spread, starts, draws, primary=False)
        paired = secondary[control]["paired_days"]
        secondary[control]["coverage"] = {
            "paired_days": paired,
            "common_primary_days": common_days,
            "fraction_of_common_primary_days": paired / common_days if common_days else None,
        }

    adjusted = holm_primary({name: result["p_raw"] for name, result in primary.items()})
    for name, result in primary.items():
        result["p_holm"] = adjusted[name]
    return {
        "exchange_days": len(calendar),
        "common_primary_days": common_days,
        "bootstrap": {
            "rng": "NumPy PCG64",
            "seed": SEED,
            "resamples": RESAMPLES,
            "block_length_exchange_dates": BLOCK_LENGTH,
            "original_block_sizes": block_sizes,
        },
        "primary": primary,
        "secondary_mean_net_40bp_bps": secondary,
        "annualized_cumulative_approximation_reference_only": True,
    }
