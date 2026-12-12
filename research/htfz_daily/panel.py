"""Read a bounded in-memory price stream. Apply one shared eligibility mask."""
import sys
from types import SimpleNamespace as NS

from .io import INPUT, PIT, np, pa, pd, pq, read, verified
from .market import Market, events
from .projection import load


def supplement(v, panel, rows, mapping):
    """Fill execution flags only for eligible stocks without recorded Arm 0 events."""
    engine = load(verified(INPUT["engine"]), "daily_frozen_engine")
    sys.modules["governance20"] = NS(R04=PIT)
    sys.modules["replay17"] = NS(engine=engine, **{k: None for k in
        ("ARMS", "FIXED", "PRE", "Position", "bbi_line", "confirmations", "decide")})
    models = load(verified(INPUT["old"]["modelcode"]), "daily_frame")
    for symbol, frame in panel.loc[panel.ts_code.isin(rows)].groupby("ts_code", sort=False):
        i = mapping[symbol]
        raw, first = models.stock_frame(symbol, frame, v.cal)
        ind = engine.compute_causal_indicators(raw)
        block = i, slice(first, first + len(raw))
        v.live[block] = ~raw.is_halt.to_numpy()
        v.ok[block] = ind["bar_open_exec_valid"]
        v.lu[block], v.ld[block] = ind["open_lu"], ind["open_ld"]
        v.resume[i, first + ind["act"]] = ind["long_halt_after"]
        if v.delist[i]:
            v.term[i] = np.flatnonzero(v.live[i] & v.ready[i])[-1]


def consume(stream):
    with pa.ipc.open_stream(stream) as reader:
        panel = reader.read_all().to_pandas()
    cal, tapes = events()
    v = Market(cal, panel.ts_code.unique())
    assert len(panel) == 9158243 and v.n == 4522 and not panel.duplicated(["ts_code", "trade_date"]).any()
    si, di = pd.Index(v.names).get_indexer(panel.ts_code), cal.get_indexer(panel.trade_date)
    assert min(si.min(), di.min()) >= 0
    idx = si, di

    def field(key, boolean=False):
        values = np.zeros(v.shape, bool) if boolean else v.blank()
        values[idx] = panel[key]
        return values

    v.present = np.zeros(v.shape, bool)
    v.present[idx] = True
    v.m2, v.ready = field("m2", True), field("quote_ready", True)
    assert v.m2.sum() == 6587456
    v.delist = np.isin(v.names, panel.loc[panel.is_delist, "ts_code"].unique())
    v.source_st = field("isST") == 1
    v.factor, v.vol, v.amt = (field(k) for k in ("qfq_relative_factor", "volume", "amount"))
    # A constant per-symbol scale cancels in ratios. Only the current day's multiplier is used.
    v.factor /= v.factor[np.arange(v.n), np.argmax(np.isfinite(v.factor), axis=1)][:, None]
    v.h, v.l = field("raw_high") * v.factor, field("raw_low") * v.factor
    v.o, v.c = field("raw_open") * v.factor, field("raw_close") * v.factor
    missing = set(v.names[v.m2.any(axis=1)]) - set(tapes)
    assert len(missing) == 75
    for i, symbol in enumerate(v.names):
        if symbol in tapes:
            t = tapes[symbol]
            block = i, slice(t.first, t.first + len(t.halt))
            for prices, saved in ((v.o, t.adjusted_open), (v.c, t.adjusted_close)):
                assert np.allclose(prices[block], saved, atol=1e-13, rtol=1e-13, equal_nan=True)
    v.attach(tapes)
    supplement(v, panel, missing, dict(zip(v.names, range(v.n))))
    # No execution is needed for never-eligible names. They remain in coverage denominators.
    v.group = np.zeros(v.shape, np.uint8)
    v.no_limit = np.zeros(v.shape, bool)
    for i, c in enumerate(v.names):
        if c.startswith("002"):
            v.group[i, cal < "2021-04-06"] = 1
        if c.startswith(("300", "301")):
            v.group[i] = np.where(cal < "2020-08-24", 2, 3)
            if cal[np.argmax(v.present[i])] >= pd.Timestamp("2020-08-24"):
                v.no_limit[i] = v.live[i].cumsum() <= 5
        if c.startswith(("688", "689")):
            v.group[i] = 4
            v.no_limit[i] = v.live[i].cumsum() <= 5
    assert (v.m2 & v.live & ~v.source_st & ~v.no_limit).sum() == 6563094
    return v


def bind_layers(v):
    manifest = read(PIT / "manifest.json")
    assert manifest["registry"] == INPUT["registry"]["sha256"] and manifest["max_date"] == "20211231"
    v.st, v.trade, v.industry = (np.full(v.shape, -1, np.int16) for _ in range(3))
    v.cap, v.shares = v.blank(), v.blank()
    v.warning, v.derived = np.zeros(v.shape, bool), np.zeros(v.shape, bool)
    categories = {}
    sessions = set()
    valid_dates = pd.Index(v.cal.strftime("%Y%m%d"))
    for item in manifest["files"]:
        frame = pq.ParquetFile(verified(item), pre_buffer=False).read(use_threads=False).to_pandas()
        assert frame.trade_date.max() <= "20211231" and len(frame) == item["rows"]
        if item["layer"] == "industry":
            sessions.update(frame.trade_date.unique())
        index = pd.Index(v.names).get_indexer(frame.ts_code)
        take = index >= 0
        frame = frame[take]
        ix = index[take], valid_dates.get_indexer(frame.trade_date)
        assert ix[1].min() >= 0
        if item["layer"] == "st":
            v.st[ix] = frame.st_flag.fillna(-1)
        elif item["layer"] == "trade":
            v.trade[ix] = frame.trade_status.fillna(-1)
        elif item["layer"] == "mv":
            assert not np.isfinite(v.cap[ix]).any()
            v.cap[ix] = frame.circ_mv * 10000
            v.shares[ix] = frame.float_share * 10000
            v.warning[ix], v.derived[ix] = frame.arithmetic_warning, frame.derived
        else:
            tags = frame.industry.fillna("").str.strip()
            for tag in sorted(set(tags) - {""}):
                categories.setdefault(tag, len(categories))
            v.industry[ix] = tags.map(categories).fillna(-1)
    v.tags = {value: key for key, value in categories.items()}
    v.missing_industry = sorted(set(valid_dates[valid_dates >= "20170101"]) - sessions)
    later = (v.cal >= "2015-01-01")[None, :]
    # Structural pre-coverage unknowns are explicitly preserved. No 2015+ unknown risk pass.
    v.live &= ~later | (v.trade != 0)
    v.ok &= ~later | (v.trade == 1)
    v.tradable = v.ready & v.live & (~later | (v.trade == 1))
    v.valid = v.tradable & ~v.no_limit & ~v.source_st & (~later | (v.st == 0))
    v.elig = v.m2 & v.valid
    v.size = np.where(v.tradable & (v.factor > 0), v.vol / v.factor, np.nan)
    return v
