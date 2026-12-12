"""Read-only custody and delivery checks. Does not import the account, research policy or evaluator."""
from .io import ARCHIVE, INPUT, PIT, ROOT, Path, json, np, pd, plain, read, record, sha, verified


def custody():
    history = INPUT["originals"]
    assert len(history) == len({x["path"] for x in history}) == len({x["id"] for x in history}) == 72
    result = {}
    for item in history + [INPUT["engine"]]:
        after = record(verified(item))
        result[item.get("id", "engine")] = dict(file=Path(item["path"]).name, size=after["bytes"],
                                               before=item["sha256"], after=after["sha256"])
    return result


def bounds():
    manifest = read(PIT / "manifest.json")
    raw = read(verified(INPUT["old"]["projection"]))["groups"]
    previous = read(verified(INPUT["old"]["prev_readset"]))["price"]
    assert raw == previous["accepted_groups"] and len(raw) == 16
    end = [x["date_max"].replace("-", "") for x in raw]
    for part in manifest["files"]:
        path = verified(part)
        assert path.stat().st_mode & 0o222 == 0
        dates = pd.read_parquet(path, columns=["trade_date"]).trade_date
        assert len(dates) == part["rows"] and dates.max() == part["max_date"]
        end.append(dates.max())
    idx = read(ARCHIVE / "index.json")
    end.append(max(idx["dates"]).replace("-", ""))
    count = sum(x > "20211231" for x in end)
    assert count == 0 and len(manifest["files"]) == 27
    return dict(open_count_gt_20211231=count, last=max(end), provenance="checked approved source segments, dates, actual study seals and Seatbelt denials, not a global OS trace",
                v4_authorized_groups=len(raw), v4_denied_groups=previous["rejected_REF_groups"],
                pit_partitions=len(manifest["files"]), study_calendar=len(idx["dates"]))


def masks():
    idx = read(ARCHIVE / "index.json")
    d = read(ARCHIVE / "diagnosis.json")
    proof = {}
    for name, summary in d["block"].items():
        file = ARCHIVE / (name + "_mask.parquet")
        f = pd.read_parquet(file)
        assert len(f) == len(f.drop_duplicates(["i", "d"]))
        assert ((f.truth & f.known) == f.truth).all()
        assert ((f.truth & 128) == 128).sum() == idx["eligible"]
        active = f.active_a >= 0
        assert (f.d[active] - f.active_a[active]).between(1, 6).all()
        base = f[(f.truth & 127) == 127]
        flags = (base.truth.to_numpy() >> 8) & 7
        counts = [int((flags == x).sum()) for x in (0, 1, 2, 4)]
        assert counts[1:] == [r["count"] for r in summary] and sum(counts) == idx["seeds"]
        assert (base.first_failure == 0).sum() == counts[0]
        proof[name] = dict(rows=len(f), eligible=idx["eligible"], accepted_watch_held_cooldown=counts, sha256=sha(file))
    return proof


def products():
    nav, audit, report, _ = [ROOT / "payload" / k for k in read(ARCHIVE / "delivery_names.json")]
    assert all(0 < p.stat().st_size <= 8500000 for p in (nav, audit, report))
    x = pd.read_csv(nav, float_precision="round_trip", dtype={"arm": str})
    y = pd.read_csv(audit, float_precision="round_trip", dtype={"arm": str})
    lots = y[y.section == "LOT"]
    metadata = read(ARCHIVE / "export.json")
    assert record(nav) == metadata["nav"] and record(audit) == metadata["audit"]
    assert len(x) == 8 * 3890 and len(lots) == metadata["lots"] == sum(
        b["lots"] for b in read(ARCHIVE / "accounts.json").values())
    assert len(y) - len(lots) == metadata["aggregates"]
    assert x.date.min() == "2006-01-04" and x.date.max() == "2021-12-31"
    assert not x.duplicated(["clock", "arm", "cost_bp", "date"]).any()
    stats = read(ARCHIVE / "statistics.json")
    worst = 0.
    for key, g in x.groupby(["clock", "arm", "cost_bp"]):
        clock, arm, fee = key
        events = lots[(lots.clock == clock) & (lots.arm == arm) & (lots.cost_bp == fee)]
        assert len(g) == 3890 and (g.positions <= 10).all() and (g.cash_ratio >= -1e-13).all()
        actual = events[events.state == "CLOSED"]
        assert events.loc[events.state != "CLOSED", "net"].isna().all()
        tag = f"{clock}_{arm}_{int(fee)}"
        ref = stats["scores"][tag]
        assert len(events) == ref["buys"] and len(actual) == ref["closed"]
        assert (actual.net >= .3).sum() == ref["ge30"]
        assert (actual.exit_day > actual.entry_day).all() and (events.entry_day > events.confirmation).all()
        assert abs(ref["nav"] - g.nav.iloc[-1]) < 1e-12
        worst = max(worst, abs(events.pnl.sum() + 1 - ref["nav"]),
                    abs(np.exp(g.logret.sum()) - ref["nav"]),
                    abs(1 - g.nav / g.nav.cummax().clip(lower=1.) - g.drawdown).max())
    assert worst < 1e-12
    for k in ("ALL_SIGNAL_75", "B5", "IDENTITY", "BLOCKS", "COVERAGE", "SIGNAL_DIST", "PREDICATE", "MV_NOTICES"):
        assert k in set(y.section)
    return dict(nav_rows=len(x), audit_rows=len(y), lots=len(lots), worst_numeric_residual=worst,
                files=[record(f) for f in (nav, audit, report)])


def run():
    for name in ("sealed", "evaluation"):
        assert all(sha(ARCHIVE / p) == value for p, value in read(ARCHIVE / (name + ".json"))["files"].items())
    print(json.dumps(dict(protected=custody(), boundary=bounds(), decision_masks=masks(), checked=products(),
                          status="PASS"), ensure_ascii=False, allow_nan=False, default=plain))


if __name__ == "__main__":
    run()
