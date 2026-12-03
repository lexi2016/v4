"""Frozen ACT099 cash books plus passive signal-regime and capacity evidence."""
from collections import Counter
from math import fsum, isfinite

import numpy as np

from family099 import LEGACY, make_engine, schedule_account
from evaluate099 import net, stat
from rules_evo import shadow

BASE, R5, ALL = "F3-K10", "F3-R5K5", "F3-ALLK5"
ARMS = (BASE, R5, ALL)
REGIMES = (2, 3, 5)
HORIZON = 20
PERIODS = {"drawdown_20220119_20221031": (20220119, 20221031),
           "2022Q1": (20211231, 20220331)}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def capped(arm, regimes):
    if arm == BASE:
        return np.zeros(len(regimes), dtype=bool)
    if arm == R5:
        return regimes == 5
    if arm == ALL:
        return np.isin(regimes, REGIMES)
    raise ValueError("unknown capacity rule")


def run(bp, dates, breadth, regimes, pool, px, mapping, facts, arm):
    """Inject only the existing per-day 5/10 capacity mask, and observe cash positions."""
    touched = [[] for _ in dates]
    def observing_engine(choose, exits):
        original = exits.at_close
        def observe(code, position, day):
            touched[day].append((code, position.d, position.units, position.basis, position.entry, position.mark))
            return original(code, position, day)
        exits.at_close = observe
        return make_engine(choose, exits)
    limited = capped(arm, regimes)
    simulate = shadow(schedule_account, brake_days=lambda _: limited, make_engine=observing_engine)
    book, evidence = simulate(bp, dates, breadth, pool, px, mapping, HORIZON,
                              k5=arm != BASE, direction_ones=facts)
    return book, evidence, touched, limited


def choose_shadow(batch, held, last, mapping, d, cap):
    l2 = Counter(mapping.get(c, LEGACY.UNKNOWN) for c in held)
    got = []
    capacity = max(0, cap-len(held))
    for rank, (signal, code, mask, _) in enumerate(batch, 1):
        if len(got) >= capacity:
            break
        require(signal == d, "unknown shortlist signal clock")
        label = mapping.get(code, LEGACY.UNKNOWN)
        if code in held or d-last.get(code, -100) <= 5 or l2[label] >= 3:
            continue
        l2[label] += 1
        got.append((rank, code, int(mask)))
    return got


def opportunity(bp, dates, regimes, px, facts, baseline, d, c, rank):
    label = int(regimes[d])
    out = dict(signal_D=dates[d], R=label, ticker=c, original_D_rank=rank,
               scheduled_open=dates[d+1], nominal_close=dates[d+HORIZON] if d+HORIZON<len(dates) else None,
               status=None, net=None, benchmark=None, excess=None)
    q = px[c]
    if facts[c]["one_direction"][d+1]:
        out["status"] = "D1_BOTH_DIRECTION_ONE_PRICE"
    elif not q["buy"][d+1]:
        out["status"] = "D1_OPEN_UNEXECUTABLE"
    elif d+HORIZON >= len(dates):
        out["status"] = "RIGHT_CENSORED"
    elif not q["sell"][d+HORIZON]:
        later = np.flatnonzero(q["sell"][d+HORIZON+1:])
        out["status"] = "H20_BLOCKED_LATER_SELL_EXISTS" if len(later) else "H20_BLOCKED_NO_LATER_SELL"
        out["first_later_executable_close"] = dates[d+HORIZON+1+int(later[0])] if len(later) else None
    else:
        outcome = net(q["close"][d+HORIZON]/q["open"][d+1], bp)
        require(isfinite(baseline[d]), "counterfactual has no exact H20 benchmark")
        out.update(status="NOMINAL_EXECUTABLE", net=outcome, benchmark=baseline[d], excess=outcome-baseline[d])
    return out


