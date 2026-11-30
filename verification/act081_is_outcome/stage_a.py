"""Stream each source one physical 32-byte observation at a time."""
from bisect import bisect_left, bisect_right, insort
from collections import Counter, defaultdict, deque
from hashlib import sha256
import io
import math
import os
from struct import Struct

import numpy as np

from bound import CUTOFF, FEATURE_DTYPE, calendar_maps, module_refs

RECORD = Struct("<iiiiifII")
DATE = Struct("<i")
NAN = float("nan")
ALPHA = 2. / 11.
DAILY_WINDOWS = (3, 6, 12, 14, 24, 28, 57, 114)
WINDOW_750 = 750
WORK = {}


def relation(w, y):
    if not math.isfinite(w) or not math.isfinite(y):
        return 0
    if w > y:
        return 1
    return 2 if w == y else 3


def emastep(previous, new):
    return new if previous is None else (1 - ALPHA) * previous + ALPHA * new


class Weekly:
    def __init__(self):
        self.week = None
        self.last = NAN
        self.ema1 = self.ema2 = None
        self.closes = []
        self.r = 0
        self.committed = False

    def close_week(self):
        if math.isfinite(self.last):
            self.ema1 = emastep(self.ema1, self.last)
            self.ema2 = emastep(self.ema2, self.ema1)
        self.closes.append(self.last)
        if len(self.closes) >= 114 and math.isfinite(self.last):
            yellow = sum(np.mean(self.closes[-n:]) for n in (14, 28, 57, 114)) / 4.
            self.r = relation(self.ema2, yellow)
        else:
            self.r = 0
        self.committed = True

    def advance(self, day_ordinal, close):
        current = (day_ordinal + 3) // 7
        if self.week != current:
            if self.week is not None and not self.committed:
                self.close_week()
            self.week = current
            self.committed = False
        self.last = close
        if day_ordinal >= current * 7 + 1 and not self.committed:
            self.close_week()
        return self.r


class ForwardAdjust:
    def __init__(self, events):
        groups = defaultdict(set)
        for effective, *terms in events:
            groups[effective].add(tuple(terms))
        self.pending = deque(sorted(groups.items()))
        self.previous = None
        self.factor = 1.

    def advance(self, day, close):
        value = self.previous
        while self.pending and self.pending[0][0] <= day:
            _, terms = self.pending.popleft()
            if value is None:
                continue
            if len(terms) != 1:
                value = NAN
                continue
            cash, right_price, bonus, rights = next(iter(terms))
            value = (value - cash / 10. + right_price * rights / 10.) / (1. + (rights + bonus) / 10.)
            if not math.isfinite(value) or value <= 0:
                value = NAN
        if self.previous is not None and value != self.previous:
            self.factor *= self.previous / value
        self.previous = close
        return self.factor


def init(state):
    idx, ordinals = calendar_maps(state)
    WORK.update(idx=idx, ordinals=ordinals, events=state["actions"],
                first=len(state["calendar"]) - len(state["dates"]))
    module_refs()[0].install_guard("compute")


