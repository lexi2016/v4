"""Causal ACT-107A D1 features, mutually exclusive controls and monthly drift."""
from dataclasses import dataclass

import numpy as np

SEED = 107
DERANGEMENTS = 199
PEER_GROUP_MIN = 21
MIN_SHORT = 15


def upper_shadow(tape):
    span = tape.high - tape.low
    body_top = np.maximum(tape.opening, tape.close)
    valid = ((span > 0) & (tape.low <= np.minimum(tape.opening, tape.close))
             & (body_top <= tape.high) & (tape.low > 0))
    return np.divide(tape.high - body_top, span, out=np.full_like(span, np.nan), where=valid)


def averages(values, support):
    valid = np.isfinite(values)
    counts = valid.sum(axis=0)
    means = np.divide(np.where(valid, values, 0).sum(axis=0), counts,
                      out=np.full(counts.shape, np.nan), where=counts >= support)
    return means, counts


def long_profile(values, day):
    if day < 271:
        raise ValueError("Insufficient warm-up")
    history = values[day - 271:day - 19].reshape((12, 21, values.shape[1]))
    block_values, block_days = averages(history.swapaxes(0, 1), 15)
    qualified = np.isfinite(block_values)
    profile, blocks = averages(block_values, 8)
    valid_days = np.where(qualified, block_days, 0).sum(axis=0)
    profile[valid_days < 168] = np.nan
    return profile, blocks, valid_days


def market_regimes(symbols, day):
    result = []
    for name in symbols:
        if name.startswith(("60", "00")):
            result.append("L10")
        elif name.startswith("30"):
            result.append("L20" if day >= "2020-08-24" else "L10")
        elif name.startswith("688"):
            result.append("L20")
        else:
            result.append("")
    return np.array(result)


def terciles(values, members, ids):
    ordered = members[np.lexsort((ids[members], values[members]))]
    groups = np.empty(len(ids), dtype=np.int8)
    for level, part in enumerate(np.array_split(ordered, 3), 1):
        groups[part] = level
    return groups


def risk_groups(ids, regimes, amp, amount, qualified):
    ids = np.asarray(ids)
    group_ids = np.full(len(ids), "", dtype="<U16")
    fallback = np.full(len(ids), -1, dtype=np.int8)
    groups, audit = {}, []

    def assign(name, members, level):
        group_ids[members], fallback[members] = name, level
        groups[name] = members

    eligible = qualified & np.isfinite(amp) & np.isfinite(amount)
    for regime in sorted(set(regimes) - {""}):
        members = np.flatnonzero(eligible & (regimes == regime))
        if not len(members):
            continue
        a3 = terciles(amp, members, ids)
        v3 = terciles(amount, members, ids)
        amp_groups = [members[a3[members] == a] for a in (1, 2, 3)]
        initial = [[len(part[v3[part] == v]) for v in (1, 2, 3)] for part in amp_groups]
        merge_amount = [a for a, sizes in enumerate(initial, 1) if min(sizes) < PEER_GROUP_MIN]
        merge_amp = any(len(part) < PEER_GROUP_MIN for part in amp_groups)
        audit.append({"regime": str(regime), "initial_counts": initial,
                      "merged_amount_amp_terciles": merge_amount, "merged_amp": merge_amp,
                      "regime_eligible": len(members), "regime_unknown": len(members) < PEER_GROUP_MIN})
        if len(members) < PEER_GROUP_MIN:
            continue
        if merge_amp:
            assign(str(regime), members, 2)
            continue
        for a, part in enumerate(amp_groups, 1):
            if a in merge_amount:
                assign(f"{regime}_A{a}", part, 1)
                continue
            for v in (1, 2, 3):
                assign(f"{regime}_A{a}V{v}", part[v3[part] == v], 0)
    return group_ids, fallback, groups, audit


