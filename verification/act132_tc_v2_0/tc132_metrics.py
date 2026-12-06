"""ACT-132 paired quote-proxy metrics, five-slot capital and audit products."""
from math import ceil, sqrt
import json
import zipfile

import numpy as np
import pandas as pd

from tc132_inputs import (BASE, BREADTH, DISPATCH, ENGINE_BASELINE, INDUSTRY, OUTPUT, PINS, POOL, ROUTING,
                          STAGE0, V15, V15_MODEL, WARM, WORK, check_pin, digest, projected, save_json)
from tc132_runner import (CANARY, COSTS, DICT, FLAGS, FREEZE, FREEZE_SEAL, HORIZONS, SCORE_FILE,
                          quote_status)

SUMMARY = OUTPUT / "TC20Y_V2_0_PROP_QFQ_2006_2026_SUMMARY.csv"
CURVES = OUTPUT / "TC20Y_V2_0_PROP_QFQ_5SLOT_CURVES_2006_2026.csv"
REPORT = OUTPUT / "ACT132_TC_V2_0_20Y_PK_REPORT_20261207.md"
PACKAGE = OUTPUT / "ACT132_TC_V2_0_20Y_PK_VERIFICATION_20261207.zip"
RECEIPT = WORK / "STAGE2_EXECUTION_RECEIPT.json"
MANIFEST = WORK / "INPUT_OUTPUT_SHA256.json"
NETWORK = WORK / "ZERO_NETWORK_ACCESS.json"
MODELS = ("V2.0", "V1.5", "COMMON_POOL_EW")
WINDOWS = (("PERIOD", 2006, 2012), ("PERIOD", 2013, 2017), ("PERIOD", 2018, 2024), ("PERIOD", 2025, 2026),
           ("PRIMARY", 2013, 2026), ("PRIMARY", 2022, 2026))
BOOTSTRAP_COUNT = 4999
BLOCK = 40
FAMILYWISE = .05 / (2 * len(HORIZONS))


def load_context(arrays):
    axis, sessions, codes, _, _, ordinals, pool_symbols = arrays
    check_pin(BREADTH)
    breadth = pd.read_csv(BREADTH, dtype={"trade_date": str})
    bdates = pd.DatetimeIndex(pd.to_datetime(breadth.trade_date, format="%Y%m%d"))
    observed = breadth.valid_b60.to_numpy()
    b = np.divide(breadth.above_ma60.to_numpy(), observed, out=np.full(len(observed), np.nan), where=observed > 0)
    previous = np.r_[np.full(5, np.nan), b[:-5]]
    r = np.select([b < .20, b < .3491, b < .554590], [1, 2, 3], default=4)
    r[(r == 4) & (b < previous)] = 5
    r[~np.isfinite(b) | ((r >= 4) & ~np.isfinite(previous))] = 0
    dates = bdates.get_indexer(sessions)
    if (dates < 0).any() or not bdates[bdates >= sessions[0]].equals(sessions):
        raise RuntimeError("20Y breadth and score axis mismatch")
    regimes = r[dates]
    routing = pd.read_csv(ROUTING)
    if (not pd.DatetimeIndex(pd.to_datetime(routing.trade_date)).equals(sessions)
            or not np.array_equal(routing.market_state, regimes)):
        raise RuntimeError("Frozen five-regime sidecar and independently applied routing differ")

    selections = []
    start = 0
    for frame in projected(V15, ["trade_date", "ts_code", "selected_rank"], "stage2", {}):
        stop = start + len(frame)
        if (not np.array_equal(axis.get_indexer(frame.trade_date), ordinals[start:stop])
                or not np.array_equal(codes.get_indexer(frame.ts_code), pool_symbols[start:stop])):
            raise RuntimeError(f"V1.5 row keys do not match pinned common pool at row {start}")
        selections.append(frame.loc[frame.selected_rank.notna()])
        start = stop
    if start != len(ordinals):
        raise RuntimeError("V1.5 row count and common pool mismatch")
    old = pd.concat(selections, ignore_index=True)
    grouped = old.groupby("trade_date", sort=False)
    if not np.array_equal(grouped.size().reindex(sessions, fill_value=0).to_numpy(), routing.selected_rows):
        raise RuntimeError("Frozen V1.5 selected count changed versus signed replay")
    picks = {}
    for session, frame in grouped:
        frame = frame.sort_values("selected_rank")
        if len(frame) > 5 or not np.array_equal(frame.selected_rank, np.arange(1, len(frame)+1)):
            raise RuntimeError("Invalid V1.5 selected rank sequence")
        picks[session] = codes.get_indexer(frame.ts_code)
    metadata = {"regime_routing_sha256": digest(ROUTING), "breadth_sha256": digest(BREADTH),
                "exact_v15_pool_rows": start, "v15_top_seats": len(old),
                "unknown_regime_sessions": int((regimes == 0).sum())}
    return regimes, [picks.get(d, np.array([], dtype=np.int64)) for d in sessions], metadata


