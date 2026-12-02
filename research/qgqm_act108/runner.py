"""ACT-108 signed orchestration. Run inside the generated read/write sandbox."""
import argparse
from collections import Counter, defaultdict
import csv
import ctypes
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import sys
from time import monotonic

import numpy as np

from research.qgqm_act105.engine import HALT
from research.qgqm_act105.local_daily import packed_day_index, raw_day_records, read_local_tape, rehab_prefix
from research.qgqm_act105.runner import ZERO
from research.qgqm_act105.source import FIRST, INPUTS, LAST
from research.qgqm_act107a.runner import AUTHORITY, CONFIG, FROZEN_LOCAL, REHAB_ROOT

from . import metrics as m

MODULE = Path(__file__).resolve().parent
SOURCE = MODULE.parents[1]
ROOT = SOURCE.parent
CONTROLLER = ROOT / "controller"
CACHE = ROOT / "temp_cache"
DELIVERABLES = ROOT / "deliverables"
SOP = CONTROLLER / "SOP.json"
SOP_ID = "1WP0IkjMbH7Ijc9ffq71-3BOfZvh0eRp4m1LSHD7fSSU"
ARCHIVED = Path("/Users/lexi/Desktop/待删除文件夹")
TAPE = ARCHIVED / "ACT107B_QGQM_D1_EXP2_20261202/deliverables/ACT107B_QGQM_D1_EXP2_TIEBREAK_TAPE_20261202.csv"
TAPE_ID = "1tERJO5-1DawxpD8IiNoD86gWXrMO713V"
TAPE_SHA = "f717695cd312ea1347d3f5494cf00dc3d173da76736ea76de93bac569e623e48"
CALENDAR = ARCHIVED / "ACT107A_QGQM_D1_IDENTITY_DRIFT_20261202/contracts/master.json"
PAPER = "https://doi.org/10.1093/rfs/hhu003"
FORMAT = "ACT108_QGQM_RSI_PK_{}_20261202.{}"
GOVERNANCE = {**ZERO, "S_FIT": 0, "B_FIT": 0, "2024+_decoded": "0B", "minute_read": 0,
              "ACT086_V1_unchanged": True, "ventoy_mounted": False}
RECIPE = {
    "Part_A": "Pooled equal-count Q1–Q5. Factor ties use date, frozen rank, stock code; Spearman and combo use midranks. "
              "All available factor ranks are set prior to outcome filtering, then quintiles use finite completed trades only. "
              "L2_HOT20 reuses the pooled combo score and independently forms quintiles within the slice.",
    "returns": "Authorized HFQ, D+1 open and first eligible close at or after D+10 up to 2023-12-29. "
               "Parent directional one-price logic compares the immediately prior traded close. Preserve frozen "
               "affirmative no-fill observations, including original parent cash-constrained slots. "
               "No missing bar or unresolved exit is imputed. Common arm prices use one same signed daily source.",
    "FIP": "Exchange sessions d-60..d-1, adjacent positive finite HFQ close pairs only, >=45 valid and "
           "nonmissing positive endpoints d-61 and d-1. Zero returns stay in N. Direction follows SOP §2.",
    "L2_HOT20": "STATIC_V5_80_L2_PROXY_NON_PIT. Membership is the expanding universe first observed before d, "
                "labeled by the frozen tape. Prior 20 sessions only, each industry/day equal-weights available adjacent "
                "returns, then compounds 20 daily returns. Require all 20 daily means. Rank by return then label, top 20.",
    "Part_B": "K per (signal_date,tactic_tier) equals original selected_base count. Preserve group size after "
              "each fixed-K selection, tie by base rank, and fall back arm-wise when any signal value is unknown. "
              "RAND is 199 uniform without-replacement samples of K, each on the same admitted group. "
              "Whole dates with any unknown outcome in a boundary group's candidate rows are excluded from paired scoring. "
              "Daily averages are chosen-slot weighted within day and equally weighted across dates.",
    "inference": "PCG64 seed 107, 1,999 resamples. Draw sixteen length-three moving calendar-month blocks across "
                 "2020–2023, paired Q5/Q1 row means or day-weighted arm differences. Whole-stock inference resamples "
                 "each stock as a vector of fixed day/K-weighted return contributions.",
    "decision": "Report highest observed Part B mean separately from promotion. For promotion both daily and "
                "traded ES05 may be no more than 100bp worse than either comparator. Time-block versus stock "
                "positive-support disagreement takes INCONCLUSIVE. Two-strike rule applies only to QGQM_D1.",
}


