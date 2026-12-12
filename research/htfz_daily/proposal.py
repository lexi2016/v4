"""Frozen five-day demand and first reclaim. No forward labels or reference masks."""
from dataclasses import dataclass
from statistics import median

from .io import np

BITS = ("PRE20", "W_CONTIGUOUS", "DEMAND3", "C_GT_S", "B_POSITIVE", "C_GT_U", "U_GT_S",
        "ELIGIBLE", "WATCHING", "HELD", "COOLDOWN", "AGE_VALID", "PULLBACK_STARTED",
        "FIRST_RECLAIM", "PULLBACK_SUPPORT", "PULLBACK_SMALLER", "D_ABOVE_U",
        "D_POSITIVE_BAR", "D_VOLUME", "D_SUPPORT", "ANCHOR_ACCEPTED", "CONFIRMED")
STATE = ("NO_EVENT", "NEW", "WAIT", "TOO_EARLY", "BROKEN", "NO_DIP", "EXPIRED",
         "VOLUME_CONTRACTION", "D_BAR", "D_VOLUME", "LOST_ELIGIBILITY", "HALT", "CONFIRM")
BLOCK = ("FREE", "WATCH", "HELD", "COOLDOWN")
FAIL = ("NONE",) + BITS[:7] + ("OBSERVING", "HOLDING", "EXIT_COOLDOWN", "INELIGIBLE")


def window_features(c, h, low, size, previous, base):
    width = h - low
    m = np.divide(2 * c - h - low, width, out=np.zeros_like(c), where=width != 0)
    first_peak = np.argmax(size, axis=1)
    keep = np.arange(5) != first_peak[:, None]
    rest = np.where(keep, size, 0.)
    score = (m * rest).sum(1) / rest.sum(1)
    center = (size * ((h + low + c) / 3)).sum(1) / size.sum(1)
    passes = (((m > 0) & (size > base[:, None])).sum(1) >= 3,
              c[:, -1] > previous, score > 0, c[:, -1] > center, center > previous)
    return score, center, passes


@dataclass(frozen=True, slots=True)
class Anchor:
    i: int
    a: int
    score: float
    support: float
    center: float
    volume: float
    origin: int


def seeds(v):
    """V0 uses the prior 20 tradable observations. No suspension inside W or the live watch."""
    daily = [[] for _ in v.cal]
    known = np.zeros(v.shape, np.uint32)
    truth = np.zeros_like(known)
    known[v.elig] = 3
    for i in range(v.n):
        t = np.flatnonzero(v.tradable[i])
        if len(t) < 5:
            continue
        j = np.flatnonzero(v.elig[i, t])
        truth[i, t[j[j >= 24]]] |= 1
        j = j[j >= 4]
        j = j[t[j] - t[j - 4] == 4]
        truth[i, t[j]] |= 2
        j = j[j >= 24]
        if not len(j):
            continue
        a = t[j]
        ix = t[j[:, None] + np.arange(-4, 1)]
        previous = t[j - 5]
        size = v.size[i, ix]
        base = np.median(v.size[i, t[j[:, None] + np.arange(-24, -4)]], axis=1)
        assert np.all(size > 0) and np.all(base > 0)
        scores, centers, checks = window_features(v.c[i, ix], v.h[i, ix], v.l[i, ix], size, v.c[i, previous], base)
        known[i, a] |= 124
        for k, values in enumerate(checks, 2):
            truth[i, a] |= values.astype(np.uint32) << k
        for j0 in np.flatnonzero(truth[i, a] == 127):
            day, origin = int(a[j0]), int(previous[j0])
            daily[day].append(Anchor(i, day, float(scores[j0]), float(v.c[i, origin]),
                                     float(centers[j0]), float(np.partition(size[j0], 2)[2]), origin))
    v.seeds, v.common_known, v.common_truth = daily, known, truth
    return daily


def encode(values, offset):
    known = truth = 0
    for j, value in enumerate(values, offset):
        if value is not None:
            known |= 1 << j
            if value:
                truth |= 1 << j
    return known, truth