class OutcomeBook:
    def __init__(self, arrays, regimes):
        self.axis, self.sessions, self.codes, self.cube, self.one_price, _, _ = arrays
        self.regimes = regimes
        n = len(self.sessions)
        shape = (3, len(HORIZONS), n)
        self.selected = np.zeros((3, n), dtype=np.int32)
        self.counts = np.zeros((6, *shape), dtype=np.int32)
        self.daily = np.full(shape, np.nan)
        self.seat_lists = [[[] for _ in HORIZONS] for _ in MODELS[:2]]
        self.complete = np.zeros((len(HORIZONS), n), dtype=bool)
        self.cash_gross = np.zeros((len(HORIZONS), n))
        self.cash_count = np.zeros((len(HORIZONS), n), dtype=np.int8)

    def add(self, i, day, ids, new_index, legacy_ids):
        indices = np.searchsorted(ids, legacy_ids)
        if not np.array_equal(ids[indices], legacy_ids):
            raise RuntimeError("Frozen legacy seat lies outside same common pool")
        self.selected[:, i] = [len(new_index), len(indices), len(ids)]
        for hi, h in enumerate(HORIZONS):
            status, entry, exit = quote_status(self.cube, self.one_price, day, ids, h)
            gross = np.full(len(ids), np.nan)
            eligible = status == 5
            if eligible.any():
                gross[eligible] = exit[eligible] / entry[eligible] - 1
            for m, subset in enumerate((new_index, indices, slice(None))):
                flags, values = status[subset], gross[subset]
                counts = np.bincount(flags, minlength=6)
                self.counts[:, m, hi, i] = counts
                usable = values[flags == 5]
                if usable.size:
                    self.daily[m, hi, i] = usable.mean()
                if m < 2:
                    self.seat_lists[m][hi].append(usable)
            new = self.counts[:, 0, hi, i]
            self.complete[hi, i] = not new[[0, 1, 2, 4]].any()
            self.cash_gross[hi, i] = np.nansum(gross[new_index])
            self.cash_count[hi, i] = new[5]


def windows(book):
    year = book.sessions.year.to_numpy()
    for scope, lo, hi in WINDOWS:
        yield scope, f"{lo}-{hi}", "ALL", (year >= lo) & (year <= hi)
    for y in range(2006, 2027):
        for r in range(1, 6):
            yield "ANNUAL_BY_REGIME", str(y), f"R{r}", (year == y) & (book.regimes == r)


def lower_bound(paired):
    """Circular 40-session blocks, preserving absent paired dates within blocks."""
    if np.isfinite(paired).sum() < 2 * BLOCK:
        return None
    rng = np.random.default_rng(132)
    blocks_per_rep = ceil(len(paired) / BLOCK)
    offsets = np.arange(BLOCK)
    est = np.empty(BOOTSTRAP_COUNT)
    for lo in range(0, BOOTSTRAP_COUNT, 64):
        hi = min(lo + 64, BOOTSTRAP_COUNT)
        starts = rng.integers(0, len(paired), size=(hi-lo, blocks_per_rep, 1))
        slots = ((starts + offsets) % len(paired)).reshape(hi-lo, -1)[:, :len(paired)]
        est[lo:hi] = np.nanmean(paired[slots], axis=1)
    return float(np.nanquantile(est, FAMILYWISE))


