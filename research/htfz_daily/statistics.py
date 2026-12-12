"""Paired primary inference and descriptive clock diagnostics on signed outputs."""
import hashlib

from .io import ARCHIVE, INPUT, ROOT, np, pd, pq, read, save, sha, verified


def data(name):
    return pd.read_parquet(ARCHIVE / (name + ".parquet"))


def inference(values):
    n = len(values)
    assert values.shape == (3890, 3) and np.isfinite(values).all()
    generator = np.random.Generator(np.random.PCG64(2026121206))
    sums = np.vstack([np.zeros(3), values.cumsum(axis=0)])
    mean, tests = values.mean(axis=0), []
    for size in (120, 60):
        blocks = (n + size - 1) // size
        start = generator.integers(0, n - size + 1, size=(10000, blocks))
        digest = hashlib.sha256(start.astype("<i8").tobytes()).hexdigest()
        length = np.full(blocks, size)
        length[-1] = n - size * (blocks - 1)
        samples = (sums[start + length] - sums[start]).sum(1) / n
        for j in (0, 1, 9999):
            sample = (start[j][:, None] + np.arange(size)).ravel()[:n]
            assert np.max(np.abs(values[sample].mean(axis=0) - samples[j])) < 1e-14
        bottom, top = np.quantile(samples, [.025, .975], axis=0, method="linear")
        for col, name in enumerate(("relative60", "absolute75", "relative75")):
            p = (1 + np.count_nonzero(samples[:, col] - mean[col] >= mean[col])) / 10001
            tests.append(dict(block=size, metric=name, mean=mean[col], low=bottom[col], high=top[col],
                              p=p, repetitions=10000, index_sha=digest))
    last = 0.
    for i, row in enumerate(sorted(tests, key=lambda x: x["p"])):
        last = min(1., max(last, (6 - i) * row["p"]))
        row.update(holm=last, passed=last < .05 and row["low"] > 0)
    return tests


def references():
    paths = INPUT["refs"]
    old, b1, dates = {}, {}, set()
    for name, spec in paths.items():
        if name == "B1":
            b = pq.ParquetFile(verified(spec)).read(columns=["signal_date", "entry_codes"]).to_pandas()
            for day, names in b.itertuples(index=False, name=None):
                assert str(day)[:10] <= "2021-12-31"
                b1[str(day)[:10]] = set(names.split("|")) if isinstance(names, str) and names else set()
            continue
        assert 2008 <= int(name) <= 2021
        cols = "trade_date ts_code model_tag market_regime stock_guard_pass market_gate_on top5_flag target_position_weight".split()
        q = pq.ParquetFile(verified(spec)).read(columns=cols).to_pandas()
        assert q.model_tag.eq("OLD28").all() and pd.to_datetime(q.trade_date).dt.year.eq(int(name)).all()
        q.trade_date = q.trade_date.astype(str).str[:10]
        dates.update(q.trade_date)
        r = q.market_regime.eq("R1")
        old.update({t: set() for t in q.loc[r, "trade_date"].unique()})
        selected = q[r & q.market_gate_on & q.stock_guard_pass & q.top5_flag & q.target_position_weight.gt(0)]
        for day, group in selected.groupby("trade_date"):
            assert len(group) <= 5 and group.ts_code.is_unique
            old[day] = set(group.ts_code)
    return {"OLD28_R1": old, "B1_60_dev": b1}, len(dates)


def overlaps(signals, refs, idx):
    results = []
    for cut, subset in (("top5", signals[signals["rank"] <= 5]), ("all", signals)):
        picks = {idx["dates"][d]: {idx["symbols"][i] for i in g.i} for d, g in subset.groupby("d")}
        for name, other in refs.items():
            common = set(picks) & {d for d, x in other.items() if x}
            for label, days in (("active_both", common), ("reference_days", set(other))):
                num = sum(len(picks.get(d, set()) & other[d]) for d in days)
                den = sum(len(picks.get(d, set()) | other[d]) for d in days)
                results.append(dict(reference=name, cut=cut, days=len(days), scope=label, intersection=num, union=den,
                                    jaccard=num / den if den else None, full_period="CANNOT_CONFIRM"))
    return results


