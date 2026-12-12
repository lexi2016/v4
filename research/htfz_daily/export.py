"""Lossless local ledger references, compact daily and audit CSVs for reviewers."""
import csv
import math

from .io import ARCHIVE, ROOT, PIT, pd, np, read, save, verified, record
from .statistics import data

METRICS = "section clock arm cost_bp segment group metric value".split()
DETAIL = "symbol anchor confirmation entry_day exit_day rank state rule entry_px exit_px units amount buy_fee sell_fee net pnl suspended_days".split()


def money_bridge(lots, daily):
    closed = lots[lots.state == "CLOSED"]
    actual = closed.profit.sum()
    carry = lots[lots.state != "CLOSED"].profit.sum()
    simple = daily.nav / daily.nav.shift(fill_value=1.) - 1
    assert abs(1 + actual + carry - daily.nav.iloc[-1]) < 1e-11
    return dict(closed_profit=actual, marks=carry, weighted_mean=actual / closed.cost.sum(),
                arithmetic_mean=closed.net.mean(), simple_sum=simple.sum(), log_sum=daily.logret.sum(),
                compounding_gap=daily.logret.sum() - simple.sum())


def audit_rows(stats, diag, index, accounts):
    dates, names = index["dates"], index["symbols"]
    rows = []

    def add(section, bucket, values, tag="", segment="", field=""):
        clock, arm, bp = tag.split("_") if tag else ("", "", "")
        for key, val in values.items():
            metric = field + str(key)
            if isinstance(val, dict):
                add(section, bucket, val, tag, segment, metric + ".")
                continue
            if isinstance(val, (list, tuple)):
                val = "|".join(map(str, val))
            if val is None:
                val = "UNKNOWN"
            rows.append([section, clock, arm, bp, segment, bucket, metric, val])

    add("VERDICT", "diagnostic", dict(verdict=stats["verdict"], **stats["locks"]))
    add("WAVES", "H60", diag["waves"])
    for fee, gate in read(ROOT / "checks/gate.json")["checks"].items():
        add("DRIFT", "R08_original", gate, "R08_0_" + fee)
    for x in diag["free"]:
        label = x["clock"].split("_")[0] + "_" + x["arm"] + "_75"
        add("ALL_SIGNAL_75", x["clock"], x, label)
    for item in diag["coverage"]:
        add("COVERAGE", item["cohort"] + "/" + item["layer"], item, segment=item["period"])
    for item in stats["tests"]:
        add("B5", str(item["block"]) + "/" + item["metric"], item, "R08_A_" + ("60" if item["metric"] == "relative60" else "75"))
    for clock, flag in stats["signs"].items():
        add("CLOCK", clock, dict(zip(("rel60", "abs75", "rel75"), flag)))
    for tag, comparisons in stats["comparisons"].items():
        add("LOCK_DETAIL", "A_vs_0", comparisons, tag.replace("_", "_A_"))
    for flag, nameset in [("truth_bit", index["field_bits"]), ("first_failure", index["first_failure"]),
                           ("observation_state", index["event_status"])]:
        add("CODEBOOK", flag, dict(enumerate(nameset)))
    add("GAPS", "industry", {"dates": index["industry_gaps"]}, segment="2017-2021")
    for item in read(PIT / "manifest.json")["files"]:
        if item["layer"] == "mv":
            f = pd.read_parquet(verified(item))
            for x in f[f.arithmetic_warning | f.derived].itertuples():
                add("MV_NOTICES", x.ts_code, dict(warning=x.arithmetic_warning, derived=x.derived), segment=x.trade_date)
        if item["layer"] == "st" and item["withheld"][0]:
            n, first, last = item["withheld"]
            add("ST_UNKNOWN", "000995.SZ", dict(count=n, first=first, last=last), segment=first[:4])
    waves = set(data("waves").wave_id)
    bridges = {}
    for tag, score in stats["scores"].items():
        day, b = data(tag + "_days"), data(tag + "_lots")
        bridges[tag] = money_bridge(b, day)
        add("EQUITY_BRIDGE", "actual", bridges[tag], tag)
        for why, frame in b[b.state == "CLOSED"].groupby("reason"):
            add("EXIT", why, dict(count=len(frame), profit=frame.profit.sum(), ge30=frame.net.ge(.30).sum()), tag)
        add("ACCOUNT", "full", score, tag)
        add("ORDERS", "status", accounts[tag]["orders"], tag)
        for year, value in stats["annual"][tag].items():
            add("ANNUAL", "net", dict(ret=value), tag, year)
        for x in diag["risks"][tag]:
            item = x.copy()
            if not item["mv_known"]:
                item["micro"] = None
            if not item["sector_and_vol"]:
                item["low_bank_power"] = None
            add("STYLE_B4", "entry", item, tag, x["period"])
        for x in diag["industry"][tag]:
            add("INDUSTRY", x["industry"], x, tag)
        if "_A_" not in tag:
            continue
        add("BITMAP", "first_and_state", accounts[tag]["bitmap"], tag)
        mask = data(tag + "_mask")
        eligible = mask.loc[(mask.truth & (1 << 7)) != 0]
        assert len(eligible) == index["eligible"] and not mask.duplicated(["i", "d"]).any()
        for bit, key in enumerate(index["field_bits"]):
            known = int(((eligible.known.to_numpy() >> bit) & 1).sum())
            true = int(((eligible.truth.to_numpy() >> bit) & 1).sum())
            add("PREDICATE", key, dict(true=true, false=known - true, unknown_or_na=len(eligible) - known), tag)
        del mask, eligible
        for x in stats["references"][tag]:
            key = "/".join((x["reference"], x["cut"], x["scope"]))
            add("IDENTITY", key, x, tag)
        for x in diag["block"][tag]:
            add("BLOCKS", x["bucket"], x, tag)
        for x in diag["distribution"][tag]:
            series = data(tag + "_distribution")
            y0, y1 = x["period"].split("-")
            z = series[series.d.between(next(j for j, d in enumerate(dates) if d[:4] == y0),
                                        max(j for j, d in enumerate(dates) if d[:4] == y1))]
            valid = z[x["measure"]].dropna()
            assert len(valid) == x["valid"]
            if len(valid):
                x["P90"] = valid.quantile(.90)
            add("SIGNAL_DIST", x["measure"], x, tag, x["period"])
        rank = data(tag + "_ranking")
        events = rank[(rank.i * len(dates) + rank.d).isin(waves) & rank["rank"].le(5)]
        orders = data(tag + "_orders")
        actual = events.merge(orders[orders.side == "BUY"], on=["i", "d", "rank"], validate="1:1")
        assert len(actual) == score["top_hits"]
        add("H60_ATTEMPTS", "top5", actual.status.value_counts().to_dict(), tag)
        for e in actual.itertuples():
            add("H60_EVENT", names[e.i], dict(rank=e.rank, status=e.status), tag, dates[e.d])
    return rows, bridges


