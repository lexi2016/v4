"""Post-seal H60 and independent single-lot diagnostics. Never supplies signals to a book."""
from .io import ARCHIVE, np, pd, table
from .ledger import FEES, opening
from .market import Native
from .proposal import Demand, transition, whole_exit


def waves(v):
    rows = []
    counts = dict(eligible=int(v.elig.sum()), tail=0, blocked_open=0, delist=0, evaluable=0, positive_windows=0)
    for i in range(v.n):
        d = np.flatnonzero(v.elig[i])
        counts["tail"] += int((d + 60 >= v.nd).sum())
        d = d[d + 60 < v.nd]
        start = d + 1
        ok = v.live[i, start] & v.ok[i, start] & ~v.lu[i, start] & ~v.resume[i, start]
        counts["blocked_open"] += len(ok) - int(ok.sum())
        d = d[ok]
        if v.delist[i]:
            counts["delist"] += int((d + 60 >= v.term[i]).sum())
            d = d[d + 60 < v.term[i]]
        counts["evaluable"] += len(d)
        if not len(d):
            continue
        high = np.where(v.live[i] & (v.h[i] > 0), v.h[i], np.nan)
        peaks = pd.Series(high[::-1]).rolling(60, min_periods=1).max().to_numpy()[::-1]
        pos = d[peaks[d + 1] >= 1.5 * v.o[i, d + 1]]
        counts["positive_windows"] += len(pos)
        end = -1
        for t in pos:
            if t + 1 > end:
                end = int(t + 60)
                rows.append((i, int(t), end, peaks[t + 1] / v.o[i, t + 1] - 1))
    frame = pd.DataFrame(rows, columns=["i", "d", "end", "peak"])
    frame["wave_id"] = frame.i * v.nd + frame.d
    assert counts["eligible"] == sum(counts[k] for k in ("tail", "blocked_open", "delist", "evaluable"))
    assert frame.wave_id.is_unique and frame.groupby("i").d.diff().dropna().ge(60).all()
    table("waves", frame)
    counts["waves"] = len(frame)
    return set(frame.wave_id), counts


def independent_lot(v, i, d, due, support):
    """One confirmation, one next opening attempt. No slot, rank, cash or subsequent signals."""
    start = d + 1
    if start == v.nd:
        return "NO_NEXT", -1, None
    status = opening(v, i, start, True)
    if status != "FILLED":
        return status, -1, None
    if support is not None:
        for day in range(start, min(v.nd, start + 60)):
            if v.term[i] == day:
                return "DELIST_MARK", -1, None
            if whole_exit(v, i, start, day, support):
                due = day + 1
                break
    if due is not None:
        assert due > start
        for end in range(due, v.nd):
            if v.term[i] >= 0 and end > v.term[i]:
                break
            if opening(v, i, end, False) == "FILLED":
                buy, sell = FEES[75]
                return "CLOSED", end, v.o[i, end] * (1 - sell) / (v.o[i, start] * (1 + buy)) - 1
    return ("DELIST_MARK" if v.term[i] >= 0 else "OPEN_MTM"), -1, None


def opportunity_set(v, waveset, read_table):
    """Full standalone signal stream plus the two clocks' pre-K order streams."""
    summary = []
    for policy in (Native(v, v.elig), Demand(v, bitmap=False)):
        arm = policy.name
        rows, unique = [], {}
        for d in range(v.nd):
            for rank, (i, a, _, (due, _), support) in enumerate(policy.offer(d, {}, set()), 1):
                outcome = independent_lot(v, i, d, due, support)
                unique[i, d, a] = outcome
                rows.append((i, d, a, rank, *outcome))
        frame = pd.DataFrame(rows, columns="i d a rank status end net".split())
        assert not frame.duplicated(["i", "d"]).any()
        table("standalone_" + arm, frame)
        summary.append(signal_stats(frame, "FREE", arm, waveset, v.nd))
        for clock in ("R08", "R03"):
            tag = clock + "_" + arm + "_75"
            orders = read_table(tag + "_ranking")
            results = []
            for i, d, a in orders[["i", "d", "a"]].itertuples(index=False, name=None):
                if (i, d, a) not in unique:
                    assert arm == "A"
                    support = next(z.support for z in v.seeds[a] if z.i == i)
                    unique[i, d, a] = independent_lot(v, i, d, None, support)
                results.append(unique[i, d, a])
            orders[["status", "end", "net"]] = pd.DataFrame(results)
            fills = read_table(tag + "_lots")
            actual = fills[fills.state == "CLOSED"].rename(columns={"decision": "d"})
            joint = actual.merge(orders, on=["i", "d"], suffixes=("_actual", "_free"), validate="1:1")
            assert len(joint) == len(actual)
            assert np.allclose(joint.net_actual, joint.net_free, rtol=0, atol=1e-12)
            summary.append(signal_stats(orders, clock + "_PRE_K", arm, waveset, v.nd))
            table(tag + "_pre_k", orders)
    return summary


