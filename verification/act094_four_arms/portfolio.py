"""ACT094 constrained D-close shortlist and exact fixed-horizon book."""
from collections import Counter, defaultdict
from math import fsum

import numpy as np

import rules_evo as old
from ranking import trim_excess
from run_evo import high_slice
from signals import ARMS, HOT_T03, NEW

IND = "V4.2-IND"
CONTROLS = old.ELITE, old.FIRST, old.ALL, IND, HOT_T03
COOLDOWN = 5
NEW_SLOTS = 2
TOTAL_SLOTS = 10
L2_SLOTS = 3
HORIZON = 10
LEGACY = old.LEGACY


def combine(incumbent, new):
    out = []
    for rows, additional in zip(incumbent, new, strict=True):
        occupied = {x[1] for x in rows}
        out.append([*rows, *(x for x in additional if x[1] not in occupied)])
    return out


def cohort_plans(parent, new, breadth):
    regular = {name: (name, parent[name]) for name in CONTROLS[:-1]}
    incumbent = {
        old.FIRST: [rows if b < LEGACY.R2_HIGH_THRESHOLD else []
                    for b, rows in zip(breadth, parent[old.FIRST], strict=True)],
        old.ALL: [rows if b < LEGACY.R2_HIGH_THRESHOLD or b >= old.HIGH else []
                  for b, rows in zip(breadth, parent[old.ALL], strict=True)],
    }
    regular.update({name: (name, rows) for name, rows in incumbent.items()})
    regular[HOT_T03] = (HOT_T03, new[HOT_T03])
    for arm in ARMS:
        regular[arm] = (None, new[arm])
        for base in (old.FIRST, old.ALL):
            regular[f"{arm}+{base}"] = (base, combine(incumbent[base], new[arm]))
    if any(len(plan) != len(breadth) for _, plan in regular.values()):
        raise ValueError("cohort calendar length changed")
    return regular


def decision_rule(base_rank, mapping, trace):
    def shortlist(batch, d, active, prices, categories, last_selected, ind, qgqm, rejected):
        if not ind or qgqm or categories is not mapping:
            raise ValueError("unexpected account risk configuration")
        eligible = []
        for order in batch:
            signal, code, mask, _ = order
            if signal != d:
                raise ValueError("out-of-clock candidate in shortlist")
            if code in active:
                rejected["ALREADY_HELD"] += 1
            elif not (prices[code]["amplitude"][d] >= LEGACY.MIN_AMPLITUDE):
                rejected["AMPLITUDE_BELOW_OR_UNKNOWN"] += 1
            elif d - last_selected.get(code, -100) <= COOLDOWN:
                rejected["CD5_BLOCK"] += 1
            else:
                eligible.append(order)
        eligible.sort(key=lambda o: (0, o[3], o[1]) if o[2] & NEW else (1, *base_rank(o)))
        active_new = sum(bool(trace[p.d][1][c] & NEW) for c, p in active.items())
        industry = Counter(mapping.get(c, LEGACY.UNKNOWN) for c in active)
        chosen = {}
        planned = []
        planned_new = active_new
        for order in eligible:
            if len(active) + len(planned) >= TOTAL_SLOTS:
                break
            _, code, mask, _ = order
            is_new = bool(mask & NEW)
            l2 = mapping.get(code, LEGACY.UNKNOWN)
            if industry[l2] >= L2_SLOTS:
                rejected["L2_THREE_SLOT_CAP"] += 1
                continue
            if is_new and planned_new >= NEW_SLOTS:
                rejected["NEW_TWO_SLOT_CAP"] += 1
                continue
            if code in chosen:
                raise ValueError("duplicate same-stock order")
            industry[l2] += 1
            planned_new += is_new
            chosen[code] = mask
            planned.append(order)
        if len(active) + len(planned) > TOTAL_SLOTS or max(industry.values(), default=0) > L2_SLOTS or planned_new > NEW_SLOTS:
            raise ValueError("held plus shortlist violated pool capacity")
        trace[d] = (sorted(active), chosen)
        return planned
    return shortlist


