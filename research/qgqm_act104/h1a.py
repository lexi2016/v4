"""Frozen ACT-104 H1a risk measures and daily cross-sectional estimators."""

from dataclasses import dataclass
import hashlib
from math import fsum, isfinite, sqrt
from statistics import NormalDist
from typing import NamedTuple

import numpy as np

TRADED = "TRADED"
SUSPENDED = "SUSPENDED"
DATA_UNKNOWN = "DATA_UNKNOWN"
AUTHORIZED_SOURCE_END = "AUTHORIZED_SOURCE_END"
SCORE_LOOKBACK = 60
LABEL_HORIZON = 10
COOLDOWN = 10
HAC_LAG = 10
MONTH_BLOCK_REPS = 2000
MONTH_BLOCK_SALT = "ACT104_H1A_MONTH_BOOT_V1"


@dataclass(frozen=True)
class Session:
    state: str
    close: float | None = None
    opening: float | None = None
    low: float | None = None


class Scores(NamedTuple):
    status: str
    s60: float | None = None
    rv60: float | None = None


class Label(NamedTuple):
    status: str
    l10: float | None = None


def positive(value):
    return value is not None and isfinite(value) and value > 0


def scores_at(sessions, d):
    """Stop at D. Sixty valid returns require 61 closes with no real gap."""
    closes = []
    for i in range(d, -1, -1):
        row = sessions[i]
        if row.state == SUSPENDED:
            continue
        if row.state != TRADED or not positive(row.close):
            return Scores(DATA_UNKNOWN)
        closes.append(row.close)
        if len(closes) == SCORE_LOOKBACK + 1:
            break
    if len(closes) < SCORE_LOOKBACK + 1:
        return Scores("INSUFFICIENT_VALID_RETURNS")
    returns = [after / before - 1 for after, before in zip(closes, closes[1:])]
    if not all(isfinite(r) for r in returns):
        return Scores(DATA_UNKNOWN)
    full = sqrt(fsum(r * r for r in returns) / SCORE_LOOKBACK)
    if full == 0:
        return Scores("ZERO_VAR_UNKNOWN")
    downside = sqrt(fsum(min(r, 0.0) ** 2 for r in returns) / SCORE_LOOKBACK)
    return Scores("VALID", downside, full)


def accept_sessions(candidates):
    """Yield (D, accepted, previous acceptance) for a single security."""
    last = None
    prior = -1
    for d in candidates:
        if d <= prior:
            raise ValueError("candidate sessions must be strictly increasing")
        prior = d
        accepted = last is None or d - last > COOLDOWN
        yield d, accepted, last
        if accepted:
            last = d


def label_at(sessions, d):
    if d + LABEL_HORIZON >= len(sessions):
        return Label(AUTHORIZED_SOURCE_END)
    next_day = sessions[d + 1]
    if next_day.state != TRADED or not positive(next_day.opening):
        return Label(DATA_UNKNOWN)
    lows = []
    for i in range(d + 1, d + LABEL_HORIZON + 1):
        bar = sessions[i]
        if bar.state == SUSPENDED:
            continue
        if bar.state != TRADED or not positive(bar.low):
            return Label(DATA_UNKNOWN)
        lows.append(bar.low)
    return Label("VALID", max(0.0, 1 - min(lows) / next_day.opening))


def midranks(values):
    """Assign one-based average ranks to ties."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i + 1
        while j < len(order) and values[order[j]] == values[order[i]]:
            j += 1
        rank = (i + 1 + j) / 2
        for k in range(i, j):
            ranks[order[k]] = rank
        i = j
    return ranks


def spearman(x, y):
    left, right = midranks(x), midranks(y)
    mean_rank = (len(left) + 1) / 2
    x0 = [v - mean_rank for v in left]
    y0 = [v - mean_rank for v in right]
    denom = sqrt(fsum(v * v for v in x0) * fsum(v * v for v in y0))
    return fsum(a * b for a, b in zip(x0, y0)) / denom if denom else None


def day_ic(triples):
    if len(triples) < 5:
        return "INSUFFICIENT_EVENTS", None
    s60, rv60, l10 = zip(*triples)
    left, right = spearman(s60, l10), spearman(rv60, l10)
    if left is None or right is None:
        return "CONSTANT_RANK", None
    return "VALID", (left, right, left - right)


def hac_ci(official_positions, differences):
    """Intercept-only NW with Bartlett lag 10 on the official session clock."""
    n = len(differences)
    if n < 2:
        return None
    mean = fsum(differences) / n
    residuals = {idx: value - mean for idx, value in zip(official_positions, differences, strict=True)}
    variance_numerator = fsum(r * r for r in residuals.values())
    for lag in range(1, HAC_LAG + 1):
        covariance = fsum((residuals.get(idx - lag, 0.0) * r) for idx, r in residuals.items())
        variance_numerator += 2 * (1 - lag / (HAC_LAG + 1)) * covariance
    standard_error = sqrt(max(0, variance_numerator)) / n
    bound = NormalDist().inv_cdf(0.975) * standard_error
    return [mean - bound, mean + bound]


def month_bootstrap_ci(dates, differences):
    """Sample whole nonempty natural months from valid estimate days."""
    groups = {}
    for day, value in zip(dates, differences, strict=True):
        groups.setdefault(day[:7], []).append(value)
    months = sorted(groups)
    if len(months) < 2:
        return None
    sums = np.array([fsum(groups[m]) for m in months], dtype=np.float64)
    sizes = np.array([len(groups[m]) for m in months], dtype=np.int64)
    seed = int.from_bytes(hashlib.sha256(MONTH_BLOCK_SALT.encode("utf-8")).digest(), "big")
    rng = np.random.Generator(np.random.PCG64(seed))
    indices = rng.integers(0, len(months), size=(MONTH_BLOCK_REPS, len(months)), dtype=np.int64)
    samples = sums[indices].sum(axis=1) / sizes[indices].sum(axis=1)
    return np.quantile(samples, [0.025, 0.975], method="linear").tolist()