@dataclass
class Profile:
    raw: np.ndarray
    blocks: np.ndarray
    days: np.ndarray
    group: np.ndarray
    fallback: np.ndarray
    groups: dict
    group_audit: list
    baseline: np.ndarray
    weight: np.ndarray
    prediction: np.ndarray


def settle_profile(tape, values, amplitudes, day):
    raw, blocks, days = long_profile(values, day)
    amp, _ = averages(amplitudes[day - 60:day], 60)
    amount, _ = averages(tape.amount[day - 20:day], 20)
    group, fallback, groups, audit = risk_groups(
        tape.ids, market_regimes(tape.ids, tape.dates[day]), amp, amount, np.isfinite(raw))
    baseline = np.full(len(raw), np.nan)
    for members in groups.values():
        baseline[members] = (raw[members].sum() - raw[members]) / (len(members) - 1)
    weight = np.where(np.isfinite(raw), blocks / (blocks + 12), np.nan)
    prediction = np.clip(baseline + weight * (raw - baseline), 0, 1)
    return Profile(raw, blocks, days, group, fallback, groups, audit, baseline, weight, prediction)


def derangements(size, rng):
    if size < 2:
        raise ValueError("A derangement needs at least two donors")
    identity = np.arange(size)
    output = np.empty((DERANGEMENTS, size), dtype=np.int32)
    for trial in range(DERANGEMENTS):
        # Uniform among permutations with no fixed points.
        while True:
            drawn = rng.permutation(size)
            if np.all(drawn != identity):
                output[trial] = drawn
                break
    return output


def wrong_identity(profile, members, donors):
    residuals = profile.weight[members] * (profile.raw[members] - profile.baseline[members])
    return np.clip(profile.baseline[members] + residuals[donors], 0, 1)


def relative_drift(values, day, profile):
    short, _ = averages(values[day - 19:day + 1], MIN_SHORT)
    change = short - profile.raw
    distance = np.full_like(change, np.nan)
    for members in profile.groups.values():
        peers = members[np.isfinite(change[members])]
        if len(peers) >= PEER_GROUP_MIN:
            centered = change[peers] - (change[peers].sum() - change[peers]) / (len(peers) - 1)
            distance[peers] = np.abs(centered)
    return distance


class Drift:
    """A pairing is decided once at alert onset and released on actual recovery."""

    def __init__(self, stocks, rng):
        self.rng = rng
        self.active = np.zeros(stocks, dtype=bool)
        self.high_streak = np.zeros(stocks, dtype=np.uint8)
        self.low_streak = np.zeros(stocks, dtype=np.uint8)
        self.onset = np.full(stocks, -1, dtype=int)
        self.shadow = np.full(stocks, -1, dtype=int)
        self.episodes = []

    def update(self, month, distance, groups):
        usable = np.isfinite(distance)
        self.high_streak = np.where(~self.active & usable & (distance > .15), self.high_streak + 1, 0)
        self.low_streak = np.where(self.active & usable & (distance < .10), self.low_streak + 1, 0)
        recovery = self.active & (self.low_streak >= 3)
        alerts = ~self.active & (self.high_streak >= 2)
        for stock in np.flatnonzero(recovery):
            self.episodes.append((int(stock), int(self.onset[stock]), month, int(self.shadow[stock])))
        self.active[recovery], self.onset[recovery], self.shadow[recovery] = False, -1, -1
        self.active[alerts], self.onset[alerts] = True, month
        self.high_streak[alerts], self.low_streak[recovery] = 0, 0
        occupied = np.zeros(len(self.active), dtype=bool)
        occupied[self.shadow[self.shadow >= 0]] = True
        for members in groups.values():
            openings = members[alerts[members]]
            if len(openings):
                candidates = members[usable[members] & ~self.active[members] & ~occupied[members]]
                selected = self.rng.permutation(candidates)[:len(openings)]
                self.shadow[openings[:len(selected)]] = selected
                occupied[selected] = True
        return alerts, recovery, occupied