def export(target_nav, target_audit):
    stats, diag, index, books = (read(ARCHIVE / (s + ".json")) for s in ("statistics", "diagnosis", "index", "accounts"))
    rows, bridges = audit_rows(stats, diag, index, books)
    path_list = []
    with target_audit.open("x", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(METRICS + DETAIL)
        for row in rows:
            writer.writerow(row + [""] * len(DETAIL))
        for tag in books:
            clock, arm, fee = tag.split("_")
            daily = data(tag + "_days")
            daily.insert(0, "cost_bp", fee)
            daily.insert(0, "arm", arm)
            daily.insert(0, "clock", clock)
            path_list.append(daily)
            for x in data(tag + "_lots").itertuples():
                date = lambda d: index["dates"][d] if d >= 0 else ""
                fields = [index["symbols"][x.i], date(x.anchor), date(x.decision), date(x.start), date(x.end),
                          x.rank, x.state, x.kind + "/" + x.reason, x.entry, x.exit_price, x.qty, x.cost,
                          x.buy_fee, x.sell_fee, x.net, x.profit, x.halt_days]
                assert len(fields) == len(DETAIL)
                writer.writerow(["LOT", clock, arm, fee, "", "", "", ""] + [
                    (format(z, ".15g") if math.isfinite(z) else "") if isinstance(z, float) else z for z in fields])
    frame = pd.concat(path_list, ignore_index=True)
    assert len(frame) == 3890 * 8 and not frame.duplicated(["clock", "arm", "cost_bp", "date"]).any()
    frame.to_csv(target_nav, index=False, mode="x")
    save(ARCHIVE / "export.json", dict(nav=record(target_nav), audit=record(target_audit), cash=bridges,
                                     nav_rows=len(frame), aggregates=len(rows), lots=sum(v["lots"] for v in books.values())))
    print(target_nav.stat().st_size, target_audit.stat().st_size, len(frame))


if __name__ == "__main__":
    names = read(ARCHIVE / "delivery_names.json")
    export(*(ROOT / "payload" / name for name in names[:2]))
