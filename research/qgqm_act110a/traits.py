"""Deterministic ACT-110A-R1 descriptive measurements on trusted HFQ observations."""
from math import fsum, sqrt

import numpy as np

from research.qgqm_act105.engine import TRADE

MAIN = "2019-01-02"
YEARS = tuple(map(str, range(2019, 2024)))
STOCKS = {
    "002865.SZ": "钧达股份",
    "002242.SZ": "九阳股份",
    "001219.SZ": "青岛食品",
    "000547.SZ": "航天发展",
    "000058.SZ": "深赛格",
    "000948.SZ": "南天信息",
    "002779.SZ": "中坚科技",
    "002715.SZ": "登云股份",
    "300689.SZ": "澄天伟业",
    "300528.SZ": "幸福蓝海",
}
LISTINGS = {"001219.SZ": "2021-10-21"}
CHINEXT_SWITCH = "2020-08-24"
TRAIT_LABELS = {
    "u_mean": "上影均值",
    "long_upper_wick_rate": "长上影率",
    "intraday_mean": "日内均值",
    "intraday_positive_rate": "日内收阳率",
    "gap_up_intraday": "高开日内均值",
    "gap_up_fade_rate": "高开低走率",
    "gap_down_intraday": "低开日内均值",
    "gap_down_positive_rate": "低开收红率",
    "surge_next_open_mean": "放量次日开盘溢价",
    "surge_next_intraday_mean": "放量次日日内均值",
    "surge_t5_mean": "放量T+5均值",
    "surge_t5_positive_rate": "放量T+5正收益率",
    "attack_strong_close_rate": "强攻低上影率",
    "attack_long_wick_rate": "强攻长上影率",
    "attack_next_positive_rate": "强攻次日续涨率",
    "surge_t10_drawdown_median": "放量后10日回撤中位数",
    "reclaim_ma20_5d_rate": "破MA20后5日收复率",
}

CONVENTIONS = {
    "clock": "同股按日期排序的可信成交日。无可信日线的交易所会话不补值，按年度登记缺证和跨缺口的前收依赖。"
             "主窗从2019-01-02开始。2018仅预热滞后20日均量和含当日收盘的MA20，"
             "跨越2018到2019的上一收盘独立比较留空。",
    "D1_D2": "只在H>L时报告上影。平收计入D2比率分母。高开阈值≥1.5%，低开阈值≤-1.5%。",
    "D5": "E须满足滞后20个可信成交日均量倍数≥1.5、日内收阳、相对可信前收≥2%。"
          "保留首次信号，跳过其后4个可信成交日，第5日可触发新事件。"
          "年表按事件日期归属，标签允许成熟于下一年但不得越过2023-12-29。",
    "attack": "001/002/000及创业板改革前使用10%板块/日期代理，强攻门槛+7%。"
              "300689/300528自2020-08-24起使用20%代理，强攻门槛+12%。"
              "PIT风险警示和新股特殊涨跌幅状态缺证。强收盘与炸板均为日线比例代理。",
    "drawdown_reclaim": "回撤取每个E后10个可信成交日最低L除以事件收盘减1的中位数。"
                        "只有同一个E后第1至10个可信成交日内，收盘由不低于当日MA20跨至低于新当日MA20的首次破位，"
                        "才构成收复候选。破位后五个可信成交日全部成熟后，任一收盘严格高于对应日MA20为收复。"
                        "各E独立计数，相邻E可共享后续价格窗口。",
    "stability": "17项连续/比率特征，两个触发次数单独作为支持度。每个年度对使用两个年份均上市且该指标都有有限值的股票，"
                 "并列取中秩。n≥2且两期秩非常量时计算Spearman，平均各有效年的有符号rho，"
                 "按均值降序、正相关年数降序、指标名升序排名。各对保留上市股票数、有效数与不可计算原因。",
}


def rolling_mean(values, width):
    result = np.full(len(values), np.nan)
    if len(values) >= width:
        windows = np.lib.stride_tricks.sliding_window_view(values, width)
        result[width - 1:] = windows.mean(axis=1)
    return result


def dedup(candidates):
    keep = np.zeros(len(candidates), dtype=bool)
    first_available = 0
    for i in np.flatnonzero(candidates):
        if i >= first_available:
            keep[i] = True
            first_available = i + 5
    return keep


