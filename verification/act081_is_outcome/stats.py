"""Frozen equal-signal-day summaries, fractional ES05, four-test Holm, and adjudication."""
from datetime import date
from math import erfc, fsum, sqrt

import numpy as np

from bound import ALPHA, HORIZONS, LAG, WY_LABELS
from stage_b import CAUSES, GROUPS

YEARS = tuple(range(2019, 2024))
TRADE_DAYS = 1214


def finite_list(values):
    return [float(x) if np.isfinite(x) else None for x in values]


def finite_mean(values):
    valid = np.isfinite(values)
    return float(np.mean(values[valid])) if valid.any() else None


def daily_mean(values, count):
    return np.divide(values, count, where=count > 0, out=np.full(len(count), np.nan))


def tail(values):
    x = np.sort(values[np.isfinite(values)])
    n = len(x)
    if not n:
        return dict(ES05=None, equivalent_days=0., fractional_boundary_weight=0.)
    whole, remainder = divmod(n, 20)
    fractional = remainder / 20.
    mass = n / 20.
    es = (fsum(x[:whole]) + (x[whole] * fractional if fractional else 0.)) / mass
    return dict(ES05=es, equivalent_days=mass, fractional_boundary_weight=fractional)


def hac(y, dates):
    """Ratio-estimator influence on every calendar day; missing economic returns stay null."""
    x = y[np.isfinite(y)]
    calendar = date(2019, 1, 1)
    end = date(2023, 12, 31)
    n = (end-calendar).days+1
    if not len(x):
        return dict(status="UNESTIMABLE_NO_DATES", mean=None, p_one_sided=None, lag=LAG, full_calendar_days=n)
    t_days = np.array([(date.fromisoformat(str(int(d)))-calendar).days for d in dates])
    valid = np.isfinite(y)
    mu = float(np.mean(x))
    phi = np.zeros(n)
    phi[t_days[valid]] = (x-mu) * (n / len(x))
    assert abs(fsum(phi)) < 1e-8
    ac = [float(np.dot(phi, phi)/n)]
    ac.extend(float(np.dot(phi[:-lag], phi[lag:])/n) for lag in range(1, LAG+1))
    long_var = ac[0]+2*fsum((1-lag/(LAG+1))*ac[lag] for lag in range(1, LAG+1))
    se = sqrt(max(0., long_var)/n)
    t = mu/se if se > 0 and len(x) > 1 else None
    return dict(status="ESTIMABLE" if t is not None else "UNESTIMABLE_ZERO_VARIANCE",
                mean=mu, raw_p_one_sided=erfc(t/sqrt(2))/2 if t is not None else None,
                p_one_sided=erfc(t/sqrt(2))/2 if t is not None else None,
                lag=LAG, full_calendar_days=n, active_days=len(x), inactive_days=n-len(x),
                calendar_first=calendar.isoformat(), calendar_last=end.isoformat(),
                kernel="BARTLETT", long_run_variance=long_var, se=se, t=t, autocovariance=ac)


def holm(raw_p):
    """All four hypotheses remain in the family even if a p-value is unestimable."""
    order = sorted(raw_p, key=lambda key: (raw_p[key] is None, raw_p[key] if raw_p[key] is not None else 1., key))
    out, monotone = {}, 0.
    for i, label in enumerate(order):
        p = raw_p[label]
        if p is None:
            out[label] = None
        else:
            monotone = min(1., max(monotone, (len(order)-i)*p))
            out[label] = monotone
    return out


def group_view(tally, k, group, wk=None):
    counts = tally.causes[k, group].sum(axis=0) if wk is None else tally.causes[k, group, wk]
    nets = tally.net[k, group].sum(axis=0) if wk is None else tally.net[k, group, wk]
    adverse = tally.mae[k, group].sum(axis=0) if wk is None else tally.mae[k, group, wk]
    adverse_counts = tally.mae_count[k, group].sum(axis=0) if wk is None else tally.mae_count[k, group, wk]
    proxies = tally.proxies[k, group].sum(axis=0) if wk is None else tally.proxies[k, group, wk]
    return counts, daily_mean(nets, counts[:, 0]), daily_mean(adverse, adverse_counts), adverse_counts, proxies