def transition(v, x, d, b):
    """Observe exactly one close. Non-WAIT outcomes destroy the old anchor, including early reclaim."""
    i, k = x.i, d - x.a - 1
    assert 0 <= k <= 5
    if not v.tradable[i, d]:
        return "HALT", b, 0, 0
    if not v.elig[i, d]:
        return "LOST_ELIGIBILITY", b, 0, 0
    above = v.c[i, d] > x.center
    if b < 0 and not above and k < 5:
        b = d
    reclaim = b >= 0 and d > b and above
    low_ok = v.l[i, d] >= x.support
    green = v.c[i, d] > v.o[i, d]
    contraction = volume_ok = support_ok = None
    if k:
        support_ok = min(v.l[i, x.a + 1:d]) >= x.support
        vol = median(v.size[i, x.a + 1:d])
        contraction = vol < x.volume
        volume_ok = v.size[i, d] > vol
    flags = encode((2 <= k <= 5, b >= 0, reclaim, support_ok, contraction, above, green, volume_ok, low_ok), 11)
    if not low_ok:
        reason = "BROKEN"
    elif reclaim:
        reason = next((label for fail, label in ((k < 2, "TOO_EARLY"), (not support_ok, "BROKEN"),
                      (not contraction, "VOLUME_CONTRACTION"), (not green, "D_BAR"),
                      (not volume_ok, "D_VOLUME")) if fail), "CONFIRM")
    elif b < 0 and k >= 4:
        reason = "NO_DIP"
    else:
        reason = "EXPIRED" if k == 5 else "WAIT"
    return reason, b, *flags


def whole_exit(v, i, start, d, support):
    age = d - start + 1
    valid = v.live[i, d] and v.c[i, d] > 0
    if valid and v.c[i, d] < support:
        return "SUPPORT_LOSS"
    if age >= 60:
        return "TIME_60"
    if age >= 40 and valid:
        past = v.c[i, d - 10:d]
        if v.live[i, d - 10:d].all() and (past > 0).all() and v.c[i, d] < past.min():
            return "TRAIL_10"
    return None


class Demand:
    name = "A"

    def __init__(self, v, bitmap=True):
        self.v, self.active = v, {}
        self.bitmap = bitmap
        if bitmap:
            self.known, self.truth = v.common_known.copy(), v.common_truth.copy()
            self.state = np.zeros(v.shape, np.uint8)
            self.parent = np.full(v.shape, -1, np.int16)

    def offer(self, d, held, cooldown):
        v, active = self.v, self.active
        signals = []
        occupied = set(active)
        assert occupied.isdisjoint(held) and occupied.isdisjoint(cooldown) and not set(held).intersection(cooldown)
        if self.bitmap:
            self.known[:, d] |= (15 << 7) | (3 << 20)
            self.truth[:, d] |= v.elig[:, d].astype(np.uint32) << 7
            for j, keys in enumerate((occupied, held, cooldown), 8):
                if keys:
                    self.truth[list(keys), d] |= 1 << j
        for i, (anchor, first) in list(active.items()):
            reason, b, known, truth = transition(v, anchor, d, first)
            if self.bitmap:
                self.known[i, d] |= known
                self.truth[i, d] |= truth
                self.parent[i, d] = anchor.a
                self.state[i, d] = STATE.index(reason)
            if reason == "WAIT":
                active[i] = anchor, b
                continue
            del active[i]
            if reason == "CONFIRM":
                signals.append(anchor)
                if self.bitmap:
                    self.truth[i, d] |= 1 << 21
        for x in v.seeds[d]:
            if x.i in occupied or x.i in held or x.i in cooldown:
                continue
            active[x.i] = x, -1
            if self.bitmap:
                self.state[x.i, d] = STATE.index("NEW")
                self.truth[x.i, d] |= 1 << 20
        signals.sort(key=lambda x: (-x.score, x.a, x.i))
        return [(x.i, x.a, "DEMAND", (None, ""), x.support) for x in signals]

    def exit_at_close(self, lot, day):
        return whole_exit(self.v, lot.i, lot.start, day, lot.support)


def first_failure(known, truth):
    """First failed or unavailable seed test. Observation failures have a separate STATE code."""
    result = np.zeros(len(truth), np.uint8)
    for bit, code in ((10, 10), (9, 9), (8, 8)):
        result[(truth & (1 << bit)) != 0] = code
    for bit in reversed(range(7)):
        result[((truth & known) & (1 << bit)) == 0] = bit + 1
    result[(truth & (1 << 7)) == 0] = 11
    return result