def require(test, explanation):
    if not test:
        raise ValueError(explanation)


def digest(path):
    require(path.resolve() == path, f"noncanonical signed path {path.name}")
    with path.open("rb") as handle:
        return sha256(handle.read()).hexdigest()


def write(path, payload):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, sort_keys=True, allow_nan=False)
        handle.write("\n")


def quote(path):
    return json.dumps(str(path), ensure_ascii=False)


def sandbox_profile():
    require(digest(AUTHORITY) == FROZEN_LOCAL[AUTHORITY], "daily authority identity")
    archive = Path(json.loads(AUTHORITY.read_bytes())["approved_package"]["path"])
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    read_dirs = (MODULE, SOURCE / "research/qgqm_act105", SOURCE / "research/qgqm_act107a",
                 runtime, CONFIG.parent / "raw", REHAB_ROOT / "responses", DELIVERABLES)
    read_files = (SOURCE, SOURCE / "research", TAPE, CALENDAR, SOP, archive, *FROZEN_LOCAL)
    evidence = tuple(CONTROLLER / f"writer_{kind}.json"
                     for kind in ("fixtures", "daily_authority", "artifacts", "reconciliation"))
    allow_dirs = " ".join(f"(subpath {quote(p)})" for p in read_dirs)
    allow_files = " ".join(f"(literal {quote(p)})" for p in (*read_files, *evidence))
    evidence_rules = " ".join(f"(literal {quote(p)})" for p in evidence)
    return "\n".join((
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
        '(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/tmp") (subpath "/private/tmp"))',
        f"(allow file-read-data {allow_dirs} {allow_files})",
        f"(allow file-write* (subpath {quote(DELIVERABLES)}) {evidence_rules})",
    ))


def sandbox_denied(operation, path=None):
    fn = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    fn.restype = ctypes.c_int
    if path is None:
        return fn(os.getpid(), operation.encode(), 0, ctypes.c_void_p()) == 1
    return fn(os.getpid(), operation.encode(), 1, str(path).encode(), ctypes.c_void_p()) == 1


def test_data_guards():
    packed = packed_day_index((FIRST, LAST))
    count = {"predecode_noncalendar_records_skipped": 0, "daily_numeric_records_decoded": 0,
             "rehab_later_rows_skipped_before_value_decode": 0}
    good = next(iter(packed)) + bytes(28)
    poison = (20240102).to_bytes(4, "little") + bytes([255] * 28)
    raw = b'{"code":"SH.600000","events":[{"ex_div_date":"2024-01-02"}]}'
    observed = raw_day_records(good + poison, packed, count)
    factors = rehab_prefix(raw, "600000.SH", 1, count)
    checks = {
        "network_denied": sandbox_denied("network-outbound"),
        "outside_source_read_denied": sandbox_denied("file-read-data", SOURCE / "AGENTS.md"),
        "volume_read_denied": sandbox_denied("file-read-data", Path("/Volumes/Ventoy")),
        "tape_write_denied": sandbox_denied("file-write-data", TAPE),
        "daily_source_write_denied": sandbox_denied("file-write-data", AUTHORITY),
        "allowed_module_write_denied": sandbox_denied("file-write-data", MODULE),
    }
    require(all(checks.values()), "T3 sandbox failure")
    require(len(observed) == 1 and not factors and count["predecode_noncalendar_records_skipped"] == 1
            and count["rehab_later_rows_skipped_before_value_decode"] == 1
            and count["daily_numeric_records_decoded"] == 1, "T3 future decoding fixture")
    require(TAPE.stat().st_size == 1_384_000 and digest(TAPE) == TAPE_SHA, "T3 ACT107B byte identity")
    for path, expected in FROZEN_LOCAL.items():
        require(digest(path) == expected, f"T3 source digest {path.name}")
    require(GOVERNANCE["FIT"] == 0 and GOVERNANCE["cumulative_FIT_frozen"] == 291
            and GOVERNANCE["minute_read"] == 0 and GOVERNANCE["PFT_V4_ZERO_CONTACT"], "T3 research boundary")
    return dict(status="PASS", checks=checks, candidate_bytes=1_384_000, sha256=TAPE_SHA, date_gate_fixture=count)


