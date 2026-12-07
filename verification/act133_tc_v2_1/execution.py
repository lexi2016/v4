"""ACT-133's strict exit schedule and conservative observation-to-ticket adapter.

The historical bars are proxies. The PK10 referee is pinned as a pure oracle
for the ticket-state transitions. Its old 4.8% cutoff screens ambiguity only.
"""

from dataclasses import dataclass
from datetime import date
from math import inf, nextafter

import numpy as np

import referee
from ohlcv_proxy import PROXY_CAP, board_limit
from signals import quote_valid

HORIZONS = (2, 3, 4, 5, 10)
COSTS = (0, 40, 60)

UNKNOWN = 0
OPEN = 1
BLOCK = 2
NOT_MATURED = 3
MISSING = 4
STATE_NAMES = {UNKNOWN: "UNKNOWN_TICKET", OPEN: "FILLABLE_OPEN", BLOCK: "KNOWN_UNFILLABLE",
               NOT_MATURED: "NOT_MATURED", MISSING: "DATA_MISSING"}


@dataclass
class Outcome:
    entry: np.ndarray
    status: np.ndarray
    exit_day: np.ndarray
    holding: np.ndarray
    gross: np.ndarray


def nominal_bands(codes):
    """Reuse board ownership in the pinned adapter, including ChiNext reform."""
    bands = np.zeros((2, len(codes)), dtype=np.int16)
    for group, day in enumerate((date(2020, 8, 21), date(2020, 8, 24))):
        for sym, code in enumerate(codes):
            try:
                limit = board_limit(code, day, allow_paired_unmapped=True)
            except ValueError:
                continue
            if limit is not None:
                bands[group, sym] = int(limit * 100)
    return bands


def classify(day_quotes, previous, band, recently_observed, verified_suspended=None):
    """Assign separate entry/exit states without assuming a missing bar is a block."""
    q = day_quotes
    raw = q[:, 5:9]
    o, h, low, c = raw.T
    monetary_valid = (np.isfinite(raw).all(axis=1) & (low > 0) &
                      (low <= np.minimum(o, c)) & (h >= np.maximum(o, c)))
    valid = quote_valid(q) & monetary_valid
    flat = valid & (o == h) & (o == low) & (o == c)
    entry = np.full(len(q), MISSING, dtype=np.int8)
    exit_state = entry.copy()
    entry[valid] = OPEN
    exit_state[valid] = OPEN

    prior = previous[:, 8]
    factor, prior_factor = q[:, 9], previous[:, 9]
    comparable = (np.isfinite(prior) & (prior > 0) & np.isfinite(factor) & (factor > 0)
                  & np.isfinite(prior_factor) & (prior_factor > 0)
                  & np.isclose(factor, prior_factor, rtol=1e-10, atol=0))
    ref_cents = np.rint(np.where(comparable, prior, 0) * 100).astype(np.int64)
    o_cents = np.rint(np.where(valid, o, 0) * 100).astype(np.int64)
    raw_cents = ((np.abs(prior * 100 - ref_cents) < 1e-5)
                 & (np.abs(o * 100 - o_cents) < 1e-5))
    upper = (ref_cents * (100 + band) + 50) // 100
    lower = (ref_cents * (100 - band) + 50) // 100
    admissible = valid & comparable & raw_cents & (band > 0) & ~recently_observed
    upper_open = admissible & (o_cents >= upper) & (o_cents > ref_cents)
    lower_open = admissible & (o_cents <= lower) & (o_cents < ref_cents)
    up = flat & upper_open & (o_cents == upper)
    down = flat & lower_open & (o_cents == lower)
    ret = np.divide(o, prior, out=np.full(len(q), np.nan), where=comparable) - 1
    screen = float(PROXY_CAP) - 1e-12
    entry[flat & (~comparable | (ret >= screen))] = UNKNOWN
    exit_state[flat & (~comparable | (ret <= -screen))] = UNKNOWN
    entry[upper_open] = UNKNOWN
    exit_state[lower_open] = UNKNOWN
    entry[up] = BLOCK
    exit_state[down] = BLOCK
    if verified_suspended is not None:
        entry[verified_suspended] = BLOCK
        exit_state[verified_suspended] = BLOCK
    return entry, exit_state