def draw(tally, h, e, c, dates):
    k = HORIZONS.index(h)
    event_stats = group_view(tally, k, e)
    ctrl_stats = group_view(tally, k, c)
    event, control = event_stats[1], ctrl_stats[1]
    paired = np.isfinite(event) & np.isfinite(control)
    inc = np.where(paired, event-control, np.nan)
    by_year = {}
    for year in YEARS:
        mask = dates//10000 == year
        ey, iy = finite_mean(event[mask]), finite_mean(inc[mask])
        by_year[str(year)] = dict(absolute_net_mean=ey, matched_increment_mean=iy,
                                 double_positive=ey is not None and iy is not None and ey>0 and iy>0,
                                 absolute_event_days=int(np.isfinite(event[mask]).sum()),
                                 paired_days=int(paired[mask].sum()))
    ep, cp = tail(np.where(paired, event, np.nan)), tail(np.where(paired, control, np.nan))
    valid_event = event_stats[0][:, 0]
    paired_n, valid_days = int(paired.sum()), int(np.count_nonzero(valid_event))
    weight = 1/paired_n if paired_n else None
    coverage = dict(paired_dates=paired_n, valid_event_dates=valid_days, exchange_dates=len(dates),
                    paired_share_of_exchange_dates=paired_n/len(dates),
                    event_share_of_exchange_dates=valid_days/len(dates),
                    min_paired_dates_total=20, min_paired_per_year=1,
                    each_year_has_pair=all(y["paired_days"] >= 1 for y in by_year.values()),
                    max_paired_equal_date_weight=weight, max_allowed_equal_date_weight=.05,
                    avg_holdings_per_valid_event_date=float(valid_event.sum()/valid_days) if valid_days else None,
                    max_single_date_share_of_valid_event_holdings=float(valid_event.max()/valid_event.sum()) if valid_days else None,
                    unmatched_event_dates=valid_days-paired_n)
    coverage["pass"] = paired_n>=20 and coverage["each_year_has_pair"] and weight <= .05
    both = sum(y["double_positive"] for y in by_year.values())
    annual_estimable = all(y["absolute_net_mean"] is not None and y["matched_increment_mean"] is not None for y in by_year.values())
    out = dict(absolute_net_mean=finite_mean(event), matched_increment_mean=finite_mean(inc),
               matched_event_net_mean=finite_mean(event[paired]), matched_control_net_mean=finite_mean(control[paired]),
               annual=by_year, annual_double_positive_years=both, annual_denominator=5, annual_all_years_estimable=annual_estimable,
               matched_event_tail=ep, matched_control_tail=cp, coverage=coverage,
               hac={"absolute": hac(event, dates), "increment": hac(inc, dates)})
    out["economic_gates"] = {
        "absolute_positive": out["absolute_net_mean"] is not None and out["absolute_net_mean"]>0,
        "increment_positive": out["matched_increment_mean"] is not None and out["matched_increment_mean"]>0,
        "annual_four_of_five_double_positive": both >= 4,
        "tail_noninferiority": ep["ES05"] is not None and cp["ES05"] is not None and ep["ES05"] >= cp["ES05"],
        "coverage": coverage["pass"],
    }
    out["hard_economic_failure"] = (
        (out["absolute_net_mean"] is not None and out["absolute_net_mean"] <= 0)
        or (out["matched_increment_mean"] is not None and out["matched_increment_mean"] <= 0)
        or (annual_estimable and both < 4)
        or (ep["ES05"] is not None and cp["ES05"] is not None and ep["ES05"] < cp["ES05"]))
    out["daily_vectors"] = {"event_net": finite_list(event), "control_net": finite_list(control),
                            "event_minus_control_on_paired_dates": finite_list(inc),
                            "valid_event_holdings": valid_event.tolist(),
                            "valid_control_holdings": ctrl_stats[0][:, 0].tolist()}
    return out