def fixtures():
    smooth = np.arange(1, 91, dtype=float)
    oscillation = np.tile([100.0, 101.0], 45)
    d = 65
    lookup = lambda v: m.fip60(v, m.adjacent_returns(v), d)
    future = smooth.copy()
    future[d:] = 5000
    missing = smooth.copy()
    missing[5:22] = np.nan
    endpoint = smooth.copy()
    endpoint[d - 61] = np.nan
    require(lookup(smooth) == (1.0, 60) and lookup(oscillation) == (0.0, 60)
            and lookup(future) == lookup(smooth) and np.isnan(lookup(missing)[0])
            and np.isnan(lookup(endpoint)[0]), "T1 FIP input chronology")
    simple = lambda date, tier, rank, chosen, d1: m.Row(date, str(rank), tier, 0, rank, chosen, "",
                                                        d1, 0.0, 1.0, "", "", np.nan, fip=float(rank))
    group1 = [simple("2020-01-02", "T06", 1, True, 1), simple("2020-01-02", "T06", 2, False, np.nan)]
    group2 = [simple("2020-01-02", "T03", 3, True, 1), simple("2020-01-02", "T03", 4, False, 2)]
    group3 = [simple("2020-01-03", "T06", 1, True, 1), simple("2020-01-03", "T06", 2, False, 2)]
    cases = m.groups(group1 + group2 + group3)
    require(len(cases) == 3 and [x[3] for x in cases] == [1, 1, 1]
            and all(all((r.day, r.tactic) == x[:2] for r in x[2]) for x in cases), "T2 scope")
    chosen, fallback = m.orders(group1, 1, m.rng())
    again, _ = m.orders(group1, 1, m.rng())
    require(fallback == {"QGQM_D1": True, "FIP_60": False, "COMBO_D1_FIP": True}
            and chosen["QGQM_D1"].tolist() == chosen["COMBO_D1_FIP"].tolist() == [0]
            and chosen["FIP_60"].tolist() == [1]
            and chosen["RAND_199"].shape == (199, 1)
            and set(chosen["RAND_199"].ravel()) == {0, 1}
            and np.array_equal(chosen["RAND_199"], again["RAND_199"]), "T2 quota, fallback or RAND")
    return dict(T1=dict(status="PASS", causal_window=True, smooth=1.0, oscillating=0.0, minimum_pairs=45),
                T2=dict(status="PASS", groups=len(cases), group_quota=1, per_arm_fallback=True, draws=199),
                T3=test_data_guards())


def numeric(value):
    return float(value) if value else np.nan


def parse_rows():
    rows = []
    with TAPE.open(newline="", encoding="utf-8") as handle:
        for r in csv.DictReader(handle):
            day, code, chosen = r["signal_date"], r["stock_id"], r["selected_base"]
            require("2020-01-02" <= day <= LAST and re.fullmatch(r"(?:60[0-9]{4}\.SH|(?:00|30)[0-9]{4}\.SZ)", code)
                    and chosen in ("True", "False"), "ACT107B candidate scope")
            rows.append(m.Row(day, code, r["tactic_tier"], int(r["priority"]), int(r["base_rank"]),
                              chosen == "True", r["static_L2_NON_PIT"], numeric(r["d1_s_score"]),
                              numeric(r["current_upper_shadow"]), numeric(r["parent_leg_ratio"]),
                              r["entry_status"], r["exit_status"], numeric(r["r_net_40bp_linear"]), r["exit_date"]))
    require(len(rows) == len({(row.day, row.code) for row in rows}) == 5202
            and len({(row.day, row.rank) for row in rows}) == 5202, "ACT107B rows or rank identity")
    ranks = {row.tactic.split("_", 1)[0]: row.priority for row in rows}
    require(ranks["T06"] < ranks["T03"] < ranks["T01"], "frozen tactic priorities")
    return sorted(rows, key=lambda row: (row.day, row.rank, row.code))