def row_stats(book, m, hi, mask, selectors):
    counts = book.counts[:, m, hi, mask].sum(axis=1)
    series = book.daily[m, hi, mask]
    if m == 2:
        values = series[np.isfinite(series)]
    else:
        selected = [book.seat_lists[m][hi][i] for i in selectors]
        values = np.concatenate(selected) if selected else np.array([])
    ew = book.daily[2, hi, mask]
    joint = np.isfinite(series) & np.isfinite(ew)
    diff = series - ew
    es_count = max(1, ceil(values.size * .05))
    if values.size:
        lo, high = np.quantile(values, [.01, .99])
        net = values.mean()
        median = np.median(values)
        winsor = np.clip(values, lo, high).mean()
        es05 = np.partition(values, es_count-1)[:es_count].mean()
    else:
        net = median = winsor = es05 = None

    selected_slots = int(book.selected[m, mask].sum())
    days = len(series)
    has_pick = int((book.selected[m, mask] > 0).sum())
    d1_verifiable = int(counts[3:6].sum())
    return {
        "sessions": days,
        "dates_with_seats": has_pick,
        "quote_proxy_dates": int(np.isfinite(series).sum()),
        "issue_coverage": has_pick / days if days else None,
        "slot_issue_rate": selected_slots / (5 * days) if m < 2 and days else None,
        "selected_seats": selected_slots,
        "mature_seats": int(counts[1:].sum()),
        "quote_proxy_usable_seats": int(counts[5]),
        "unresolved_mature_seats": int(counts[1]+counts[2]+counts[4]),
        "not_matured_seats": int(counts[0]),
        "d1_one_word_limit_excl_count": int(counts[3]),
        "d1_one_word_limit_excl_denominator": d1_verifiable,
        "d1_one_word_limit_excl_rate": counts[3] / d1_verifiable if d1_verifiable else None,
        "paired_vs_ew_days": int(joint.sum()),
        "excess_vs_ew_bp": float(diff[joint].mean() * 10000) if joint.any() else None,
    }, (net, median, winsor, es05), diff


def summary(book):
    rows = []
    for scope, label, regime, mask in windows(book):
        ids = np.flatnonzero(mask)
        for hi, h in enumerate(HORIZONS):
            for m, model in enumerate(MODELS):
                fields, estimates, daily_diff = row_stats(book, m, hi, mask, ids)
                bound = lower_bound(daily_diff) if m == 0 and scope == "PRIMARY" else None
                for bp in COSTS:
                    stats = {key: None if stat is None else float(stat - bp / 10000) for key, stat in
                             zip(("net_mean", "median", "winsor1_mean", "es05"), estimates, strict=True)}
                    paired = np.isfinite(daily_diff)
                    paired_model = book.daily[m, hi, mask][paired]
                    paired_ew = book.daily[2, hi, mask][paired]
                    rows.append({"scope": scope, "window": label, "regime": regime, "model": model,
                                 "horizon": h, "round_trip_bps": bp,
                                 "return_stat_unit": "decimal", "return_stat_weight": "paired_day_ew" if m == 2 else "usable_seat",
                                 **fields, **stats, "excess_lcb_bp": None if bound is None else bound * 10000,
                                 "paired_model_daily_net_mean": paired_model.mean() - bp/10000 if paired.any() else None,
                                 "paired_ew_daily_net_mean": paired_ew.mean() - bp/10000 if paired.any() else None})
    return pd.DataFrame.from_records(rows)


