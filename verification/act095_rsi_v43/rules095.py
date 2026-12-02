"""ACT095 feature, fixed-horizon ordering, and market brake rules."""
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import native_evo as native
import portfolio as act094_book
import rules_evo as legacy
import signals as act094_signals

AW, FT = legacy.ALL, legacy.FIRST
AW_FIP, FT_FIP = "V4.3-AW-FIP", "V4.3-FT-FIP"
PAUSE, K5, EXT = "V4.3-AW-BRAKE-PAUSE", "V4.3-AW-BRAKE-K5", "V4.3-AW-EXT30"
TESTS = AW_FIP, FT_FIP, PAUSE, K5, EXT
COHORTS = AW, FT, *TESTS


def path_id(close, slots):
    result = np.full(len(close), np.nan)
    if len(close) < 21:
        return result
    signs = np.sign(np.diff(close))
    cum = np.r_[0, np.cumsum(signs)]
    ids = -np.sign(close[20:] - close[:-20]) * (cum[20:] - cum[:-20]) / 20.
    result[20:] = np.where(slots[20:] - slots[:-20] == 20, ids, np.nan)
    return result


def trail_tr(close, high, low, slots):
    result = np.full(len(close), np.nan)
    if len(close) < 15:
        return result
    tr = np.maximum.reduce((high[1:] - low[1:], abs(high[1:] - close[:-1]), abs(low[1:] - close[:-1])))
    full = slots[14:] - slots[:-14] == 14
    result[14:] = np.where(full, sliding_window_view(tr, 14).mean(axis=1), np.nan)
    return result


def feature(entry, tape, state, calendar, offset, prices, raw, maintained):
    facts = native.eval_facts(entry, tape, state, calendar, offset, prices, raw, maintained)
    close, _, low, slots, mean = maintained
    _, source = native.act092.module_refs()
    rows = np.frombuffer(raw, dtype=source.NATIVE)
    i = np.searchsorted(calendar, rows["date"])
    traded = ((i < len(calendar)) & (calendar[np.minimum(i, len(calendar)-1)] == rows["date"])
              & source.price_mask(rows) & (rows["volume"] > 0))
    if not np.array_equal(i[traded], slots):
        raise ValueError("ACT095 adjusted feature clock diverged")
    rows = rows[traded]
    high = rows["high"].astype(float) / rows["close"] * close
    w, _ = native.white_yellow(close, mean, native.source.emastep)
    current = slots >= offset
    loc = slots[current] - offset
    for k, series in (("id20", path_id(close, slots)), ("white", w), ("ATR14", trail_tr(close, high, low, slots))):
        facts[k] = np.full(len(state["dates"]), np.nan)
        facts[k][loc] = series[current]
    return facts


collect = native.act092.shadow(act094_signals.collect, additional=feature)


def brake_days(breadth):
    result = np.zeros(len(breadth), dtype=bool)
    result[5:] = (breadth[5:] >= legacy.HIGH) & (breadth[5:] < breadth[:-5])
    return result


def fip_key(rank, facts, original):
    depth = 2 if original == AW else 1
    def key(order):
        d, code = order[:2]
        old = rank(order)
        score = float(facts[code]["id20"][d])
        return (*old[:depth], not np.isfinite(score), score if np.isfinite(score) else 0., *old[depth:])
    return key


def decorate(rank, mapping, trace, variant, original, facts, brakes):
    if variant in (AW_FIP, FT_FIP):
        rank = fip_key(rank, facts, original)
    normal = act094_book.decision_rule(rank, mapping, trace)
    if variant not in (PAUSE, K5):
        return normal
    curtailed = legacy.shadow(act094_book.decision_rule, TOTAL_SLOTS=5)(rank, mapping, trace)
    def choose(batch, d, active, prices, mp, last_selected, ind, qgqm, rejected):
        if not brakes[d]:
            return normal(batch, d, active, prices, mp, last_selected, ind, qgqm, rejected)
        if variant == PAUSE or len(active) >= 5:
            trace[d] = (sorted(active), {})
            rejected["HIGH_BRAKE_SUPPRESSED_CANDIDATES"] += len(batch)
            return []
        return curtailed(batch, d, active, prices, mp, last_selected, ind, qgqm, rejected)
    return choose


def simulate_fixed(variant, bp, dates, breadth, planned, px, facts, mapping, promoted):
    base = FT if variant in (FT, FT_FIP) else AW
    trimmed = [orders if b < legacy.LEGACY.R2_HIGH_THRESHOLD or (base == AW and b >= legacy.HIGH) else []
               for b, orders in zip(breadth, planned[base], strict=True)]
    brakes = brake_days(breadth)
    factory = lambda rank, mp, trace: decorate(rank, mp, trace, variant, base, facts, brakes)
    instrumented = legacy.shadow(act094_book.run_controlled, decision_rule=factory)
    book, audit, digest = instrumented(base, trimmed, bp, dates, breadth, px, mapping, promoted)
    if variant in (PAUSE, K5):
        sessions = {date: d for d, date in enumerate(dates)}
        for date, held, orders in audit["decision_trace"]:
            if brakes[sessions[date]]:
                allowed = 0 if variant == PAUSE else max(0, 5-len(held))
                if len(orders) > allowed:
                    raise ValueError("high-tail brake approved too many new positions")
        audit["brake_days"] = [dates[d] for d in range(len(dates)) if brakes[d]]
    return book, audit, digest