def calendar():
    _, length, sha = INPUTS["master.json"]
    require(CALENDAR.stat().st_size == length and digest(CALENDAR) == sha, "signed calendar identity")
    days = tuple(json.loads(CALENDAR.read_bytes())["unified_source"]["calendar_common"])
    require((len(days), days[0], days[-1]) == (1358, FIRST, LAST) and days == tuple(sorted(set(days))),
            "signed trade calendar range")
    return days


def industry_members(rows, dates):
    first = {}
    labels = {}
    for row in rows:
        first.setdefault(row.code, dates[row.day])
        require(labels.setdefault(row.code, row.industry) == row.industry, "static L2 mapping drift")
    known = {code: label for code, label in labels.items() if label and label != "UNKNOWN_L2"}
    return first, known


def lag_heat(returns, d, columns_by_industry):
    scores = {}
    for industry, members in columns_by_industry.items():
        window = returns[d - 21:d - 1, members]
        seen = np.isfinite(window).sum(axis=1)
        if np.all(seen > 0):
            avg = np.nansum(window, axis=1) / seen
            scores[industry] = float(np.prod(1 + avg) - 1)
    return set(sorted(scores, key=lambda industry: (-scores[industry], industry))[:20]), len(scores)


def earlier_close_idx(close):
    latest = np.maximum.accumulate(np.where(np.isfinite(close), np.arange(len(close))[:, None], -1), axis=0)
    return np.vstack((np.full((1, close.shape[1]), -1), latest[:-1]))


FROZEN_NO_FILL = ("ONE_PRICE_UP", "CONFIRMED_HALT", "PARENT_NO_SPENDABLE_CASH")
FROZEN_FILLED = ("PARENT_BOUGHT", "PARENT_BUY_PROXY")


def payoff(row, tape, d, j, earlier, preserve_reference=True):
    e, due = d + 1, d + 10
    if due >= len(tape.dates):
        return "RIGHT_CENSORED", np.nan, None
    if (preserve_reference and row.prior_entry in FROZEN_NO_FILL) or tape.state[e, j] == HALT:
        return "UNBUYABLE", np.nan, None
    opening = tape.opening[e, j]
    if not isfinite(opening):
        return "UNKNOWN_ENTRY", np.nan, None
    if tape.high[e, j] == tape.low[e, j]:
        prior = earlier[e, j]
        if prior < 0:
            return "UNKNOWN_ENTRY_ONE_PRICE_DIRECTION", np.nan, None
        if opening > tape.close[prior, j]:
            return "UNBUYABLE", np.nan, None
    for x in range(due, len(tape.dates)):
        close = tape.close[x, j]
        if not isfinite(close):
            continue
        if tape.high[x, j] == tape.low[x, j]:
            prior = earlier[x, j]
            if prior < 0 or close < tape.close[prior, j]:
                continue
        return "D10" if x == due else "DEFERRED", float(close / opening - 1), tape.dates[x]
    return "RIGHT_CENSORED_UNRESOLVED_EXIT", np.nan, None


def reference_observed(row):
    return row.prior_entry in (*FROZEN_NO_FILL, *FROZEN_FILLED)


def observed_entry(outcome):
    if outcome == "RIGHT_CENSORED":
        return "OUTSIDE_MATURITY"
    if outcome.startswith("UNKNOWN_ENTRY"):
        return "UNKNOWN"
    return "UNBUYABLE" if outcome == "UNBUYABLE" else "FILLED"


