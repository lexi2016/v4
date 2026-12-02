"""Same-D nominal evaluation and literal 40bp hard gates."""
from datetime import date
from math import ceil, fsum

import numpy as np

from extension import CLOSE, LEGACY


def dynamic_pairs(book, comparators, fixed_net, fee):
    out = {}
    fixed_only = {}
    for d, rows in enumerate(book["endpoints"]):
        if not rows:
            continue
        nom = []
        base = []
        for h, mode, _, net in rows:
            bench = fixed_net[d] if (h, mode) == (10, CLOSE) else LEGACY.net_ratio(
                comparators[(h, mode)][d][0], LEGACY.COSTS[fee])
            if not np.isfinite(bench):
                raise ValueError("missing independently executable same-mode pair")
            nom.append(net)
            base.append(float(bench))
        out[d] = (fsum(nom)/len(nom), fsum(base)/len(base), len(nom))
    for d, rows in enumerate(book["endpoints"]):
        nominal_fixed = [r[3] for r in rows if r[:2] == (10, CLOSE)]
        if nominal_fixed:
            fixed_only[d] = (fsum(nominal_fixed)/len(nominal_fixed), float(fixed_net[d]), len(nominal_fixed))
    return out, fixed_only


def fixed_pairs(book, fixed_net):
    return {d: (fsum(v for _,v in rows)/len(rows), float(fixed_net[d]), len(rows))
            for d, rows in enumerate(book["nominal"]) if rows}


def account_window(book, dates, start, end):
    nav = np.asarray([r[0] for r in book["daily"]])
    values = np.r_[float(nav[start-1]) if start else LEGACY.INITIAL, nav[start:end+1]]
    duration = (date.fromisoformat(str(dates[end]))-date.fromisoformat(str(dates[start]))).days/365.2425
    total = float(values[-1]/values[0]-1.)
    cagr = float((1.+total)**(1./duration)-1.) if duration > 0. else None
    dd = float(np.max(1.-values/np.maximum.accumulate(values)))
    calmar = cagr/dd if cagr is not None and dd > 0. else None
    return dict(first=dates[start], last=dates[end], n_market_days=end-start+1,
                start_NAV=float(values[0]), final_NAV=float(values[-1]), account_total_return=total,
                account_CAGR=cagr, MaxDD=dd, Calmar=calmar,
                ES05_nav_daily=LEGACY.es05(values[1:]/values[:-1]-1.))


def paired_window(pairs, dates, start, end):
    subset = [(d,*x) for d,x in pairs.items() if start <= d <= end]
    nominal = [r[1] for r in subset]
    baseline = [r[2] for r in subset]
    n = len(subset)
    ordered = sorted(((d,a-b) for d,a,b,_ in subset), key=lambda x: (-x[1], x[0]))
    trim = ceil(.01*n)
    residual = ordered[trim:]
    return dict(signal_dates_paired=n, nominal_exits=sum(r[3] for r in subset),
                paired_nominal_net=fsum(nominal)/n if n else None,
                paired_all_A_net=fsum(baseline)/n if n else None,
                paired_excess=fsum(x[1] for x in ordered)/n if n else None,
                paired_excess_trim_top1=fsum(x[1] for x in residual)/len(residual) if residual else None,
                trimmed_out_dates=[dates[d] for d,_ in ordered[:trim]],
                ES05_paired_nominal_daily=LEGACY.es05(nominal),
                paired_excess_win_rate=(sum(x[1]>0 for x in ordered)/n if n else None))


def static_numbers(m):
    return dict(paired_excess=m["excess_vs_all_A_T10"], paired_nominal_net=m["net_return_T10"],
                paired_all_A_net=m["benchmark_T10"],
                paired_excess_trim_top1=m["top1_daily_excess_trim"]["trimmed_excess_T10"],
                ES05_paired_nominal_daily=m["ES05_daily_T10"], ES05_nav_daily=m["ES05_nav_daily"],
                MaxDD=m["MaxDD"], account_CAGR=m["account_CAGR"],
                Calmar=(m["account_CAGR"]/m["MaxDD"] if m["MaxDD"] > 0. else None))


def common_excess(left, right, dates, first, last):
    d = sorted(i for i in left.keys() & right.keys() if first <= dates[i] <= last)
    return dict(days=len(d), difference=fsum((left[i][0]-left[i][1])-(right[i][0]-right[i][1])
                                            for i in d)/len(d) if d else None)


def span_years(dates, first):
    groups = {}
    for i,d in enumerate(dates):
        if d >= first:
            groups.setdefault(str(d)[:4], []).append(i)
    return {y: (xs[0],xs[-1]) for y,xs in groups.items()}


def check(value, boundary, op):
    if op == ">":
        passed = value is not None and value > boundary
    elif op == ">=":
        passed = value is not None and value >= boundary
    elif op == "<=":
        passed = value is not None and value <= boundary
    else:
        raise ValueError("unknown gate operator")
    return dict(value=value, boundary=boundary, comparison=op, passed=bool(passed),
                signed_margin=(value-boundary if op != "<=" else boundary-value) if value is not None else None)


def gates(pft, main, annual, aw_pft, aw_main, aw_annual, zero_guards):
    g1 = dict(pft=check(pft["Calmar"], 1.23, ">"), main=check(main["Calmar"], .79, ">"))
    offensive = dict(main=check(main["paired_excess"], aw_main["paired_excess"], ">"),
                     pft=check(pft["paired_excess"], aw_pft["paired_excess"], ">"),
                     trim_pft=check(pft["paired_excess_trim_top1"], .006011, ">="))
    defensive = dict(cagr_pft=check(pft["account_CAGR"], .2350, ">="),
                     maxdd_main=check(main["MaxDD"], .2663, "<="))
    g3 = dict(cagr=check(annual["account_CAGR"], aw_annual["account_CAGR"]-.002, ">="),
              excess=check(annual["paired_excess"], aw_annual["paired_excess"]-.002, ">="))
    all_pass = lambda checks: all(v["passed"] for v in checks.values())
    off, defend = all_pass(offensive), all_pass(defensive)
    statuses = dict(G1=all_pass(g1), G2=off or defend, G3=all_pass(g3), G4=all(zero_guards.values()))
    passed = all(statuses.values())
    return dict(status="PASS" if passed else "FAIL", label="V4.3-CANDIDATE" if passed else "RESEARCH_ONLY",
                combined=statuses, G1=g1, G2=dict(offensive=offensive, defensive=defensive,
                                                offensive_pass=off, defensive_pass=defend),
                G3=g3, G4=zero_guards)