def metrics(tag, days, waveset, stock_names, counts):
    b = data(tag + "_lots")
    ranks = data(tag + "_ranking")
    candidates = ranks.i * len(days) + ranks.d
    top = set(candidates[ranks["rank"] <= 5])
    fills = set(b.i * len(days) + b.decision)
    assert len(fills) == len(b) and candidates.is_unique
    closed = b[b.state == "CLOSED"]
    assert closed.net.notna().all() and b.loc[b.state != "CLOSED", "net"].isna().all()
    net = closed.net
    fees = counts["orders"]
    nav = days.nav.iloc[-1]
    assert abs(np.log(nav) - days.logret.sum()) < 1e-12
    raw = data(tag + "_pnl")
    total = raw.groupby("day").profit.sum().reindex(days.index, fill_value=0.)
    prev = days.nav.shift(fill_value=1.)
    assert abs(prev + total - days.nav).max() < 1e-11
    leaders = b.groupby("i").profit.sum().sort_values(ascending=False, kind="stable").head(5)
    zeroed = raw[raw.i.isin(leaders.index)].groupby("day").profit.sum().reindex(days.index, fill_value=0.)
    stress = (1 + (total - zeroed) / prev).prod()
    year = np.expm1(days.groupby(days.date.str[:4]).logret.sum())
    worst = days.drawdown.idxmax()
    peak = days.nav.iloc[:worst + 1].idxmax()
    view = dict(nav=nav, annual=nav**(252 / len(days)) - 1, log_mean=days.logret.mean(),
                max_dd=days.drawdown.max(), dd_peak=days.date[peak], dd_low=days.date[worst],
                confirms=len(ranks), signal_dates=ranks.d.nunique(), signal_names=ranks.i.nunique(),
                buys=len(b), closed=len(closed), open_mtm=int(b.state.eq("OPEN_MTM").sum()),
                forced_marks=int(b.state.eq("FORCED_MARK").sum()), net_mean=net.mean(), win=net.gt(0).mean(),
                p05=net.quantile(.05), p10=net.quantile(.10), payoff=-net[net > 0].mean()/net[net < 0].mean(),
                ge30=int(net.ge(.30).sum()), ge50=int(net.ge(.50).sum()), rate30=net.ge(.30).mean(),
                rate50=net.ge(.50).mean(), all30=net.ge(.30).sum()/len(b),
                utilization=1-days.cash_ratio.mean(), turnover=days.turnover.sum(), annual_turnover=days.turnover.mean()*252,
                short_share=(closed.end - closed.start).lt(20).mean(), halt_slots=int(days.halted.sum()),
                buy_limit_up=fees.get("BUY_LIMIT_UP", 0), sell_limit_down=fees.get("SELL_LIMIT_DOWN", 0),
                no_slot=fees.get("BUY_NO_SLOT", 0), top_hits=len(top & waveset), all_hits=len(set(candidates) & waveset),
                hit_and_bought=len(top & waveset & fills), top_recall=len(top & waveset)/len(waveset),
                wave_n=len(waveset), profitable_years=int(year.gt(0).sum()), top5_names=[stock_names[i] for i in leaders.index],
                top5_contribution=leaders.sum(), drop5_nav=stress, breadth=b.i.nunique())
    return view, year.to_dict()


def compare(perf, style, gate, bp, clock):
    def pair(view):
        return [view[f"{clock}_{arm}_{bp}"] for arm in ("0", "A")]
    base, arm = pair(perf)
    old, new = (r[0] for r in pair(style))
    return dict(short_ok=arm["short_share"] <= base["short_share"],
                turnover_ok=arm["annual_turnover"] <= base["annual_turnover"],
                known_micro_ok=new["micro_share"] <= old["micro_share"],
                known_defensive_ok=new["defensive_share"] <= old["defensive_share"],
                right_tail_ok=arm["rate30"] >= base["rate30"] and arm["all30"] >= base["all30"],
                primary_pattern_ok=new["pattern"] == new["count"],
                legacy_pattern_ok=new["r02_pattern"]/new["count"] >= old["r02_pattern"]/old["count"],
                observed_style_ok=all(new[k] >= max(.5, old[k]) for k in ("amp_q", "turn_q")),
                style_complete=all(q[k] == q["count"] for q in (old, new)
                                   for k in ("mv_known", "sector_and_vol", "history", "amp_known", "turn_known")),
                relative=arm["log_mean"] - base["log_mean"], absolute=arm["log_mean"],
                drop5_ok=arm["drop5_nav"] > max(1, base["nav"]),
                historical_margin=arm["nav"] - gate["checks"][str(bp)]["reference"])