class Execution:
    def __init__(self, market):
        self.start = int(market.session_rows[0])
        self.n = len(market.sessions)
        self.cube = market.cube
        size = len(market.codes)
        self.entry = np.zeros((self.n, size), dtype=np.int8)
        self.exit = np.zeros((self.n, size), dtype=np.int8)
        self.next_exit = np.full((self.n + 1, size), self.n, dtype=np.int16)
        bands = nominal_bands(market.codes)
        bars_seen = np.isfinite(self.cube[:, :self.start, 3]).sum(axis=1)
        prior_missing = np.full((size, self.cube.shape[-1]), np.nan)
        for i, (day, idx) in enumerate(zip(market.sessions, market.session_rows, strict=True)):
            q = self.cube[:, idx]
            previous = self.cube[:, idx-1] if idx else prior_missing
            bars_seen += np.isfinite(q[:, 3])
            group = int(day.date() >= date(2020, 8, 24))
            self.entry[i], self.exit[i] = classify(q, previous, bands[group], bars_seen <= 5)
        for i in range(self.n - 1, -1, -1):
            self.next_exit[i] = np.where(self.exit[i] == BLOCK, self.next_exit[i + 1], i)

    def label(self, d, symbols, h):
        n = len(symbols)
        entry_at = d + 1
        entry = (self.entry[entry_at, symbols].copy() if entry_at < self.n
                 else np.full(n, NOT_MATURED, dtype=np.int8))
        status = entry.copy()
        actual = np.full(n, -1, dtype=np.int16)
        gross = np.full(n, np.nan)
        next_day = np.full(n, self.n, dtype=np.int16)
        can_enter = entry == OPEN
        target = entry_at + h
        status[can_enter] = NOT_MATURED
        if target < self.n and can_enter.any():
            next_day[can_enter] = self.next_exit[target, symbols[can_enter]]
            has_exit_observation = can_enter & (next_day < self.n)
            status[has_exit_observation] = self.exit[next_day[has_exit_observation], symbols[has_exit_observation]]
            settle = status == OPEN
            sym = symbols[settle]
            gross[settle] = (self.cube[sym, self.start + next_day[settle], 0] /
                            self.cube[sym, self.start + entry_at, 0] - 1)
            actual[settle] = next_day[settle] - entry_at
        return Outcome(entry, status, next_day, actual, gross)