def proxy_curve(book, hi, h, cost, mask, route):
    """Realization-date proxy, with sleeve dependence explicit and no future payout borrowed."""
    indices = np.flatnonzero(mask)
    first, last = indices[0], indices[-1]
    skipped = np.zeros(len(indices), dtype=bool)
    sleeves = np.full(h, 1 / h)
    nav = np.empty(len(indices))
    spend = 0
    cash = 0
    unknown = 0
    window_tail = 0
    for j, i in enumerate(indices):
        d = i - (h + 1)
        if d >= first and route[d]:
            sleeve = d % h
            if book.complete[hi, d]:
                gain = (book.cash_gross[hi, d] - cost * book.cash_count[hi, d] / 10000) / 5
                sleeves[sleeve] *= 1 + gain
                spend += int(book.cash_count[hi, d])
                cash += 5 - int(book.cash_count[hi, d])
            else:
                unknown += 1
                skipped[j] = True
        if i + h + 1 > last and route[i]:
            window_tail += 1
        nav[j] = sleeves.sum()
    marked = np.r_[1., nav]
    change = marked[1:] / marked[:-1] - 1
    dd = (marked / np.maximum.accumulate(marked) - 1).min()
    known_change = change[~skipped]
    vol = known_change.std(ddof=1)
    years = (book.sessions[last] - book.sessions[first]).days / 365.2425
    observed = {"CAGR": nav[-1] ** (1 / years) - 1 if years > 0 else None,
                "Sharpe": (known_change.mean() / vol * sqrt(252)) if vol > 0 else None,
                "MaxDD": dd, "terminal_nav": nav[-1]}
    metrics = {k: None if unknown else v for k, v in observed.items()}
    if unknown:
        metrics.update({f"observed_{k}": v for k, v in observed.items()})
    return {"sessions": len(indices), "proxy_buyable_seats": spend, "cash_seats": cash,
            "unresolved_cohorts": unknown, "right_censored_signals": window_tail,
            "nonrouting_signal_days": int((mask & ~route).sum()),
            "path_status": "CENSORED_QUOTE_PROXY" if unknown else "SETTLED_QUOTE_PROXY",
            **metrics}


def curves(book):
    rows = []
    tracks = {"ALL_WEATHER": np.ones(len(book.sessions), dtype=bool),
              "R1_ONLY": book.regimes == 1, "NO_R5": (book.regimes > 0) & (book.regimes != 5)}
    for scope, label, regime, mask in windows(book):
        if scope == "ANNUAL_BY_REGIME":
            continue
        for track, route in tracks.items():
            for hi, h in enumerate(HORIZONS):
                for cost in (40, 60):
                    rows.append({"scope": scope, "window": label, "track": track, "horizon": h,
                                 "round_trip_bps": cost, **proxy_curve(book, hi, h, cost, mask, route)})
    return pd.DataFrame.from_records(rows)


def fp(path):
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": digest(path)}


def bp(value):
    return "—" if pd.isna(value) else f"{value*10000:+.2f}"


def scalar_bp(value):
    return "—" if pd.isna(value) else f"{value:+.2f}"


def report_table(frame, model):
    rows = []
    view = frame[(frame.model == model) & (frame.round_trip_bps.isin([40, 60]))].set_index(["horizon", "round_trip_bps"])
    for h in HORIZONS:
        a, b = view.loc[(h, 40)], view.loc[(h, 60)]
        rows.append(f"| H{h} | {bp(a.net_mean)} | {bp(b.net_mean)} | {scalar_bp(a.excess_vs_ew_bp)} | "
                    f"{scalar_bp(a.excess_lcb_bp)} | {int(a.quote_proxy_usable_seats):,} |")
    return rows


