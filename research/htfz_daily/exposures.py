"""Post-seal denominators, coverage, daily ranks and independent three-stage checks."""
from .io import np, pd, table

SEGMENTS = ((2006, 2014), (2015, 2021), (2017, 2021))
DEFENSIVE = {"银行", "新型电力", "水力发电", "火力发电", "热电"}


def lag(a, n=1):
    out = np.empty_like(a, dtype=float)
    out[:, :n] = np.nan
    out[:, n:] = a[:, :-n]
    return out


def rolling(a, n, op="median"):
    return getattr(pd.DataFrame(a.T).rolling(n, min_periods=n), op)().to_numpy().T


def rank(v, a, groups=False):
    ranks = v.blank()
    for day in range(v.nd):
        ids = np.flatnonzero(v.elig[:, day] & np.isfinite(a[:, day]))
        for q in np.unique(v.group[ids, day]) if groups else (None,):
            which = ids if q is None else ids[v.group[ids, day] == q]
            if len(which) < (20 if groups else 1):
                continue
            x = a[which, day]
            order = np.argsort(x, kind="stable")
            values = x[order]
            lo = np.flatnonzero(np.r_[True, values[1:] != values[:-1]])
            hi = np.r_[lo[1:], len(values)]
            ranks[which[order], day] = np.repeat((lo + hi) / (2 * len(values)), hi - lo)
    return ranks


def coverage(v):
    result = []
    for first, last in SEGMENTS:
        days = (v.cal.year >= first) & (v.cal.year <= last)
        for cohort, data in [("source", v.present), ("base_M2", v.m2), ("decision", v.elig)]:
            i, d = np.nonzero(data & days[None, :])
            for key, ok in (("ST", v.st[i, d] >= 0), ("trade", v.trade[i, d] >= 0),
                            ("MV", np.isfinite(v.cap[i, d])), ("industry", v.industry[i, d] >= 0),
                            ("MV_Dminus1_Q", np.isfinite(v.qcap[i, d])),
                            ("industry_lowvol", (v.industry[i, d] >= 0) & np.isfinite(v.qvol[i, d]))):
                result.append(dict(period=f"{first}-{last}", cohort=cohort, layer=key, days=int(days.sum()),
                                   covered_days=len(np.unique(d[ok])), expected=len(i), known=int(ok.sum()),
                                   unknown=int((~ok).sum()), coverage=ok.mean(), status="UNKNOWN" if not ok.any() else "PARTIAL"))
    return result


def prepare(v):
    raw = v.tradable
    previous = lag(v.c)
    with np.errstate(invalid="ignore", divide="ignore"):
        v.qamp = rank(v, rolling(np.where(raw, (v.h - v.l) / previous, np.nan), 60), True)
        v.qturn = rank(v, rolling(np.where(raw & (v.shares > 0), v.vol / v.shares, np.nan), 60), True)
        v.qvol = rank(v, rolling(np.where(raw, v.c / previous - 1, np.nan), 60, "std"), True)
        v.qcap = lag(rank(v, v.cap))
        v.qamount = rank(v, rolling(np.where(raw, v.amt, np.nan), 20, "mean"))
        origin = v.blank()
        for i in range(v.n):
            t = np.flatnonzero(raw[i])
            origin[i, t[5:]] = v.c[i, t[:-5]]
        v.pulse = v.c / origin - 1
        v.qpulse = rank(v, v.pulse)
    v.history = rolling(raw.astype(float), 76, "sum") == 76
    return coverage(v)


def r02_structure(v, pairs):
    """R02 frozen structural audit only, restricted to entry dates. No A3 trading or EDGE screen."""
    valid = v.valid
    qliq = rank(v, lag(rolling(np.where(valid, v.amt, np.nan), 20)), True)
    span = rolling(valid.astype(float), 25, "sum") == 25
    recent = rolling(valid.astype(float), 6, "sum") == 6
    r = v.c / lag(v.c, 5) - 1
    qr = rank(v, np.where(recent, r, np.nan), True)
    answer = set()
    for i, d in pairs:
        for a in range(max(24, d - 11), d - 3):
            if not (v.elig[i, a] and span[i, a] and r[i, a] > 0 and qr[i, a] >= .80 and qliq[i, a - 4] >= .20):
                continue
            volume = v.vol[i, a - 4:a + 1]
            rel = volume / np.median(v.vol[i, a - 24:a - 4])
            p = volume / volume.sum()
            if not (np.sign(np.diff(v.c[i, a - 5:a + 1])).sum() >= 3 and rel.mean() >= 1.5
                    and (rel > 1).sum() >= 3 and (np.diff(rel) > 0).sum() >= 3
                    and -(p * np.log(p)).sum() / np.log(5.) >= .85):
                continue
            high = v.h[i, a - 4:a + 1].max()
            support = v.c[i, a - 5]
            for j in range(a + 1, d + 1):
                if not v.elig[i, j]:
                    break
                if j - a >= 4:
                    retrace = (high - v.l[i, a + 1:j].min()) / (high - support)
                    pull = np.median(v.vol[i, a + 1:j])
                    if (.20 <= retrace <= .60 and pull <= .8 * np.median(volume) and v.c[i, j - 1] < v.c[i, a]
                            and v.c[i, j] > v.h[i, j - 2:j].max() and v.vol[i, j] > pull):
                        if j == d:
                            answer.add((i, d))
                        break
                if v.l[i, j] < support or (high - v.l[i, j]) / (high - support) > .60:
                    break
    return answer