def event_labels(close, low, moving_avg, events):
    size = len(close)
    drawdown = np.full(size, np.nan)
    reclaim = np.full(size, np.nan)
    cross = np.zeros(size, dtype=bool)
    scan_censored = np.zeros(size, dtype=bool)
    scan_missing = np.zeros(size, dtype=bool)
    balance = close - moving_avg
    down = (balance[:-1] >= 0) & (balance[1:] < 0)
    for t in np.flatnonzero(events):
        end = min(size - 1, t + 10)
        if t + 10 < size:
            drawdown[t] = np.min(low[t + 1:t + 11]) / close[t] - 1
        breaks = np.flatnonzero(down[t:end])
        if not len(breaks):
            scan_censored[t] = end < t + 10
            scan_missing[t] = not np.isfinite(balance[t:end + 1]).all()
            continue
        d = t + 1 + breaks[0]
        if not np.isfinite(balance[t:d + 1]).all():
            scan_missing[t] = True
            continue
        cross[t] = True
        if d + 5 < size and np.isfinite(balance[d + 1:d + 6]).all():
            reclaim[t] = np.any(balance[d + 1:d + 6] > 0)
    return drawdown, reclaim, cross, scan_censored, scan_missing


def display_metric(values, key):
    values = values[np.isfinite(values)]
    if not len(values):
        return {"value": None, "n": 0, "status": "UNKNOWN"}
    measure = np.median if key == "surge_t10_drawdown_median" else np.mean
    return {"value": float(measure(values)), "n": len(values), "status": "VALID"}


def year_status(year, listing, observed):
    if listing and year != "FULL" and year < listing[:4]:
        return "NOT_LISTED"
    return "VALID" if observed else "UNKNOWN"


def at_least(numerator, denominator, ratio):
    return numerator >= np.nextafter(ratio * denominator, -np.inf)


def at_most(numerator, denominator, ratio):
    return numerator <= np.nextafter(ratio * denominator, np.inf)


def summarize(tape, column):
    code = tape.ids[column]
    listing = LISTINGS.get(code)
    sessions = np.asarray(tape.dates)
    trusted = np.flatnonzero(tape.state[:, column] == TRADE)
    dates = sessions[trusted]
    if listing and np.any(dates < listing):
        raise ValueError("trusted rows precede the official listing date")
    o, h, low, c, v = (values[trusted, column] for values in
                       (tape.opening, tape.high, tape.low, tape.close, tape.volume))
    main = dates >= MAIN
    prior = np.full(len(dates), np.nan)
    prior[1:] = np.where(main[:-1], c[:-1], np.nan)
    gap_across_missing = np.zeros(len(dates), dtype=bool)
    gap_across_missing[1:] = (np.diff(trusted) > 1) & main[:-1]
    intraday = c / o - 1
    up_gap = at_least(o, prior, 1.015)
    down_gap = at_most(o, prior, .985)
    u = np.full(len(dates), np.nan)
    width = h - low
    upper = h - np.maximum(o, c)
    np.divide(upper, width, out=u, where=width > 0)
    wick = np.isfinite(u)
    long_wick = at_least(upper, width, .45)
    lag_v20 = np.full(len(v), np.nan)
    lag_v20[1:] = rolling_mean(v, 20)[:-1]
    surge_eligible = np.isfinite(lag_v20) & np.isfinite(prior)
    raw_surge = main & at_least(v, lag_v20, 1.5) & (c > o) & at_least(c, prior, 1.02)
    surge = dedup(raw_surge)
    chi20 = (code.startswith("300")) & (dates >= CHINEXT_SWITCH)
    attack_eligible = np.isfinite(prior)
    attack = main & at_least(h, prior, np.where(chi20, 1.12, 1.07))
    next_c = np.full(len(dates), np.nan)
    next_o = np.full(len(dates), np.nan)
    next_c[:-1], next_o[:-1] = c[1:], o[1:]
    c5 = np.full(len(dates), np.nan)
    c5[:-5] = c[5:]
    drawdown, reclaim, crosses, scan_censored, scan_missing = event_labels(c, low, rolling_mean(c, 20), surge)
    keep = lambda where, values: np.where(where, values, np.nan)
    features = {
        "u_mean": u,
        "long_upper_wick_rate": keep(wick, long_wick),
        "intraday_mean": intraday,
        "intraday_positive_rate": (c > o).astype(float),
        "gap_up_intraday": keep(up_gap, intraday),
        "gap_up_fade_rate": keep(up_gap, c < o),
        "gap_down_intraday": keep(down_gap, intraday),
        "gap_down_positive_rate": keep(down_gap, c > o),
        "surge_next_open_mean": keep(surge, next_o / c - 1),
        "surge_next_intraday_mean": keep(surge, next_c / next_o - 1),
        "surge_t5_mean": keep(surge, c5 / c - 1),
        "surge_t5_positive_rate": keep(surge & np.isfinite(c5), c5 > c),
        "attack_strong_close_rate": keep(attack & wick, at_most(upper, width, .15)),
        "attack_long_wick_rate": keep(attack & wick, long_wick),
        "attack_next_positive_rate": keep(attack & np.isfinite(next_c), next_c > c),
        "surge_t10_drawdown_median": drawdown,
        "reclaim_ma20_5d_rate": reclaim,
    }
    periods = {}
    for year in ("FULL", *YEARS):
        active = main if year == "FULL" else main & (dates < str(int(year) + 1)) & (dates >= year)
        calendar = sessions >= MAIN if year == "FULL" else (sessions < str(int(year) + 1)) & (sessions >= year)
        expected = calendar & (sessions >= listing) if listing else calendar
        count = lambda arr: int(np.count_nonzero(active & arr))
        observed = int(active.sum())
        status = year_status(year, listing, observed)
        metrics = {key: display_metric(features[key][active], key) for key in TRAIT_LABELS}
        events = {
            "n_surge": count(surge) if count(surge_eligible) else None,
            "n_attack": count(attack) if count(attack_eligible) else None,
            "surge_raw_before_spacing": count(raw_surge),
            "surge_rule_eligible": count(surge_eligible),
            "attack_rule_eligible": count(attack_eligible),
            "surge_T1_unavailable": count(surge & ~np.isfinite(next_c)),
            "surge_T5_unavailable": count(surge & ~np.isfinite(c5)),
            "surge_T10_incomplete": count(surge & ~np.isfinite(drawdown)),
            "attack_T1_unavailable": count(attack & ~np.isfinite(next_c)),
            "reclaim_downcross_candidates": count(crosses),
            "reclaim_followup_incomplete": count(crosses & ~np.isfinite(reclaim)),
            "reclaim_scan_truncated_without_identified_cross": count(surge & scan_censored),
            "reclaim_scan_MA20_unavailable": count(surge & scan_missing),
            "reclaim_successes": count(reclaim == 1),
        }
        if status != "VALID":
            events = dict.fromkeys(events)
            metrics = {key: {**value, "status": status} for key, value in metrics.items()}
        periods[year] = {
            "status": status,
            "expected_listed_sessions": int(expected.sum()),
            "observed_trusted_sessions": observed,
            "listed_sessions_without_trusted_bar": int(expected.sum()) - observed,
            "previous_close_unavailable": count(~np.isfinite(prior)),
            "previous_trusted_close_across_missing_sessions": count(gap_across_missing),
            "first_trusted_date": dates[active][0] if observed else None,
            "last_trusted_date": dates[active][-1] if observed else None,
            "attack_regime_10pct_observations": count(~chi20),
            "attack_regime_20pct_observations": count(chi20),
            "events": events,
            "traits": metrics,
        }
    return {"name": STOCKS[code], "listing_anchor": listing,
            "warmup_trusted_sessions": int((~main).sum()), "periods": periods}


