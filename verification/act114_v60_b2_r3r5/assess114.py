"""Pure paired ACT-114 inference with fixed whole/hot FDR families."""
from collections import Counter
import numpy as np

import assess113 as fixed
from market113 import BOARDS
from signals114 import ARMS

HOLD = (2, 3, 5)
SLOTS = len(ARMS) * len(HOLD)
HOT = (3, 4, 5)
POOLS = (("ALL", None), ("TOP3", 3), ("TOP5", 5))
FEES = fixed.COSTS


def adjust(cells, field=None):
    for pool, _ in POOLS:
        rows = [c if field is None else c[field] for c in cells if c["pool"] == pool]
        if len(rows) != SLOTS:
            raise ValueError("FDR required the fixed 18-slot pool")
        p = np.array([r["p"] if r["p"] is not None else 1. for r in rows])
        order = np.argsort(p, kind="stable")
        adjustment = np.minimum.accumulate((p[order]*SLOTS / np.arange(1, SLOTS+1))[::-1])[::-1]
        harmonic = (1. / np.arange(1, SLOTS+1)).sum()
        for idx, value in zip(order, adjustment, strict=True):
            rows[idx].update(BH_q=float(min(1., value)), BY_q=float(min(1., value*harmonic)),
                             effective_p=float(p[idx]))


def slices(day, ids, args, t, temp, count):
    year = t.dates // 10000
    groups = {
        "annual": {str(y): year == y for y in range(2019, 2024)},
        "temperature": {f"R{k}": temp == k for k in range(1, 6)},
        "temperature_group": {"R1_R2": np.isin(temp, [1,2]), "R3_R5": np.isin(temp, HOT)},
    }
    def group_mask(m, den):
        state, exit, H, net, peer = args
        return fixed.summarize(day[m], state[m], exit[m], H, net[m], peer, t.n, den_days=den)[0]
    out = {k: {name: group_mask(on[day], int((on & count).sum())) for name, on in sets.items()}
           for k, sets in groups.items()}
    out["board"] = {b: group_mask(t.board[ids] == j, int(count.sum())) for j, b in enumerate(BOARDS)}
    return out


def summarize(t, day, ids, state, exit, H, net, peer, temp, start, draws):
    count = np.arange(t.n) >= start
    hot = np.isin(temp, HOT)
    at = hot[day]
    common = dict(den_days=int(count.sum()))
    whole, d = fixed.summarize(day, state, exit, H, net, peer, t.n, **common)
    whole.update(fixed.bootstrap(d[start:], draws))
    whole.update(slices(day, ids, (state, exit, H, net, peer), t, temp, count))
    warm, h = fixed.summarize(day[at], state[at], exit[at], H, net[at], peer, t.n,
                              den_days=int((count & hot).sum()))
    warm.update(fixed.bootstrap(h[start:], draws))
    yr = t.dates // 10000
    annual = {}
    for y in range(2019, 2024):
        on = at & (yr[day] == y)
        annual[str(y)] = fixed.summarize(day[on],state[on],exit[on],H,net[on],peer,t.n,
                                        den_days=int((count & hot & (yr == y)).sum()))[0]
    warm["annual"] = annual
    whole["R3_R5"] = warm
    return whole, fixed.daily_mean(day[state == 0], net[state == 0], t.n)[start:]


def overlap(plans, dates, temperatures, start):
    out = {}
    def summary(rows):
        shared = [r for r in rows if r[1] and r[2]]
        new = [r for r in rows if r[1]]
        base = [r for r in rows if r[2]]
        return dict(calendar_days=len(rows), new_active_days=len(new), base_active_days=len(base),
                    both_active_days=len(shared), new_only_days=len(new)-len(shared),
                    base_only_days=len(base)-len(shared),
                    overlap_days_positive=sum(r[3]>0 for r in shared),
                    mean_overlap_coefficient=fixed.point([r[4] for r in shared]),
                    new_directional_overlap_shared_mean=fixed.point([r[5] for r in shared]),
                    new_directional_overlap_unconditional_mean=fixed.point([r[5] for r in new]),
                    overlap_coefficient_unconditional_new_days=fixed.point([r[4] or 0. for r in new]))
    for arm in ARMS[-2:]:
        out[arm] = {}
        for pool, cap in POOLS:
            rows = []
            for day in range(start, len(dates)):
                def ids(a):
                    value = plans[a].get(day)
                    return set(value[0][:cap]) if value is not None else set()
                a, b = ids(arm), ids(ARMS[0])
                intersection = len(a & b)
                m = min(len(a), len(b))
                rows.append([int(dates[day]), len(a), len(b), intersection,
                             intersection / m if m else None, intersection / len(a) if a else None,
                             int(temperatures[day])])
            out[arm][pool] = dict(daily=rows, whole=summary(rows), R3_R5=summary([r for r in rows if r[6] in HOT]))
    return out


