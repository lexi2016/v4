"""Bounded ACT095 exit-only scheduler, anchored to the inherited cash engine."""
from collections import Counter
from hashlib import sha256
from inspect import getsource
from textwrap import dedent

import numpy as np

from portfolio import decision_rule
import rules_evo as old
from rules095 import AW

LEGACY = old.LEGACY
START = 9
CAP = 30
OPEN, CLOSE = "open", "close"


def advance(close, white, atr, entry, signal, today):
    if today != signal + START:
        raise ValueError("EXT30 checkpoint outside D+9")
    window = close[today-2:today+1]
    return bool(np.isfinite(window).all() and np.isfinite(white[today]) and np.isfinite(atr[today])
                and window[-1]-entry >= atr[today] and window[-1] >= white[today]
                and window[-1] >= np.max(window))


class Exits:
    def __init__(self, features, prices):
        self.features = features
        self.prices = prices
        self.checked = {}
        self.target = {}
        self.executed = {}
        self.first_loss = {}
        self.open_attempts = Counter()

    def at_open(self, code, position, day):
        s = position.d
        target = self.target.get((s, code))
        if target is None or target[1] != OPEN or day < target[0] or day > s + CAP:
            return False
        self.open_attempts["OPEN_EXIT_TRIES"] += 1
        executable = bool(self.prices[code]["sell"][day])
        self.open_attempts["OPEN_EXIT_BLOCKS"] += not executable
        return executable

    def at_close(self, code, position, day):
        s = position.d
        key = (s, code)
        close = self.prices[code]["close"]
        features = self.features[code]
        if day < s + START:
            return False
        if day == s + START:
            extended = advance(close, features["white"], features["ATR14"], position.entry, s, day)
            self.checked[key] = extended
            if not extended:
                self.target[key] = (s+10, CLOSE)
            return False
        if self.checked.get(key) is not True:
            return True
        if day < s + CAP:
            observed = np.isfinite(close[day]) and np.isfinite(features["white"][day])
            if key not in self.target and observed and close[day] < features["white"][day]:
                self.first_loss[key] = day
                self.target[key] = (day+1, OPEN)
            return False
        self.target.setdefault(key, (s+CAP, CLOSE))
        return True

    def note(self, signal, code, day, mode):
        key = (signal, code)
        planned, endpoint = self.target[key]
        if key in self.executed or day < planned or (day == planned and mode != endpoint and day != signal+CAP):
            raise ValueError("EXIT30 actual execution violated chronological intention")
        self.executed[key] = (day, mode)
        return (day-planned, day != planned or mode != endpoint)

    def finish(self, fills, attempts, days, fees):
        nominal = [[] for _ in days]
        endpoints = [[] for _ in days]
        journal = []
        for s, c, entry in fills:
            key = (s, c)
            t, kind = self.target.get(key, (None, None))
            d, mode = self.executed.get(key, (None, None))
            evaluated = self.checked.get(key)
            if d is not None and (t, kind) == (d, mode):
                value = self.prices[c][mode][d]
                net = float(LEGACY.net_ratio(value/entry, fees))
                nominal[s].append((c, net))
                endpoints[s].append((d-s, mode, c, net))
                status = "NOMINAL_EXECUTED"
            elif t is None or t >= len(days):
                attempts["BOUGHT_RIGHT_CENSORED"] += 1
                status = "RIGHT_CENSORED"
            else:
                attempts["BOUGHT_NOMINAL_EXIT_UNAVAILABLE"] += 1
                status = "FORCED_SETTLEMENT" if d is not None else "UNSETTLED"
            journal.append([days[s], c, evaluated,
                            days[self.first_loss[key]] if key in self.first_loss else None,
                            days[t] if t is not None and t < len(days) else None, t-s if t is not None else None,
                            kind, days[d] if d is not None else None, mode, status])
        attempts.update(self.open_attempts)
        return nominal, endpoints, journal


def patch_source(src, before, after):
    if src.count(before) != 1:
        raise ValueError("ACT095 ancestor cash engine patch point was not unique")
    return src.replace(before, after)