def basis_reconciliation(rows, tape, date_index, previous):
    columns = {code: j for j, code in enumerate(tape.ids)}
    entry, reference, exit_dates = Counter(), Counter(), Counter()
    differences, same_timeline = [], []
    for row in rows:
        if not reference_observed(row):
            continue
        d, j = date_index[row.day], columns[row.code]
        outcome, gross, close_day = payoff(row, tape, d, j, previous, preserve_reference=False)
        original_fill = "FILLED" if row.prior_entry in FROZEN_FILLED else "UNBUYABLE"
        entry[f"{original_fill}→{observed_entry(outcome)}"] += 1
        reference[row.prior_entry] += 1
        if isfinite(row.prior_40) and isfinite(gross):
            dates_equal = close_day == row.prior_exit_date
            exit_dates["exit_status_match" if outcome == row.prior_exit else "exit_status_disagree"] += 1
            exit_dates["exit_date_match" if dates_equal else "exit_date_disagree"] += 1
            difference = abs((gross - 0.004) - row.prior_40)
            differences.append(difference)
            if dates_equal and outcome == row.prior_exit and original_fill == observed_entry(outcome) == "FILLED":
                same_timeline.append(difference)

    def gaps(values):
        a = np.asarray(values) * 10000
        return dict(rows=len(a), abs_net40_gap_bp_quantiles=dict(zip(
            ("p50", "p90", "p95", "p99", "max"),
            np.quantile(a, (.5, .9, .95, .99, 1)).tolist(), strict=True)) if len(a) else None,
            abs_gap_over_bp={str(bp): int(np.count_nonzero(a > bp)) for bp in (10, 25, 50, 100)})

    return dict(
        basis="ACT107B_NATIVE_REFERENCE_VS_ACT108_SIGNED_HFQ",
        exact_signal_keys_checked=sum(reference.values()), original_entry_status_counts=dict(reference),
        authority_only_entry_status_contingency=dict(entry),
        realized_exit_alignment=dict(exit_dates),
        comparable=gaps(differences), same_timeline=gaps(same_timeline),
        reconciliation_limit=("Signal dates are keyed directly by the signed ACT107B tape. That tape does "
                              "not contain an independent realized entry date; both contracts specify D+1. "
                              "A comparable-row discrepancy with matched entry/exit status and exit date "
                              "does not require a timeline change. Native component prices and adjustment "
                              "contributions are unavailable in the tape; the precise source of each gap is unconfirmed."),
    )


def scoring(rows, tape, date_index, first, labels):
    columns = {code: j for j, code in enumerate(tape.ids)}
    returns = m.adjacent_returns(tape.close)
    previous = earlier_close_idx(tape.close)
    day_rows = defaultdict(list)
    for row in rows:
        day_rows[row.day].append(row)
    counts = Counter()
    hot_counts = []
    pool = defaultdict(list)
    timeline = sorted((first[code], code) for code in labels)
    i = 0
    max_feature_date = None
    max_exit_date = None
    for day, batch in sorted(day_rows.items()):
        d = date_index[day]
        while i < len(timeline) and timeline[i][0] < d:
            _, code = timeline[i]
            pool[labels[code]].append(columns[code])
            i += 1
        active, ranked = lag_heat(returns, d, pool)
        hot_counts.append(ranked)
        max_feature_date = tape.dates[d - 1]
        for row in batch:
            j = columns[row.code]
            row.fip, row.fip_pairs = m.fip60(tape.close[:, j], returns[:, j], d)
            row.hot = row.industry in active
            row.outcome, row.gross, exit_date = payoff(row, tape, d, j, previous)
            if exit_date is not None:
                max_exit_date = max(exit_date, max_exit_date or exit_date)
            counts[row.outcome] += 1
    return dict(
        outcome_counts=dict(counts), max_feature_input_date=max_feature_date, max_exit_date=max_exit_date,
        Dot_L2_HOT20=dict(tag="STATIC_V5_80_L2_PROXY_NON_PIT", slice_rows=sum(row.hot for row in rows),
                          candidate_symbols_with_labels=len(labels), candidate_signal_dates=len(hot_counts),
                          days_with_fewer_than_20_industries=sum(n < 20 for n in hot_counts),
                          available_industry_min=min(hot_counts), available_industry_max=max(hot_counts)),
        prior_return_crosscheck=basis_reconciliation(rows, tape, date_index, previous),
        fip_pairs_valid_bins=dict(Counter("60" if row.fip_pairs == 60 else "45..59" if row.fip_pairs >= 45
                                          else "0..44" for row in rows)),
    )