def rejection_audit(bp, dates, regimes, pool, mapping, px, facts, baseline, evidence, limits):
    last = {}
    audited, rejected = [], []
    idx = {D:d for d,D in enumerate(dates)}
    for D, cap, names, real, length in evidence["approvals"]:
        d = idx[D]
        require(cap == (5 if limits[d] else 10) and length == len(pool[d]), "capacity changed outside frozen day")
        held = set(names)
        require(len(held)==len(names) and len(held)<=10, "pre-approval physical holding discrepancy")
        actual = choose_shadow(pool[d], held, last, mapping, d, cap)
        require([[c,m] for _,c,m in actual] == real, "passive CD5/cap replay changed approvals")
        if cap == 5:
            uncapped = choose_shadow(pool[d], held, last, mapping, d, 10)
            require(actual == uncapped[:len(actual)], "live K5 approvals are outside same-state K10 prefix")
            difference = uncapped[len(actual):]
            if pool[d]:
                audited.append(dict(D=D,R=int(regimes[d]),held=sorted(held),
                                    held_L2=dict(Counter(mapping.get(c,LEGACY.UNKNOWN) for c in names)),
                                    candidate_count=length,
                                    recent_approval_D=[[c,dates[last[c]]] for _,c,_,_ in pool[d]
                                                       if c in last and d-last[c]<=5],
                                    K5_room=max(0,5-len(held)),K10_room=max(0,10-len(held)),
                                    K5=[[rank,c,m] for rank,c,m in actual],
                                    K10=[[rank,c,m] for rank,c,m in uncapped],
                                    cap_brake_count=len(difference)))
            rejected.extend(opportunity(bp, dates, regimes, px, facts, baseline, d, c, rank)
                            for rank,c,_ in difference)
        last.update({c:d for _,c,_ in actual})
    require(sum(x["cap_brake_count"] for x in audited)==len(rejected), "rejection audit incomplete")
    return dict(limited_ready_decisions=audited, cap_brake=rejected)


def valuations(bp, dates, regimes, px, book, touched, baseline):
    """Read cash lots through close handling and exactly reconstruct accrual P&L by origin."""
    _, sell_fee = LEGACY.COSTS[bp]
    idx = {D:d for d,D in enumerate(dates)}
    journal = {(idx[row[0]],row[1]):row for row in book["journal"]}
    require(len(journal)==len(book["fills"]), "trade journal has duplicate open identity")
    paired = {(d,c):v for d,lots in enumerate(book["endpoints"]) for _,_,c,v in lots}
    rows, daily, active = {}, [], {}
    prev_nav = LEGACY.INITIAL
    for d,lots in enumerate(touched):
        cells = {r:dict(mark_pnl=0., buy_fees=0., sell_fees=0., net_pnl=0.,
                        opening_basis=0., closing_proceeds=0., opens=0, sales=0,
                        carry_before=0, carry_value_before=0., end_count=0, end_value=0.)
                 for r in REGIMES}
        seen = set()
        for c,s,units,basis,entry,previous in lots:
            key = s,c
            j = journal[key]
            r = int(regimes[s])
            g = cells[r]
            require(s<d and key not in seen, "position observation duplicated or preceded D+1")
            seen.add(key)
            q=px[c]
            sold = j[7]==dates[d]
            new = d == s+1
            ask = float(q["close"][d]) if sold or q["good"][d] else previous
            gross = units*ask
            buy_cost = basis-units*entry if new else 0.
            sell_cost = gross-gross*(1.-sell_fee) if sold else 0.
            if new:
                require(key not in active and key not in rows and previous==entry, "new lot clock or mark drift")
                paired_net = paired.get(key)
                rows[key] = dict(signal_D=dates[s], R=r, ticker=c, E=dates[d], entry=entry,
                                 units=units, basis_CNY=basis, buy_fee_CNY=buy_cost,
                                 nominal_D=dates[s+HORIZON] if s+HORIZON<len(dates) else None,
                                 status=j[9], nominal_net=paired_net,
                                 H20_benchmark=baseline[s] if paired_net is not None else None,
                                 H20_excess=paired_net-baseline[s] if paired_net is not None else None,
                                 actual_sale_D=j[7], actual_settled_net=None)
                g["opens"] += 1
                g["opening_basis"] += basis
            else:
                require(active[key] == previous, "carried lot mark diverged from cash engine")
                g["carry_before"] += 1
                g["carry_value_before"] += units*previous
            g["mark_pnl"] += units*(ask-previous)
            g["buy_fees"] += buy_cost
            g["sell_fees"] += sell_cost
            if sold:
                require(j[8]=="close", "unexpected sell mode")
                proceeds = gross*(1.-sell_fee)
                g["sales"] += 1
                g["closing_proceeds"] += proceeds
                rows[key].update(actual_sale_px=ask, actual_sell_fee_CNY=sell_cost,
                                 actual_settled_net=proceeds/basis-1.)
                active.pop(key, None)
            else:
                g["end_count"] += 1
                g["end_value"] += gross
                active[key] = ask
        for g in cells.values():
            g["net_pnl"] = g["mark_pnl"]-g["buy_fees"]-g["sell_fees"]
        close = book["daily"][d][0]
        delta = close-prev_nav
        residual = fsum(g["net_pnl"] for g in cells.values())-delta
        require(abs(residual)<1e-5 and sum(g["end_count"] for g in cells.values())==book["daily"][d][-1],
                f"daily lot P&L or inventory does not reconcile at {dates[d]}")
        daily.append(dict(D=dates[d], NAV_before=prev_nav, NAV_after=close, delta=delta,
                          CNY_residual=residual, R={str(r):g for r,g in cells.items()}))
        prev_nav = close
    require(set(rows)==set(journal) and len(active)==book["closing_inventory_count"],
            "observed cash lot ledger failed final inventory")
    for key, v in rows.items():
        require((v["actual_settled_net"] is None)==(journal[key][7] is None)
                and (v["nominal_net"] is None)==(v["status"]!="NOMINAL_EXECUTED"),
                "trade signature does not reconcile")
        if v["nominal_net"] is not None:
            require(isfinite(v["H20_benchmark"]) and abs(v["nominal_net"]-v["actual_settled_net"]) < 2e-15,
                    "nominal executable net and settled basis differ")
    return list(rows.values()), daily