def write_report(summary_table, results, book, freeze):
    oos = summary_table[(summary_table.scope == "PRIMARY") & (summary_table.window == "2022-2026")]
    long = summary_table[(summary_table.scope == "PRIMARY") & (summary_table.window == "2013-2026")]
    heading = ["| 持有期 | 40bp 净均值 bp | 60bp 净均值 bp | 同池配对超额 bp | 调整后超额下界 bp | 代理可用席位 |",
               "|---|---:|---:|---:|---:|---:|"]
    qualifying = []
    for h in HORIZONS:
        long_row = long[(long.model == "V2.0") & (long.horizon == h)].set_index("round_trip_bps")
        oos_row = oos[(oos.model == "V2.0") & (oos.horizon == h)].set_index("round_trip_bps")
        if (long_row.loc[40, "net_mean"] > .0015 and long_row.loc[60, "net_mean"] > 0
                and long_row.loc[40, "excess_lcb_bp"] > 0 and oos_row.loc[40, "net_mean"] > 0
                and oos_row.loc[60, "net_mean"] > 0 and oos_row.loc[40, "excess_vs_ew_bp"] > 0):
            qualifying.append(h)

    text = ["# ACT-132 战法分类 V2.0 二十年盲测复核", "",
            f"2006-01-04 至 2026-12-04 共 {results['sessions']:,} 个交易日、{results['pool_rows']:,} 条共同池评分。",
            f"Stage 1 扫描 {freeze['result']['sessions']:,} 日，物理读取 2022 年后数据行 0，结构违规 0，字典 SHA-256 为 `{freeze['dictionary_sha256']}`。",
            "零拟合、零扫参、零下单。行业为 2026-12-01 Dot V5-80 静态快照，价格为 2026-12-04 锚定等比前复权，历史 ST 与行业均为静态映射。样本外为本次运行的物理隔离口径，PIT 未认证。", "",
            "## 2022–2026 主样本外", ""]
    for model in MODELS:
        text.extend([f"### {model}", "", *heading, *report_table(oos, model), ""])
    text.extend(["## 2013–2026 长周期", ""])
    for model in MODELS:
        text.extend([f"### {model}", "", *heading, *report_table(long, model), ""])
    screen = ", ".join(f"H{h}" for h in qualifying) or "无"
    text.extend(["## 永久经济性门槛", "",
                 f"满足本次报价代理数值筛选的持有期为 {screen}。实际可买性与成交仍为 CANNOT_CONFIRM，晋级未获确认。",
                 "门槛配对超额按共同信号日计算。下界使用 40 日块自助法并对五个持有期和两段主标尺做预先固定的多重比较调整。", "",
                 "## 指定日期结构检查", ""])
    for day, values in results["sample_dates"].items():
        i = book.sessions.get_loc(day)
        r = int(book.regimes[i])
        text.extend([f"### {day} · R{r} · {values['trigger_count']}/{values['pool_count']} 通过",
                     "", "| 排名 | 代码 | L1 | 20 日振幅 | 振幅分位 |", "|---:|---|---|---:|---:|"])
        for selected in values["selected"]:
            text.append(f"| {selected['rank_in_pool']} | {selected['ts_code']} | {selected['industry']} | "
                        f"{selected['amp20']:.2%} | {selected['q_amp20']:.2%} |")
        text.append("")
    text.extend(["## 计算与缺口", "",
                 "V2.0 全池分位使用平均秩中点。未触发留空，行业按贪心序每类最多一席。V1.5 使用原冻结席位，两代与共同池 EW 使用相同的开盘报价代理。",
                 "收益为 D+1 开盘至 D+H+1 开盘。原始 OHLC 全相同的一价开盘整根日线按 R6 排除，这一代理无法区分封板方向。未成熟及缺价维持状态并单列。汇总切片按信号日归组。",
                 "五槽曲线将资金分为 H 个交错袖套，每个袖套固定五等份。空席、路由空仓和已知一价排除保留现金。按结算日记入收益，禁止跨切片尾日结算。存在缺价的完整路径指标留空，单列已结算可观察路径指标及未知组合数。净值为已结算本金口径，Sharpe 以 252 日年化、零无风险利率。",
                 "真实成交、历史行业与历史 ST、持仓逐日市值和缺价组合完整资金路径均未确认。",
                 "",
                 f"行情与共同池生成源码 Git 锚点 `{ENGINE_BASELINE}`。V1.5 模型 Git 锚点 `{V15_MODEL}`。本次执行源码以 Stage 1 SHA-256 冻结。",
                 ""])
    REPORT.write_text("\n".join(text), encoding="utf-8")