def summarize():
    for seal in ("sealed", "evaluation"):
        assert all(sha(ARCHIVE / k) == h for k, h in read(ARCHIVE / (seal + ".json"))["files"].items())
    gate = read(ROOT / "checks/gate.json")
    idx, accounts = read(ARCHIVE / "index.json"), read(ARCHIVE / "accounts.json")
    diag = read(ARCHIVE / "diagnosis.json")
    wave_set = set(data("waves").wave_id)
    refs, annual_days = references()
    perf, years, js, paths, acceptance = {}, {}, {}, {}, {}
    for tag, info in accounts.items():
        days = data(tag + "_days")
        assert days.date.tolist() == idx["dates"]
        perf[tag], years[tag] = metrics(tag, days, wave_set, idx["symbols"], info)
        paths[tag] = days.logret.to_numpy()
        if "_A_" in tag:
            js[tag] = overlaps(data(tag + "_ranking"), refs, idx)
    signs = {}
    for clock in ("R08", "R03"):
        for fee in (60, 75):
            acceptance[f"{clock}_{fee}"] = compare(perf, diag["risks"], gate, fee, clock)
        a, b = acceptance[clock + "_60"], acceptance[clock + "_75"]
        signs[clock] = [a["relative"], b["absolute"], b["relative"]]
    primary_pass = all(x > 0 for x in signs["R08"])
    conflict = primary_pass and any(x < 0 for x in signs["R03"])
    values = np.column_stack([paths["R08_A_60"] - paths["R08_0_60"], paths["R08_A_75"],
                              paths["R08_A_75"] - paths["R08_0_75"]])
    b5 = inference(values)
    flags = [acceptance["R08_" + fee] for fee in ("60", "75")]
    identity = "FAIL" if any(not z["short_ok"] or not z["turnover_ok"] for z in flags) else "CANNOT_CONFIRM"
    right = "CANNOT_CONFIRM" if all(z["right_tail_ok"] for z in flags) else "FAIL"
    returns = primary_pass and all(z["historical_margin"] > 0 for z in flags)
    b5_ok = all(x["passed"] for x in b5)
    b4_ok = all(z["primary_pattern_ok"] and z["legacy_pattern_ok"] for z in flags)
    locks = dict(identity=identity, right_tail=right, returns="PASS_DIAGNOSTIC" if returns else "FAIL",
                 B2="NOT_CLAIMED", B4="CANNOT_CONFIRM" if b4_ok else "FAIL", B5=sum(x["passed"] for x in b5),
                 boundary="CANNOT_CONFIRM" if b4_ok and b5_ok else "FAIL",
                 drop5_75=acceptance["R08_75"]["drop5_ok"], P2="CANNOT_CONFIRM", full_old28="CANNOT_CONFIRM",
                 leg193="CANNOT_CONFIRM", clock_conflict=conflict)
    verdict = "CANNOT_CONFIRM" if conflict else ("FAIL_UNDER_PARTIAL_PIT" if "FAIL" in locks.values()
                                                 or not locks["drop5_75"] else "CANNOT_CONFIRM")
    return dict(scores=perf, annual=years, comparisons=acceptance, references=js, annual_file_days=annual_days,
                signs=signs, paired_mean_gates=primary_pass, tests=b5, locks=locks, verdict=verdict)


if __name__ == "__main__":
    result = summarize()
    save(ARCHIVE / "statistics.json", result)
    print(result["locks"], result["verdict"])