def sliced(rows, dates, first, *, rejected=False):
    idx = {D:d for d,D in enumerate(dates)}
    def summarize(z):
        if rejected:
            pairs = [(idx[v["signal_D"]],idx[v["signal_D"]],v["ticker"],v["net"],v["benchmark"])
                     for v in z if v["net"] is not None]
            realized = []
        else:
            pairs = [(idx[v["signal_D"]],idx[v["signal_D"]],v["ticker"],v["nominal_net"],v["H20_benchmark"])
                     for v in z if v["nominal_net"] is not None]
            realized = [v["actual_settled_net"] for v in z if v["actual_settled_net"] is not None]
        vals = [p[3] for p in pairs]
        gains = [p[3]-p[4] for p in pairs]
        return dict(rows=len(z), nominal_executable=len(pairs), nominal_missing=len(z)-len(pairs),
                    status=dict(Counter(v["status"] for v in z)),
                    net_positive=sum(v>0 for v in vals),net_negative=sum(v<0 for v in vals),
                    excess_positive=sum(v>0 for v in gains),excess_negative=sum(v<0 for v in gains),
                    net_positive_mean=float(np.mean([v for v in vals if v>0])) if any(v>0 for v in vals) else None,
                    net_negative_mean=float(np.mean([v for v in vals if v<0])) if any(v<0 for v in vals) else None,
                    mean_nominal_net=fsum(vals)/len(vals) if vals else None,
                    ES05_nominal_trade=LEGACY.es05(vals),
                    actual_settled_count=len(realized) if not rejected else None,
                    actual_settled_mean_net=fsum(realized)/len(realized) if realized else None,**stat(pairs))
    rows = [v for v in rows if v["signal_D"]>=first]
    def groups(yr):
        data=[v for v in rows if yr is None or v["signal_D"]//10000==yr]
        out={str(r):summarize([v for v in data if v["R"]==r]) for r in REGIMES}
        out["all"]=summarize(data)
        return out
    return dict(window=groups(None), years={str(y):groups(y) for y in range(2019,2024)})


def attribution(dates, daily, periods=PERIODS):
    idx={D:d for d,D in enumerate(dates)}
    out={}
    for name,(p,q) in periods.items():
        i,j=idx[p],idx[q]
        a,b=daily[i]["NAV_after"],daily[j]["NAV_after"]
        g={}
        for r in map(str,REGIMES):
            subset=[day["R"][r] for day in daily[i+1:j+1]]
            s={k:fsum(x[k] for x in subset) for k in
               ("mark_pnl","buy_fees","sell_fees","net_pnl","opening_basis","closing_proceeds")}
            s.update(open_count=sum(x["opens"] for x in subset), settlement_count=sum(x["sales"] for x in subset),
                     start_count=daily[i]["R"][r]["end_count"],start_mark_CNY=daily[i]["R"][r]["end_value"],
                     end_count=daily[j]["R"][r]["end_count"],end_mark_CNY=daily[j]["R"][r]["end_value"],
                     net_NAV_change_pp=100.*s["net_pnl"]/a,
                     mean_close_exposure_frac=fsum(x["R"][r]["end_value"]/x["NAV_after"]
                                                   for x in daily[i+1:j+1])/(j-i))
            g[r]=s
        error=fsum(x["net_pnl"] for x in g.values())-(b-a)
        require(abs(error)<1e-5, "period regime mark contributions do not reconcile")
        out[name]=dict(anchor=p,end=q,days=j-i,start_NAV=a,end_NAV=b,total_NAV_delta_CNY=b-a,
                       total_NAV_delta_pp=100.*(b-a)/a,CNY_residual=error,R=g)
    return out