def create_products(book, results, receipt, freeze, sidecars):
    if receipt["network_attempts"]:
        raise RuntimeError("An isolated network operation was attempted")
    table = summary(book)
    table.to_csv(SUMMARY, index=False)
    curve = curves(book)
    curve.to_csv(CURVES, index=False)
    write_report(table, results, book, freeze)
    if len(table) != 4995 or len(curve) != 180 or len(results["sample_dates"]) != 2:
        raise RuntimeError(f"Output coverage rows {len(table)}, {len(curve)}")
    sizes = [SUMMARY.stat().st_size, CURVES.stat().st_size, REPORT.stat().st_size]
    if any(size >= 30_000_000 for size in sizes):
        raise RuntimeError("Size exceeds shareable artifact bound")
    readback = pd.read_csv(SUMMARY)
    if readback.shape != table.shape or readback.duplicated(["scope", "window", "regime", "model", "horizon", "round_trip_bps"]).any():
        raise RuntimeError("Summary schema/key roundtrip mismatch")
    curve_back = pd.read_csv(CURVES)
    if curve_back.shape != curve.shape or curve_back.duplicated(["scope", "window", "track", "horizon", "round_trip_bps"]).any():
        raise RuntimeError("Curve schema/key roundtrip mismatch")
    receipt.update({"status": "STAGE2_COMPUTED", "results": results, "sidecars": sidecars,
                    "summary_rows": len(table), "curve_rows": len(curve), "single_invocation": 1,
                    "after_release_candidates": FLAGS})
    save_json(RECEIPT, receipt)
    save_json(NETWORK, {p: {k: obj[k] for k in ("access_8873", "access_18874", "network_attempts", "network_policy")}
                        for p, obj in (("canary", json.loads(CANARY.read_bytes())),
                                       ("stage1", freeze), ("stage2", receipt))})
    material = [SUMMARY, CURVES, REPORT, SCORE_FILE, DICT, CANARY, FREEZE, FREEZE_SEAL, NETWORK, RECEIPT,
                WORK / "STAGE2_EXECUTION_STARTED.json", STAGE0, DISPATCH]
    input_files = [BASE, POOL, V15, WARM, BREADTH, ROUTING, INDUSTRY]
    fingerprints = {"inputs": {p.name: fp(p) for p in input_files},
                    "outputs": {p.name: fp(p) for p in material},
                    "source_git": {"20y_engine": ENGINE_BASELINE, "v15_model": V15_MODEL},
                    "stage1_frozen_engine_sha256": freeze["engine_sha256"],
                    "manifest_self_exclusion": "ZIP and this manifest cannot contain their own SHA; external receipt records both."}
    for path in input_files:
        if path in PINS and tuple(fingerprints["inputs"][path.name][k] for k in ("bytes", "sha256")) != PINS[path]:
            raise RuntimeError(f"Final input identity mismatch: {path.name}")
    save_json(MANIFEST, fingerprints)
    attachments = [DICT, CANARY, FREEZE, FREEZE_SEAL, NETWORK, RECEIPT, MANIFEST, STAGE0,
                   WORK / "STAGE2_EXECUTION_STARTED.json", DISPATCH, *(WORK / f"{p}.sb" for p in ("canary", "stage1", "stage2"))]
    for code in freeze["engine_sha256"]:
        attachments.append(WORK / code)
    output = PACKAGE.with_suffix(".zip.tmp")
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
        for path in attachments:
            package.write(path, path.name)
    with zipfile.ZipFile(output) as package:
        if package.testzip() is not None:
            raise RuntimeError("Verification ZIP CRC readback failed")
    if output.stat().st_size >= 30_000_000:
        raise RuntimeError("Verification ZIP exceeds upload cap")
    output.replace(PACKAGE)
    save_json(OUTPUT / "LOCAL_DELIVERABLE_HASH_RECEIPT.json",
              {"status": "WRITER_VERIFIED", "stage2_invocations": 1,
               "deliverables": {p.name: fp(p) for p in [SUMMARY, CURVES, REPORT, PACKAGE, SCORE_FILE, MANIFEST]}})