def percent(value):
    return "缺证" if value is None else f"{value:.4%}"


def format_report(result):
    a, b = result["Part_A"], result["Part_B"]
    p = lambda value: percent(value)
    ci = lambda values: "缺证" if values is None else f"[{p(values[0])}, {p(values[1])}]"
    lines = [
        "# ACT-108 五臂排序检验", "",
        f"QGQM_D1 裁决为 **{result['D1_verdict']}**。按主账 40bp 日均值排序，"
        f"最高实测值来自 **{result['best_arm']}**。本次为冻结历史窗研究，FIT=0/291。", "",
        "## Part A 全样本与 Dot L2_HOT20", "",
        "| 样本 / 因子 | 有效行 | Q1→Q5 净均值 | Q5−Q1（95% CI） | Spearman IC |",
        "|---|---:|---|---|---:|",
    ]
    for cohort, report in a.items():
        for arm, v in report.items():
            quintiles = " / ".join(p(q["metrics_40bp"]["mean"]) for q in v["quintiles"].values())
            lines.append(f"| {cohort} / {arm} | {v['n_scorable']} | {quintiles} | {p(v['Q5_minus_Q1_40bp'])} "
                         f"{ci(v['month_block']['CI95'])} | {v['Spearman_IC_40bp'] if v['Spearman_IC_40bp'] is not None else '缺证'} |")
    x = a["ALL"]["QGQM_D1"]["quintiles"]
    lines.extend(["", f"候选带 {result['candidate_rows']:,} 行，可评分模拟成交 {result['scorable_rows']:,} 行。"
                  f"空仓、右删失及缺证按摘要分列。热门行业切片为静态非 PIT 行业附账。"
                  f"FIP_60 使用任务书冻结的 60 个交易日公式。参考 [Da、Gurun、Warachka（2014）]({PAPER})。", "",
                  "D1 高低分组的极端收益尾部诊断如下。", "",
                  "| 组 | 收益尾部 | D1 均值 | FIP 均值 | 当日上影线均值 | 父策略腿量比均值 |",
                  "|---|---|---:|---:|---:|---:|"])
    residual_columns = ("d1_s_score", "FIP_60", "current_upper_shadow", "parent_leg_ratio")
    for q in ("Q1", "Q5"):
        for tail, stats in x[q]["residual_tails"].items():
            values = [stats["features"][column]["mean"] for column in residual_columns]
            columns = " | ".join(f"{value:.4f}" if value is not None else "缺证" for value in values)
            lines.append(f"| {q} | {tail}（{stats['n']} 行） | {columns} |")
    main = b["ALL"]
    lines.extend(["", "## Part B 同战法等级固定名额", "",
                  f"预检 {b['boundary_groups']} 组 / {b['boundary_days']} 日 / {b['boundary_rows']} 行。"
                  f"共同评分 {main['groups']} 组 / {main['days']} 日 / {main['planned_slots']} 名额。"
                  f"因分数缺失回退的组数为 D1 {b['fallback_groups']['QGQM_D1']}、"
                  f"FIP {b['fallback_groups']['FIP_60']}、组合 {b['fallback_groups']['COMBO_D1_FIP']}。"
                  f"三信号完整子样本的共同评分覆盖 {b['ALL_SIGNALS_COMPLETE']['days']} 日。", "",
                  "| 排序 | 40bp 日均值 | 20bp 日均值 | 日 ES05 / 逐笔 ES05（40bp） | ΔBASE（95% CI） | ΔRAND（95% CI） | 换股率 |",
                  "|---|---:|---:|---:|---|---|---:|"])
    for arm in m.ARMS:
        v = main["40"]["arms"][arm]
        c = main["40"]["contrasts"][arm]
        compare = [f"{p(x['delta'])} {ci(x['month_block']['CI95'])}" for x in c.values()]
        lines.append(f"| {arm} | {p(v['daily']['mean'])} | {p(main['20']['arms'][arm]['daily']['mean'])} | "
                     f"{p(v['daily']['ES05'])} / {p(v['trade']['ES05'])} | {' | '.join(compare)} | {p(v['swap_ratio'])} |")
    promoted = "、".join(result["promotions"]) or "无"
    provenance = result["outcome_audit"]["prior_return_crosscheck"]
    gap = provenance["same_timeline"]
    distribution = gap["abs_net40_gap_bp_quantiles"]
    fip_a = a["ALL"]["FIP_60"]["month_block"]["CI95"]
    fip_rand = main["40"]["contrasts"]["FIP_60"]["RAND_199"]
    lines.extend(["", f"满足晋级门槛的排序为 **{promoted}**。"
                  f"FIP_60 的 Part A 区间为 {ci(fip_a)}。Part B 相对 RAND 的按月区间为 "
                  f"{ci(fip_rand['month_block']['CI95'])}，按股区间为 {ci(fip_rand['whole_stock']['CI95'])}。"
                  "摘要含分位中位数、胜率、ES05、按股重抽样与行业附账。"
                  f"与 ACT-107B 原生报价重叠的 {provenance['comparable']['rows']} 个价格回报中，"
                  f"{gap['rows']} 个的成交状态和退出日期一致，后者净收益绝对差中位 {distribution['p50']:.2f}bp，"
                  f"超过 100bp 的有 {gap['abs_gap_over_bp']['100']} 个，最大 {distribution['max']:.2f}bp。"
                  "两任务使用不同的报价依据。本次五臂统一使用授权日线，个别差异的价格或复权归因仍缺证。"
                  f"原候选带另有 {provenance['authority_only_entry_status_contingency'].get('FILLED→UNKNOWN', 0)}"
                  " 行已成交记录在授权日线中缺开盘证据，按缺证处理。", "",
                  "实验仅涉及 2018-06-01 至 2023-12-29 已签日线，"
                  "2024+ 解码 0B，分钟线读取 0，PFT V4 访问 0。S_FIT=0、B_FIT=0、orders_sent=false。", ""])
    return "\n".join(lines)