def build(entry):
    inp, _ = module_refs()
    path = inp.ROOT / (entry["code"] + ".day")
    action = ForwardAdjust(WORK["events"].get(entry["code"], []))
    weekly = Weekly()
    rank_order = []
    amounts = deque(maxlen=20)
    highs, lows = deque(maxlen=9), deque(maxlen=9)
    j_recent = deque(maxlen=3)
    vols = deque(maxlen=4)
    raw_sha, date_sha = sha256(), sha256()
    closings = np.empty(entry["legal_records"], dtype=float)
    x_rows = []
    counts = Counter()
    previous_day = 0
    ema1 = ema2 = None
    k = d = 50.
    seen = 0
    read_ahead_bytes = 0
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with io.FileIO(fd, "rb", closefd=True) as source:
        if inp.identity(os.fstat(source.fileno())) != entry["identity"]:
            raise ValueError("native identity changed before Stage A")
        for pos in range(entry["legal_records"]):
            raw = source.read(RECORD.size)
            # This exact read has no buffering or lookahead. The iteration appends
            # the immutable feature tuple before reading any subsequent bar.
            if len(raw) != RECORD.size or source.tell() != (pos + 1) * RECORD.size:
                raise ValueError("Stage A record length or endpoint failed")
            day, op, hi, lo, cl, amount, volume, _ = RECORD.unpack(raw)
            if day <= previous_day or day > CUTOFF or (pos == 0 and day != entry["first_legal_date"]):
                raise ValueError("Stage A ordering or cutoff failed")
            raw_sha.update(raw)
            date_sha.update(raw[:DATE.size])
            previous_day = day
            ix = WORK["idx"].get(day)
            if ix is None or not (lo > 0 and hi >= max(op, cl) and min(op, cl) >= lo):
                continue
            value = cl * .01
            f = action.advance(day, value)
            if not volume:
                continue
            previous = closings[seen - 1] if seen else NAN
            c, h, l = value * f, hi * .01 * f, lo * .01 * f
            highs.append(h)
            lows.append(l)
            week_wy = weekly.advance(WORK["ordinals"][day], c)
            j = NAN
            if len(highs) == 9 and math.isfinite(c):
                hi9, lo9 = max(highs), min(lows)
                if hi9 != lo9:
                    rsv = 100. * (c - lo9) / (hi9 - lo9)
                    k = (2. * k + rsv) / 3.
                    d = (2. * d + k) / 3.
                    j = 3. * k - 2. * d
                ema1 = emastep(ema1, c)
                ema2 = emastep(ema2, ema1)
            elif math.isfinite(c):
                ema1 = emastep(ema1, c)
                ema2 = emastep(ema2, ema1)
            closings[seen] = c
            seen += 1
            past_j = [v for v in j_recent if math.isfinite(v)]
            min_j = min(past_j) if past_j and len(j_recent) == 3 else NAN
            v4 = sum(vols) / 4. if len(vols) == 4 else NAN
            j_recent.append(j)
            vols.append(volume)
            if math.isfinite(c):
                insort(rank_order, c)
                if seen > WINDOW_750:
                    old = closings[seen - 751]
                    rank_order.pop(bisect_left(rank_order, old))
            amounts.append((ix, amount))
            if ix < WORK["first"] or len(amounts) < 20 or amounts[0][0] != ix - 19:
                continue
            values = [a for _, a in amounts]
            if not all(math.isfinite(a) and a > 0 for a in values):
                continue
            liq = sum(values) / 20.
            if liq < 50_000_000:
                continue
            means = {}
            if math.isfinite(c):
                means = {length: np.mean(closings[seen - length:seen])
                         for length in DAILY_WINDOWS if seen >= length}
            bbi = sum(means.get(n, NAN) for n in (3, 6, 12, 24)) / 4.
            y = sum(means.get(n, NAN) for n in (14, 28, 57, 114)) / 4.
            w = ema2 if math.isfinite(c) else NAN
            daily_wy = relation(w, y)
            p = NAN
            if seen < WINDOW_750:
                bucket = 3
            elif not math.isfinite(c):
                bucket = 4
            else:
                lt, le = bisect_left(rank_order, c), bisect_right(rank_order, c)
                p = (lt + .5 * (le - lt)) / WINDOW_750
                bucket = int(p >= 1 / 3) + int(p >= 2 / 3)
            daily_pct = (c / previous - 1.) * 100 if math.isfinite(previous) and previous > 0 else NAN
            h1_known = daily_wy != 0 and math.isfinite(bbi) and math.isfinite(j)
            b2_known = daily_wy != 0 and all(math.isfinite(v) for v in (min_j, v4, daily_pct, j))
            h1 = h1_known and bbi > w and daily_wy == 1 and j <= 13.
            h2 = h1 and bucket == 0
            h2_known = bucket <= 2 and (bucket != 0 or h1_known)
            b2 = b2_known and min_j < 13. and volume > 1.25 * v4 and daily_pct > 4. and j < 70. and daily_wy == 1
            x_rows.append((ix - WORK["first"], daily_wy, week_wy, bucket, h1, h2, b2,
                           h1_known, h2_known, b2_known, h1_known and not h1,
                           h2_known and not h2, liq, bbi, w, y, j, min_j, float(volume), v4, daily_pct, p))
        if (source.tell() != entry["valid_prefix_bytes"] or inp.identity(os.fstat(source.fileno())) != entry["identity"]
                or previous_day != entry["last_legal_date"] or date_sha.hexdigest() != entry["date_header_sha256"]):
            raise ValueError("Stage A frozen prefix identity or date hash changed")
    rows = np.asarray(x_rows, dtype=FEATURE_DTYPE)
    counts.update(BASE_50M=len(rows), H1=int(rows["h1"].sum()), H2=int(rows["h2"].sum()), B2=int(rows["b2"].sum()),
                  H2_eligible=int(np.count_nonzero(rows["p750_bucket"] <= 2)))
    ledger = dict(code=entry["code"], bytes=entry["valid_prefix_bytes"], raw_prefix_sha256=raw_sha.hexdigest(),
                  date_header_sha256=date_sha.hexdigest(), first_day=entry["first_legal_date"],
                  last_day=previous_day, read_ahead_bytes=read_ahead_bytes, counts=dict(counts))
    return rows, ledger
