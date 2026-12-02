"""ACT094 boundary fixtures and limited real input re-evaluation."""
from datetime import date, timedelta

import numpy as np

from portfolio import combine, decision_rule, run_controlled
from signals import COLD, HIGH, NEW, failed_mask, first_reclaim, hot60_state, prior_window, stress_mask


def require(condition, label, checks):
    if not condition:
        raise ValueError("ACT094 canary failed: " + label)
    checks.append(label)


def synthetic_checks():
    checks = []
    slots = np.arange(30)
    c = np.full(30, 100.)
    h = np.full(30, 101.)
    low = np.full(30, 99.)
    atr = np.full(30, 2.)
    c[25] = 102.
    b = np.full(30, COLD - .01)
    x = stress_mask(c, h, low, atr, slots, b)
    require(x[25] and int(x.sum()) == 1 and
            not stress_mask(c, h, low, atr, slots, np.full(30, COLD))[25],
            "stress upper ATR boundary inclusive, B boundary exclusive", checks)
    c[25] += .01
    require(not stress_mask(c, h, low, atr, slots, b)[25],
            "stress beyond max breakout extension rejected", checks)
    gapped = slots.copy()
    gapped[25:] += 1
    require(np.isnan(prior_window(c, gapped, 3, np.max)[25]),
            "missing immediate market bar invalidates trailing window", checks)

    c[:] = 100.
    c[21] = 98.
    v = np.full(30, 100.)
    v[21] = 150.
    v[22] = 154.
    b[:] = HIGH - .01
    x = failed_mask(c, low, v, atr, slots, b)
    require(x[22] and int(x.sum()) == 1 and
            not failed_mask(c, low, v, atr, slots, np.full(30, HIGH))[22],
            "failed breakdown first high-volume reclaim, non-high gate", checks)
    v[22] = 151.
    require(not failed_mask(c, low, v, atr, slots, b)[22],
            "low-volume rebound rejected", checks)

    c[:] = 101.
    c[7] = 104.
    c[10] = 104.
    h[:] = 103.
    low[:] = 101.
    low[8] = 99.5
    v[:] = 100.
    v[8] = 70.
    w = np.full(30, 100.)
    y = np.r_[np.full(6, 101.), np.full(24, 99.)]
    p = first_reclaim(c, h, low, v, w, y, slots, lambda z, k: np.r_[np.full(k-1, np.nan),
                                                                        np.convolve(z, np.ones(k)/k, "valid")])
    require(p[10] and p.sum() == 1, "first ordered cross, depart, dry touch and break", checks)
    v[8] = 95.
    low[9] = 99.
    v[9] = 50.
    p = first_reclaim(c, h, low, v, w, y, slots, lambda z, k: np.r_[np.full(k-1, np.nan),
                                                                        np.convolve(z, np.ones(k)/k, "valid")])
    require(not p.any(), "second touch cannot replace failed first touch", checks)

    f = {c: {"R60": np.array([start]), "Rold": np.array([old]), "stock_R20": np.array([new]),
             "amount20": np.array([amount])}
         for c, start, old, new, amount in (("A", .3, .1, .08, 5), ("B", .4, .2, .02, 7),
                                            ("C", .2, .1, .08, 8), ("Z", .05, .01, .02, 6))}
    mapped = dict(A="HIGH", B="HIGH", C="HIGH", Z="LOW")
    qualified, ranked = hot60_state(f, mapped, [HIGH])
    require(qualified == [{"A"}] and ranked[0][0][0] == "HIGH",
            "HOT60, dual bottom-half and relative improvement canary", checks)

    codes = ("A", "B", "C", "D", "E", "F")
    mp = dict(A="BANK", B="TEL", C="BANK", D="TEL", E="BANK", F="BANK")
    n = 25
    dates = [(date(2019, 1, 1) + timedelta(days=d)).isoformat() for d in range(n)]
    arrays = {c: dict(open=np.full(n, 100.), close=np.full(n, 105.), good=np.ones(n, bool),
                      buy=np.ones(n, bool), sell=np.ones(n, bool), one_price_up=np.zeros(n, bool),
                      amplitude=np.full(n, .03)) for c in codes}
    arrays["A"]["buy"][1] = False
    test = [[] for _ in dates]
    test[0] = [(0, "A", NEW, .01), (0, "B", NEW, .02), (0, "D", NEW, .03)]
    test[1] = [(1, "A", NEW, .01), (1, "C", NEW, .02)]
    test[2] = [(2, "E", NEW, .01)]
    test[6] = [(6, "A", NEW, .01)]
    test[10] = [(10, "A", NEW, .01)]
    book, audit, _ = run_controlled(None, test, 40, dates, np.zeros(n), arrays, mp, [set() for _ in dates])
    filled = [(d, c) for d, c, _ in book["fills"]]
    require(filled == [(0, "B"), (1, "C"), (10, "A")] and
            audit["max_reserved_new"] == 2 and book["rejected"]["NEW_TWO_SLOT_CAP"] > 0 and
            book["rejected"]["CD5_BLOCK"] == 1,
            "two simultaneous new slots, blocked fill still CD5 and inherited holdings", checks)
    require([(d, x) for d, x, _ in book["closed"]] == [(0, 10), (1, 11), (10, 20)] and
            audit["delayed_settlement_fills"] == 0 and book["nominal"][0][0][0] == "B",
            "D+1 fills and fixed executable D+10 closes", checks)
    incumbents = [[(0, "A", 1, .01), (0, "C", 1, .01), (0, "E", 1, .01)]]
    overlapping = [[(0, "A", NEW, .01), (0, "F", NEW, .01)]]
    require(combine(incumbents, overlapping)[0] == [*incumbents[0], overlapping[0][1]],
            "overlay same-code collision counted only as incumbent", checks)
    from collections import Counter
    trace = {}
    rejected = Counter()
    test_order = decision_rule(lambda x: (x[1],), mp, trace)
    chosen = test_order(combine(incumbents, overlapping)[0], 0, {}, arrays, mp, {}, True, False, rejected)
    require(len(chosen) == 3 and rejected["L2_THREE_SLOT_CAP"] == 1 and chosen[0][1] == "F",
            "overlay incumbent + new L2 cap, candidate preference and stable rank", checks)
    return checks