def run(fixtures_only, reconcile_only):
    start = monotonic()
    doc = json.loads(SOP.read_bytes())
    require(doc["documentId"] == SOP_ID and "116" in doc["text"], "wrong ACT-108 contract")
    suite = fixtures()
    print("T1_T3=3/3 PASS", flush=True)
    if fixtures_only:
        return
    if not reconcile_only:
        write(CONTROLLER / "writer_fixtures.json", suite)
    rows = parse_rows()
    boundary = m.groups(rows)
    observed = (len(boundary), len({x[0] for x in boundary}), sum(len(x[2]) for x in boundary),
                sum(all(isfinite(row.d1) for row in x[2]) for x in boundary))
    require(observed == (116, 116, 994, 84), f"ACT-108 boundary preflight parity {observed}")
    print("TAPE_EXACT=5202;BOUNDARY=116/116/994;D1_COMPLETE=84", flush=True)
    days = calendar()
    dates = {day: i for i, day in enumerate(days)}
    if reconcile_only:
        rows = [row for row in rows if reference_observed(row)]
    first, labels = industry_members(rows, dates)
    ids = tuple(sorted(first))
    audit = {}
    tape = read_local_tape(days, ids, tuple(labels.get(code, "") for code in ids),
                           AUTHORITY, CONFIG, (REHAB_ROOT,), audit,
                           lambda n, total, _: print(f"AUTHORIZED_DAILY_SYMBOLS={n}/{total}", flush=True))
    require(audit["market_source_boundary"]["later_decoded_bytes"] == 0, "out-of-scope market numeric decode")
    if reconcile_only:
        observed = basis_reconciliation(rows, tape, dates, earlier_close_idx(tape.close))
        write(CONTROLLER / "writer_reconciliation.json", dict(comparison=observed, authority=audit,
                                                              mode="KNOWN_PRIOR_ENTRIES_ONLY"))
        print(f"ACT108_BASIS_RECONCILED;rows={len(rows)};symbols={len(ids)}", flush=True)
        return
    write(CONTROLLER / "writer_daily_authority.json", audit)
    outcomes = scoring(rows, tape, dates, first, labels)
    require(outcomes["max_exit_date"] <= LAST and outcomes["max_feature_input_date"] < LAST, "date embargo")
    a, b = m.part_a(rows), m.part_b(boundary)
    require(b["ALL"]["days"] and all(v["n_scorable"] for v in a["ALL"].values()), "empty primary scored cohort")
    verdict = m.verdicts(a, b)
    denominator = sum(isfinite(row.gross) for row in rows)
    best = max(m.ARMS, key=lambda arm: b["ALL"]["40"]["arms"][arm]["daily"]["mean"])
    result = dict(
        task="ACT-108", status="SUCCESS", T1_T3="3/3 PASS", fixtures=suite, candidate_rows=len(rows),
        scorable_rows=denominator, scorable_rows_definition="finite completed HFQ entry/exit trade; factor-specific exclusions separate",
        D1_verdict=verdict["QGQM_D1"]["verdict"], best_arm=best, best_arm_definition="descriptive primary 40bp daily net mean",
        promotions=[arm for arm, v in verdict.items() if v["verdict"] == "PROMOTE_TO_RESEARCH_CANDIDATE"],
        signal_verdicts=verdict, governance=GOVERNANCE, Part_A=a, Part_B=b, residuals_location="Part_A.*.*.quintiles.Q1/Q5.residual_tails",
        outcome_audit=outcomes, methodology=RECIPE, research_paper=PAPER, source=audit,
        upstream=dict(tape_file_id=TAPE_ID, tape_bytes=1_384_000, tape_sha256=TAPE_SHA,
                      SOP_file_id=SOP_ID, SOP_revision=doc["revisionId"], SOP_sha256=digest(SOP),
                      signed_calendar_sha256=INPUTS["master.json"][2], daily_reader_sha256=digest(SOURCE / "research/qgqm_act105/local_daily.py")),
        scope=dict(first=FIRST, last=LAST, daily_symbols=len(ids), signal_start="2020-01-02", signal_end=LAST,
                   costs_bp=[40, 20], random_draws=m.RAND_DRAWS, bootstrap_draws=m.CI_DRAWS, seed=m.SEED,
                   source_base="afc95d6b8fe8c26cf30b914d0542af7cf59af17b"),
        wall_seconds=monotonic() - start, computed_utc=datetime.now(timezone.utc).isoformat(),
        local_cleanup=dict(status="PENDING_CONTROLLER_VERIFICATION", files=None, bytes=None,
                           disposable_dir="temp_cache", disposable_names=["approved.sb"]),
    )
    summary, report = (DELIVERABLES / FORMAT.format(kind, ext)
                       for kind, ext in (("SUMMARY", "json"), ("REPORT", "md")))
    write(summary, result)
    with report.open("x", encoding="utf-8") as handle:
        handle.write(format_report(result))
    require(json.loads(summary.read_bytes())["D1_verdict"] == result["D1_verdict"]
            and result["D1_verdict"] in report.read_text(encoding="utf-8"), "deliverable cross-check")
    write(CONTROLLER / "writer_artifacts.json",
          {p.name: {"sha256": digest(p), "bytes": p.stat().st_size} for p in (summary, report)})
    print(f"ACT108_ARTIFACTS_VALIDATED;wall_seconds={result['wall_seconds']:.3f};scorable_rows={denominator};"
          f"verdict={result['D1_verdict']};best_arm={best}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--sandbox-profile", action="store_true")
    modes.add_argument("--fixtures-only", action="store_true")
    modes.add_argument("--reconcile-only", action="store_true")
    args = parser.parse_args()
    if args.sandbox_profile:
        print(sandbox_profile())
    else:
        run(args.fixtures_only, args.reconcile_only)