def midranks(values):
    order = sorted(range(len(values)), key=values.__getitem__)
    result = [0.0] * len(order)
    first = 0
    while first < len(order):
        end = first + 1
        while end < len(order) and values[order[first]] == values[order[end]]:
            end += 1
        for i in order[first:end]:
            result[i] = (first + 1 + end) / 2
        first = end
    return result


def spearman(first, second):
    size = len(first)
    if size < 2:
        return None, "INSUFFICIENT_PAIRS"
    center = (size + 1) / 2
    x, y = ([value - center for value in midranks(vector)] for vector in (first, second))
    spread = fsum(value * value for value in x) * fsum(value * value for value in y)
    if not spread:
        return None, "CONSTANT_RANKS"
    return fsum(a * b for a, b in zip(x, y, strict=True)) / sqrt(spread), "VALID"


def stability(profiles):
    rows = {}
    for key, label in TRAIT_LABELS.items():
        pair_results = {}
        for left, right in zip(YEARS[:-1], YEARS[1:], strict=True):
            same_listed = [code for code in profiles if all(
                profiles[code]["periods"][year]["status"] != "NOT_LISTED" for year in (left, right))]
            values = {code: [profiles[code]["periods"][year]["traits"][key]["value"]
                             for year in (left, right)] for code in same_listed}
            eligible = [code for code in values if None not in values[code]]
            rho, status = spearman([values[code][0] for code in eligible], [values[code][1] for code in eligible])
            pair_results[f"{left}→{right}"] = {
                "rho": rho, "status": status, "both_listed_n": len(same_listed),
                "both_eligible_n": len(eligible), "scored_ids": eligible,
            }
        valid = [r["rho"] for r in pair_results.values() if r["rho"] is not None]
        rows[key] = dict(label=label, pairs=pair_results, valid_year_pairs=len(valid),
                         positive_year_pairs=sum(v > 0 for v in valid),
                         mean_rho=fsum(valid) / len(valid) if valid else None)
    rank = sorted((k for k in rows if rows[k]["mean_rho"] is not None), key=lambda k: (
        -rows[k]["mean_rho"], -rows[k]["positive_year_pairs"], k))
    return {"metrics": rows, "ranked": rank, "unranked": [k for k in rows if k not in rank],
            "top3": [{"trait": k, "rho": rows[k]["mean_rho"]} for k in rank[:3]]}