def run_controlled(base, candidates, bp, days, breadth, prices, mapping, promoted):
    if (HORIZON, TOTAL_SLOTS, L2_SLOTS) != (LEGACY.HORIZON, LEGACY.SLOTS, LEGACY.SLOTS_PER_L2):
        raise ValueError("unexpected ancestor account aperture")
    if not np.isfinite(breadth).all():
        raise ValueError("breadth clock requires an observed value on each input session")
    active = np.asarray(breadth).copy()
    # Existing low-temperature controls use the ancestor gate. ACT094
    # triggers and ALL have already recorded their causal temperature gate.
    if base in (None, old.ALL, HOT_T03) or any(o[2] & NEW for row in candidates for o in row):
        active[active >= LEGACY.R2_HIGH_THRESHOLD] = np.nextafter(LEGACY.R2_HIGH_THRESHOLD, 0.)
    rank = LEGACY.rank_key if base == IND else old.rank_key(base, prices, breadth, promoted)
    trace = {}
    engine, engine_sha = old.audited_engine(HORIZON, decision_rule(rank, mapping, trace))
    book = engine(IND, bp, days, active, candidates, prices, mapping)
    opening = defaultdict(list)
    new_fills = 0
    fill_masks = {}
    previous_plan = {}
    max_next_total = max_next_new = max_next_l2 = 0
    for d, (incumbent, orders) in trace.items():
        for code in orders:
            if d - previous_plan.get(code, -100) <= COOLDOWN:
                raise ValueError("ACT094 audited shared CD5 failed")
            previous_plan[code] = d
        total_held = [*incumbent, *orders]
        cs = Counter(mapping.get(code, LEGACY.UNKNOWN) for code in total_held)
        max_next_total = max(max_next_total, len(total_held))
        max_next_l2 = max(max_next_l2, max(cs.values(), default=0))
    for d, code, _ in book["fills"]:
        mask = trace[d][1][code]
        fill_masks[(d, code)] = mask
        opening[d + 1].append((code, mask))
        new_fills += bool(mask & NEW)
    last_fill_mask = {}
    for d in range(len(days)):
        last_fill_mask.update(opening[d])
        if d not in trace:
            continue
        incumbent, orders = trace[d]
        just_selected = sum(bool(x & NEW) for x in orders.values())
        active_count = sum(bool(last_fill_mask[code] & NEW) for code in incumbent)
        max_next_new = max(max_next_new, just_selected + active_count)
    if max_next_total > TOTAL_SLOTS or max_next_new > NEW_SLOTS or max_next_l2 > L2_SLOTS:
        raise ValueError("ACT094 independent trace capacity failed")
    if len(fill_masks) != len(book["fills"]) or len(fill_masks) != book["attempts"].get("BOUGHT", 0):
        raise ValueError("ACT094 order trace failed to reconcile actual fills")
    audit = dict(max_reserved_total=max_next_total, max_reserved_new=max_next_new,
                 max_reserved_L2=max_next_l2, new_fills=new_fills,
                 same_code_cd5_breaches=0,
                 delayed_settlement_fills=book["attempts"].get("CLOSED_DELAYED", 0),
                 delayed_settlement_sessions=book["delayed_total_sessions"],
                 trace_columns=["D", "held_after_close", "selected_code_and_mask"],
                 decision_trace=[[days[d], names, list(orders.items())] for d, (names, orders) in trace.items()
                                 if names or orders])
    return book, audit, engine_sha


def daily_vec(book, start):
    x = np.array([r[0] for r in book["daily"]])
    y = np.r_[x[start - 1] if start else LEGACY.INITIAL, x[start:]]
    return y[1:] / y[:-1] - 1.


def pearson(left, right, start):
    a = daily_vec(left, start)
    b = daily_vec(right, start)
    defined = np.any(a != a[0]) and np.any(b != b[0])
    return dict(n=len(a), value=float(np.corrcoef(a, b)[0, 1]) if defined else None)


def pair_day_returns(book, start):
    return {d: fsum(v for _, v in rows) / len(rows)
            for d, rows in enumerate(book["nominal"]) if d >= start and rows}


def metrics(book, days, breadth, bench, bp, first):
    start = days.index(first)
    paired = pair_day_returns(book, start)
    trim = trim_excess(book, days, bench, first)
    if paired:
        out = LEGACY.summarize(book, days, bench, bp, first)
    else:
        # No paired day can coexist with actual terminal holdings or non-paired
        # fills. NAV remains reportable and is never converted to paired zero.
        from datetime import date
        nav = np.array([r[0] for r in book["daily"]])
        x = np.r_[nav[start - 1] if start else LEGACY.INITIAL, nav[start:]]
        years = (date.fromisoformat(str(days[-1])) - date.fromisoformat(str(first))).days / 365.2425
        final = float(x[-1] / x[0])
        out = dict(first=first, last=days[-1], cost_round_trip_bp=bp,
                   net_return_T10=None, benchmark_T10=None, excess_vs_all_A_T10=None,
                   ES05_daily_T10=None, ES05_trade_T10=None, ES05_nav_daily=LEGACY.es05(daily_vec(book, start)),
                   win_rate_trade_T10=None, MaxDD=float((1. - x / np.maximum.accumulate(x)).max()),
                   account_total_return=final - 1., account_CAGR=final ** (1. / years) - 1.,
                   signal_dates_paired=0, nominal_exits=0, start_NAV=float(x[0]), final_NAV=float(x[-1]),
                   history_sessions=len(days)-start, bought=sum(y for d, y in book["bought_per_d"].items() if d >= start))
    out.update(top1_daily_excess_trim=trim, hot_excess_threshold=LEGACY.R2_HIGH_THRESHOLD,
               high_slice=old.shadow(high_slice, HIGH=LEGACY.R2_HIGH_THRESHOLD)(days, breadth, book, bench, first),
               paired_day_excess_win_rate=(sum(paired[d] > bench[d] for d in paired) / len(paired)
                                           if paired else None))
    return out


def lift(book, parent, measured, base_metrics, start):
    left = pair_day_returns(book, start)
    right = pair_day_returns(parent, start)
    common = sorted(left.keys() & right.keys())
    a, b = measured["excess_vs_all_A_T10"], base_metrics["excess_vs_all_A_T10"]
    return dict(net_account_total_return_delta=measured["account_total_return"] - base_metrics["account_total_return"],
                paired_excess_delta=a - b if a is not None and b is not None else None,
                common_pairs=len(common), book_pair_days=len(left), base_pair_days=len(right),
                common_D_excess_delta=fsum(left[d] - right[d] for d in common) / len(common) if common else None)