def signal_distribution(v, tag, orders):
    i = orders.i.to_numpy()
    d = orders.d.to_numpy()
    a = orders.a.to_numpy()
    assert (a >= 0).all()
    frame = orders.copy()
    frame["pulse"] = v.pulse[i, a]
    frame["pulse_q"] = v.qpulse[i, a]
    frame["mv_q"] = v.qcap[i, d]
    frame["amount_q"] = v.qamount[i, d]
    table(tag + "_distribution", frame)
    rows = []
    for first, last in ((2006, 2021), *SEGMENTS):
        data = frame[(v.cal.year[d] >= first) & (v.cal.year[d] <= last)]
        for k in ["pulse", "pulse_q", "mv_q", "amount_q"]:
            x = data[k].dropna()
            stats = dict(zip(("P10", "P25", "P50", "P75", "P90"), x.quantile([.10, .25, .50, .75, .90]), strict=True)) if len(x) else {}
            if k != "pulse":
                stats["quintiles"] = np.histogram(x, [0, .2, .4, .6, .8, 1])[0].tolist()
            rows.append(dict(period=f"{first}-{last}", measure=k, valid=len(x), unknown=len(data)-len(x), **stats))
    return rows


def risk_table(v, tag, lots, anchors, legacy):
    rows = []
    for x in lots.itertuples():
        i, d = x.i, x.decision
        if x.anchor >= 0:
            a = x.anchor
            assert (i, d) in anchors and d - 6 <= a <= d - 3 and d < x.start
        else:
            a = anchors.get((i, d), -1)
        t = a - 5 if a >= 0 else d - 16
        sector = v.tags.get(v.industry[i, d])
        rows.append((i, d, a, (i, d) in legacy, v.history[i, d], v.qamp[i, t] if t >= 0 else np.nan,
                     v.qturn[i, t] if t >= 0 else np.nan, v.qvol[i, d], v.qcap[i, d], sector, x.profit))
    frame = pd.DataFrame(rows, columns="i d a prior_pattern history amp_q turn_q vol_q cap_q sector contribution".split())
    table(tag + "_style", frame)
    results = []
    for first, last in ((2006, 2021), *SEGMENTS):
        years = v.cal.year[frame.d.to_numpy()]
        x = frame.loc[(years >= first) & (years <= last)]
        size_ok = x.cap_q.notna()
        ind_ok = x.sector.notna() & x.vol_q.notna()
        small = x.cap_q.le(.10)
        low = x.vol_q.le(.20) & x.sector.isin(DEFENSIVE)
        results.append(dict(period=f"{first}-{last}", count=len(x), mv_known=int(size_ok.sum()),
                            micro=int(small.sum()), micro_share=small[size_ok].mean() if size_ok.any() else None,
                            sector_and_vol=int(ind_ok.sum()), low_bank_power=int(low.sum()),
                            defensive_share=low[ind_ok].mean() if ind_ok.any() else None,
                            st_known=int((v.st[x.i, x.d] >= 0).sum()), trade_known=int((v.trade[x.i, x.d] >= 0).sum()),
                            industry_known=int(x.sector.notna().sum()), pattern=int(x.a.ge(0).sum()),
                            r02_pattern=int(x.prior_pattern.sum()), history=int(x.history.sum()),
                            amp_known=int(x.amp_q.count()), turn_known=int(x.turn_q.count()),
                            amp_q=x.amp_q.median() if x.amp_q.count() else None,
                            turn_q=x.turn_q.median() if x.turn_q.count() else None,
                            warnings=int(v.warning[x.i, x.d].sum()), derived=int(v.derived[x.i, x.d].sum())))
    industries = []
    for group, observed in frame.groupby(frame.sector.fillna("UNKNOWN")):
        industries.append(dict(industry=group, count=len(observed), weight=len(observed)/len(frame),
                               contribution=observed.contribution.sum()))
    return results, industries