def reference_cases():
    """Check status, return, holding, and delayed exits against the pinned referee."""
    from datetime import timedelta

    days = [date(2020, 1, 1) + timedelta(days=i) for i in range(17)]
    names = ["OPEN", "UP", "SUSPEND_ENTRY", "DELAY", "MISSING_ENTRY", "MISSING_EXIT",
             "UNKNOWN_ENTRY", "UNKNOWN_EXIT", "TAIL", "FILL_AFTER_MULTIPLE"]
    n, width = len(days), len(names)
    prices = 10 + np.arange(n) / 10
    t = Execution.__new__(Execution)
    t.start, t.n = 0, n
    t.cube = np.broadcast_to(prices[None, :, None], (width, n, 1))
    t.entry = np.full((n, width), OPEN, dtype=np.int8)
    t.exit = np.full((n, width), OPEN, dtype=np.int8)
    t.entry[1, [1, 2, 4, 6]] = [BLOCK, BLOCK, MISSING, UNKNOWN]
    t.exit[3:5, 3] = BLOCK
    t.exit[3:8, 9] = BLOCK
    t.exit[5, 5] = MISSING
    t.exit[6, 7] = UNKNOWN
    t.exit[3:, 8] = BLOCK
    t.next_exit = np.full((n + 1, width), n, dtype=np.int16)
    for i in range(n - 1, -1, -1):
        t.next_exit[i] = np.where(t.exit[i] == BLOCK, t.next_exit[i + 1], i)
    tape = {}
    for j, name in enumerate(names):
        tape[name] = {}
        for i, (day, price) in enumerate(zip(days, prices, strict=True)):
            ea, ex = t.entry[i, j], t.exit[i, j]
            if ea == MISSING or ex == MISSING:
                continue
            tape[name][day] = {
                "O": float(price), "LimitUp": nextafter(float(price), inf), "volume": 100,
                "entry_ticket": {"status": STATE_NAMES[ea], "verified": ea in (OPEN, BLOCK),
                                 "reason": "SUSPENDED" if j == 2 else "ONE_PRICE_LIMIT_UP"},
                "exit_ticket": {"status": STATE_NAMES[ex], "verified": ex in (OPEN, BLOCK),
                                "reason": "SUSPENDED" if j == 9 and i == 3 else "ONE_PRICE_LIMIT_DOWN"},
            }
    oracle = referee.adjudicate_members(days, tape, [{"symbol": x, "rank": i+1}
                                        for i, x in enumerate(names)], days[0])["rows"]
    compared = 0
    for h in HORIZONS:
        got = t.label(0, np.arange(width), h)
        for j, row in enumerate(oracle):
            if h in referee.HORIZONS:
                expected = row["horizons"][str(h)]
            else:
                expected = {"status": row["status"], "H_actual": None}
                if row["status"] == "FILLABLE_OPEN":
                    _, indexed = referee._index_tape(days, {names[j]: tape[names[j]]})
                    expected = referee._exit_price(names[j], days, indexed[names[j]], 1, h)
            assert STATE_NAMES[got.status[j]] == expected["status"], (h, names[j], expected)
            if got.status[j] == OPEN:
                assert got.holding[j] == expected["H_actual"]
                exp = expected.get("gross_return", prices[got.exit_day[j]] / prices[1] - 1)
                assert abs(got.gross[j] - exp) < 1e-14
                for fee in COSTS:
                    ref_net = expected.get("net_return", {}).get(str(fee), exp - fee / 10000)
                    assert abs(got.gross[j] - fee / 10000 - ref_net) < 1e-14
            compared += 1
    prior = np.tile([10, 10, 10, 10, 100, 10, 10, 10, 10, 1], (10, 1)).astype(float)
    q = prior.copy()
    for i, price in enumerate((11, 9, 10.02, 10.50, 12, 11, 11, 10, 11, 9)):
        q[i, [0, 1, 2, 3, 5, 6, 7, 8]] = price
    q[5, 9] = 0.99
    q[6, 4] = 0
    q[8, [2, 7]] = 10.8
    q[9, [1, 6]] = 9.2
    ea, ex = classify(q, prior, np.array([10, 10, 10, 10, 20, 10, 10, 10, 10, 10]),
                      np.zeros(10, dtype=bool), np.arange(10) == 7)
    assert ea.tolist() == [BLOCK, OPEN, OPEN, UNKNOWN, BLOCK, UNKNOWN, MISSING, BLOCK, UNKNOWN, OPEN]
    assert ex.tolist() == [OPEN, BLOCK, OPEN, OPEN, OPEN, UNKNOWN, MISSING, BLOCK, OPEN, UNKNOWN]
    limit_open = {"O": 11.0, "volume": 100, "LimitUp": 11.0, "one_price_limit_up": False}
    ticket = {"status": "FILLABLE_OPEN", "verified": True}
    assert referee._entry_status(ticket, limit_open) == ("UNKNOWN_TICKET", "OPEN_AT_LIMIT_FILL_UNVERIFIED")
    return {"oracle_label_cases": compared, "raw_classification_cases": len(q)}