def make_engine(shortlist, exits):
    src = dedent(getsource(LEGACY.run_book))
    begin = "        opening_marks ="
    src = patch_source(src, begin, """        for c in sorted(tuple(positions)):
            p = positions[c]
            if not exits.at_open(c, p, d):
                continue
            value = float(prices[c]["open"][d])
            proceeds = p.units * value * (1.0-sell_fee)
            cash += proceeds
            realized += proceeds - p.basis
            delay, forced = exits.note(p.d, c, d, "open")
            trade_days_deferred += delay
            attempts["CLOSED_DELAYED"] += int(forced)
            attempts["CLOSED_AT_OPEN"] += 1
            closed.append((p.d, d, proceeds / p.basis - 1.0))
            del positions[c]
""" + begin)
    src = patch_source(src, "            if d < p.d + HORIZON:", "            if not exits.at_close(c, p, d):")
    src = patch_source(src, "            delay = d - p.d - HORIZON\n"
                           "            trade_days_deferred += delay\n"
                           '            attempts["CLOSED_DELAYED"] += int(delay > 0)',
                       '            delay, forced = exits.note(p.d, c, d, "close")\n'
                       '            trade_days_deferred += delay\n'
                       '            attempts["CLOSED_DELAYED"] += int(forced)')
    begin = src.index("    nominal = [[] for _ in days]")
    end = src.index('    if attempts["BOUGHT"] != sum(map(len, nominal))', begin)
    src = src[:begin] + "    nominal, endpoints, journal = exits.finish(fills, attempts, days, fees)\n" + src[end:]
    src = patch_source(src, "return dict(daily=daily, nominal=nominal,",
                       "return dict(fills=fills, endpoints=endpoints, journal=journal, daily=daily, nominal=nominal,")
    ns = dict(LEGACY.run_book.__globals__, shortest_unused=False, shortlist=shortlist, exits=exits)
    exec(compile(src, "<ACT088 anchored cash engine with ACT095 exit scheduler>", "exec"), ns)
    return ns["run_book"], sha256(src.encode()).hexdigest()


def simulate(bp, dates, breadth, planned, px, facts, mapping, promoted):
    proposals = [rows if b < LEGACY.R2_HIGH_THRESHOLD or b >= old.HIGH else []
                 for b, rows in zip(breadth, planned[AW], strict=True)]
    trace = {}
    choose = decision_rule(old.rank_key(AW, px, breadth, promoted), mapping, trace)
    exits = Exits(facts, px)
    run, source_hash = make_engine(choose, exits)
    market = breadth.copy()
    market[market >= LEGACY.R2_HIGH_THRESHOLD] = np.nextafter(LEGACY.R2_HIGH_THRESHOLD, 0.)
    book = run("V4.2-IND", bp, dates, market, proposals, px, mapping)
    earlier = {}
    for ix, (held, orders) in trace.items():
        if len(held)+len(orders) > 10:
            raise ValueError("EXT30 total slot cap breached")
        if max(Counter(mapping.get(c, LEGACY.UNKNOWN) for c in [*held, *orders]).values(), default=0) > 3:
            raise ValueError("EXT30 L2 cap breached")
        if any(ix-earlier.get(c, -9) <= 5 for c in orders):
            raise ValueError("EXT30 same-stock CD5 breached")
        earlier.update({c: ix for c in orders})
    evidence = dict(approval_rule="ACT094 AW (rank, breadth, identical CD5)", source_sha256=source_hash,
                    trade_audit_columns=["signal_D", "ticker", "extended_at_D9", "first_loss_W_at_close",
                                         "nominal_exit_date_in_sample", "nominal_exit_offset", "nominal_mode",
                                         "executed_date", "executed_mode", "status"],
                    settlement_offsets=dict(sorted(Counter(d-s for s,d,_ in book["closed"]).items())),
                    decisions_extended=sum(x is True for x in exits.checked.values()),
                    decisions_normal=sum(x is False for x in exits.checked.values()),
                    filled_count=len(book["fills"]),
                    journal=book["journal"], decision_trace=[[dates[d], held, list(orders.items())]
                                                            for d,(held,orders) in trace.items() if held or orders])
    return book, evidence


def benchmark_for(endpoints, px, fixed):
    """Compute just the requested same-D/same-mode nominal comparator cells once."""
    requests = {}
    for result in endpoints:
        for d, rows in enumerate(result):
            for offset, mode, _, _ in rows:
                if (offset, mode) != (10, CLOSE):
                    requests.setdefault((offset, mode), set()).add(d)
    out = {(10, CLOSE): fixed}
    for (offset, mode), request in sorted(requests.items()):
        starts = np.array(sorted(request), dtype=int)
        exits = starts+offset
        buy = starts+1
        total = np.zeros(len(starts))
        paired = np.zeros(len(starts), dtype=np.int32)
        for q in px.values():
            ok = q["buy"][buy] & q["sell"][exits]
            total[ok] += q[mode][exits[ok]]/q["open"][buy[ok]]
            paired += ok
        if np.any(paired == 0):
            raise ValueError("dynamic nominal trade lacks same-D/mode/horizon All-A comparator")
        out[(offset, mode)] = {int(d): (float(r), int(n)) for d,r,n in zip(starts,total/paired,paired,strict=True)}
    return out