def signal_stats(events, clock, arm, waveset, nd):
    net = events.loc[events.status == "CLOSED", "net"]
    status = events.status.value_counts().to_dict()
    hits = (events.i * nd + events.d).isin(waveset)
    return dict(clock=clock, arm=arm, confirmations=len(events), closed=len(net), states=status,
                mean=net.mean(), win=net.gt(0).mean(), p05=net.quantile(.05), p10=net.quantile(.10),
                all_hits=int(hits.sum()), top5_hits=int((hits & events["rank"].le(5)).sum()),
                all_recall=hits.mean() * len(events) / len(waveset),
                top5_recall=int((hits & events["rank"].le(5)).sum()) / len(waveset))


def seed_diagnostics(v):
    """Post-hoc counter only. The account is never advanced or modified here."""
    records = []
    for day, group in enumerate(v.seeds):
        for x in group:
            b = -1
            end = min(v.nd - 1, day + 6)
            state = "WAIT"
            for t in range(day + 1, end + 1):
                state, b, _, _ = transition(v, x, t, b)
                if state != "WAIT":
                    end = t
                    break
            records.append((x.i, day, end, b, state))
    frame = pd.DataFrame(records, columns="i a finish b result".split())
    assert not frame.duplicated(["i", "a"]).any()
    table("independent_seed_checks", frame)
    return frame


def blockade(v, tag, decisions, waveset, read_table):
    bitmap = read_table(tag + "_mask")
    original = bitmap[(bitmap.truth & 127) == 127].copy()
    codes = (original.truth.to_numpy() >> 8) & 7
    assert np.isin(codes, [0, 1, 2, 4]).all()
    original["blocked"] = codes
    watch = original[original.blocked == 1]
    assert (watch.d - watch.active_a).between(1, 6).all()
    matched = original[["i", "d", "blocked"]].rename(columns={"d": "a"}).merge(
        decisions, on=["i", "a"], validate="1:1")
    assert len(matched) == len(decisions)
    assert (matched.blocked == 0).sum() == (original.first_failure == 0).sum()
    orders = read_table(tag + "_ranking")
    top = orders[orders["rank"] <= 5]
    found = set(top.i * v.nd + top.d) & waveset
    all_found = set(orders.i * v.nd + orders.d) & waveset
    unblocked = matched[(matched.blocked == 0) & (matched.result == "CONFIRM")]
    assert set(zip(unblocked.i, unblocked.finish, unblocked.a)) == set(zip(orders.i, orders.d, orders.a))
    credit = set()
    rows = []
    for code, role in [(1, "WATCH"), (2, "HELD"), (4, "COOLDOWN")]:
        data = matched[matched.blocked == code]
        confirms = data[data.result == "CONFIRM"]
        hits = set(confirms.i * v.nd + confirms.finish) & waveset
        missed = hits - found
        unique = missed - credit
        credit.update(unique)
        rows.append(dict(bucket=role, count=len(data), confirms=len(confirms), censored=int(data.result.eq("WAIT").sum()),
                         hypothetical_wave_hits=len(hits), missed_vs_top5=len(missed), missed_vs_any=len(hits - all_found),
                         unique_missed=len(unique), share_of_all_waves=len(unique) / len(waveset),
                         share_of_missed=len(unique) / (len(waveset) - len(found)),
                         missed_given_hit=len(missed) / len(hits) if hits else None))
    assert len(matched) == (matched.blocked == 0).sum() + sum(r["count"] for r in rows)
    return rows