def acceptance(cells, fee, intersections, means, draws):
    base = {(r["H"], r["pool"]):r for r in cells if r["arm"] == ARMS[0]}
    def at_least(v, bound):
        return v is not None and v >= bound
    def below(v, bound):
        return v is not None and v < bound
    def absolute(x):
        annual = sum((r["trade_net_mean"] or 0.) > 0. for r in x["annual"].values())
        x["positive_trade_mean_years"] = annual
        return dict(mean=at_least(x["trade_net_mean"], .003), excess=(x["D_excess_mean"] or 0.) > 0.,
                    q=below(x["BH_q"], .10), years=annual >= 4, ES05=at_least(x["ES05_trade"], -.15),
                    sample=x["n"] >= 150)
    for row in cells:
        a, pool, H = (row[k] for k in ("arm", "pool", "H"))
        control = base[(H,pool)]
        full, hot = absolute(row), absolute(row["R3_R5"])
        full["win_OR_pnl"] = at_least(row["win_rate"], .48) or at_least(row["pnl_ratio"], 1.25)
        hot["p"] = below(row["R3_R5"]["p"], .05)
        tested = fee == 40 and pool in ("TOP3", "TOP5")
        row["G1"] = dict(eligible=tested and a in ARMS[1:4] and H in (3,5), absolute_checks=full, passed=False)
        row["G2"] = dict(eligible=tested and a in ARMS[-2:], hot_checks=hot, passed=False)
        if a in ARMS[1:4]:
            v, b = means[a,pool,H], means[ARMS[0],pool,H]
            pair = np.isfinite(v) & np.isfinite(b)
            delta = v-b
            improvement = fixed.point(delta)
            changes = fixed.bootstrap(delta, draws)
            var_es, b_es = row["ES05_trade"], control["ES05_trade"]
            es_pp = 100.*(var_es-b_es) if var_es is not None and b_es is not None else None
            checks = dict(positive=(improvement or 0.) > 0., p=below(changes["p"], .05),
                          ES05_within_pp=at_least(es_pp, -.50))
            row["G1"].update(relative_checks=checks, paired=dict(mean_delta=improvement, paired_dates=int(pair.sum()),
               variant_only_dates=int((np.isfinite(v)&~np.isfinite(b)).sum()),
               baseline_only_dates=int((~np.isfinite(v)&np.isfinite(b)).sum()),
               neither_dates=int((~np.isfinite(v)&~np.isfinite(b)).sum()), ES05_delta_pp=es_pp, **changes))
            row["G1"]["passed"] = row["G1"]["eligible"] and all(full.values()) and all(checks.values())
        if a in ARMS[-2:]:
            s = intersections[a][pool]["R3_R5"]
            ov = s["mean_overlap_coefficient"]
            hot["overlap"] = ov is not None and ov <= .25
            row["G2"].update(mean_overlap_coefficient=ov, shared_overlap_dates=s["both_active_days"])
            row["G2"]["passed"] = row["G2"]["eligible"] and all(hot.values())


def evaluate(t, plans, temperatures, start):
    read = {str(k): [] for k in FEES}
    means = {k: {} for k in FEES}
    draws = fixed.p_date_index(t.dates[start:])
    top = {a:{int(d-start):[[int(i),float(s)] for i,s in zip(ids[:5],score[:5],strict=True)]
              for d,(ids,score) in rows.items()} for a,rows in plans.items()}
    overlap_days = overlap(plans, t.dates, temperatures, start)
    totals = 0
    benchmarks, execution = {}, {}
    for H in HOLD:
        state, exit, gross = fixed.outcomes(t, H)
        peer = fixed.bench(t, gross, state)
        benchmarks[H] = {key:[fixed.fnum(v) if col.dtype.kind=="f" else int(v) for v in col[start:]]
                         for key,col in peer.items()}
        execution[H] = {a:{int(d-start):[[int(state[i,d]), int(exit[i,d]-start) if state[i,d]==0 else None,
                                         fixed.fnum(gross[i,d])] for i in ids[:5]]
                           for d,(ids,_) in rows.items()} for a,rows in plans.items()}
        for a in ARMS:
            for pool, cap in POOLS:
                d, ids, _ = fixed.columns(plans[a], cap)
                s, x, r = state[ids,d], exit[ids,d], gross[ids,d]
                totals += int(((s==0)&(x==d+1)).sum())
                for fee in FEES:
                    net = fixed.fees.net(r, fee)
                    c0 = fixed.fees.net(peer["mean_gross"], fee)
                    stat, day_means = summarize(t,d,ids,s,x,H,net,c0,temperatures,start,draws)
                    stat.update(arm=a,pool=pool,H=H)
                    read[str(fee)].append(stat)
                    means[fee][a,pool,H] = day_means
    for fee in FEES:
        adjust(read[str(fee)])
        adjust(read[str(fee)], "R3_R5")
        acceptance(read[str(fee)],fee,overlap_days,means[fee],draws)
    return dict(cells=read, benchmarks_by_H=benchmarks, top5_ranked=top,
                top5_executions_by_H=execution, overlap=overlap_days, same_day_buy_sell_count=totals,
                G1_pass=[(r["arm"],r["pool"],r["H"]) for r in read["40"] if r["G1"]["passed"]],
                G2_pass=[(r["arm"],r["pool"],r["H"]) for r in read["40"] if r["G2"]["passed"]])