def main_primary(tally, dates, qa):
    results = {label: draw(tally, 5, i, i+1, dates) for label, i in (("H1", 0), ("H2", 2))}
    fam = {f"{label}.{s}": x["hac"][s]["p_one_sided"]
           for label, x in results.items() for s in ("absolute", "increment")}
    corrected = holm(fam)
    assert len(corrected) == 4 and all(x["hac"]["absolute"]["full_calendar_days"] == 1826 for x in results.values())
    for label, x in results.items():
        for side in ("absolute", "increment"):
            x["hac"][side]["holm_p"] = corrected[f"{label}.{side}"]
        x["holm_significant_positive_both"] = all(v is not None and v < ALPHA
                                                  for v in (corrected[f"{label}.absolute"], corrected[f"{label}.increment"]))
        x["primary_all_pass"] = qa and x["holm_significant_positive_both"] and all(x["economic_gates"].values())
    state = "EVIDENCE_INSUFFICIENT"
    if any(x["primary_all_pass"] for x in results.values()):
        state = "PASS_IS_EXPLORATORY"
    elif qa and all(x["hard_economic_failure"] for x in results.values()):
        state = "STOP_LOSS_DESCRIPTIVE_ONLY"
    return {"decision": state, "statistical_family": "exactly H1/H2 absolute and matched incremental T+5",
            "alpha": ALPHA, "strict_rejection": "p_holm < 0.05", "signal_dates": dates.tolist(),
            "out_of_sample": False, "historical_pit":"CANNOT_CONFIRM", "forward_2024_plus_open": False,
            "2024_plus_confirmation_request_eligible": state == "PASS_IS_EXPLORATORY",
            "H1": results["H1"], "H2": results["H2"], "qa_pass": qa}


def describe(stats, mask, measure_mae):
    causes, net, mae, mae_count, proxies = stats
    n = net[mask]
    a = mae[mask]
    selected = causes[mask]
    return dict(candidates=int(selected.sum()), exclusive_outcome_counts={c: int(selected[:, i].sum()) for i,c in enumerate(CAUSES)},
                active_dates=int(np.isfinite(n).sum()), equal_date_net_mean=finite_mean(n),
                tail=tail(n), mae_completed_paths=int(mae_count[mask].sum()) if measure_mae else None,
                signal_date_equal_weight_MAE=finite_mean(a) if measure_mae else None,
                valid_without_completed_MAE_path=int(selected[:,0].sum()-mae_count[mask].sum()) if measure_mae else None,
                included_one_price_entry=int(proxies[mask,0].sum()), included_one_price_exit=int(proxies[mask,1].sum()),
                included_one_price_either=int(proxies[mask,2].sum()))


def main_descriptive(tally, breadth):
    n = len(breadth)
    all_dates = np.ones(n, bool)
    out = {"status": "DESCRIPTIVE_ONLY", "test_family_member": False,
           "breadth_boundaries": [.349120, .554590], "horizons": {},
           "MAE": "D+2/D+10 only: min(0, lowest adjusted low/entry open - 1), gross, complete priced endpoint path only; equal date"}
    for step, h in enumerate(HORIZONS):
        v = {}
        for hyp, e, c in (("H1",0,1), ("H2",2,3), ("B2",4,None)):
            base = group_view(tally, step, e)
            ctrl = group_view(tally, step, c) if c is not None else None
            item = {"weekly_wy_relation": {}}
            if h != 5 or hyp == "B2":
                item["all"] = {"event": describe(base, all_dates, h != 5)}
                if ctrl is not None:
                    item["all"]["control"] = describe(ctrl, all_dates, h != 5)
                    item["all"]["equal_date_matched_increment"] = finite_mean(base[1]-ctrl[1])
            for wi, label in enumerate(WY_LABELS):
                subset = group_view(tally, step, e, wi)
                entry = {"event": describe(subset, all_dates, h != 5)}
                if c is not None:
                    matched = group_view(tally, step, c, wi)
                    entry["control"] = describe(matched, all_dates, h != 5)
                    entry["equal_date_matched_increment"] = finite_mean(subset[1]-matched[1])
                item["weekly_wy_relation"][label] = entry
            if ctrl is not None:
                item["breadth"] = {label: dict(event=describe(base, breadth==b, h != 5), control=describe(ctrl, breadth==b, h != 5),
                                               equal_date_matched_increment=finite_mean((base[1]-ctrl[1])[breadth==b]))
                                  for b,label in enumerate(("LOW","MID","HIGH"))}
            v[hyp] = item
        out["horizons"][str(h)] = v
    return out
