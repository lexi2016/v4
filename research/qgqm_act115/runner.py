"""Run the frozen ACT-115 paper accounts under the exact signed source fence."""
import argparse
from datetime import datetime
from itertools import product
import json
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
import sys
from time import monotonic
from zoneinfo import ZoneInfo

import numpy as np

from research.qgqm_act105.local_daily import packed_day_index, raw_day_records, rehab_prefix
from research.qgqm_act105.source import FIRST, INPUTS, LAST, require
from research.qgqm_act107a.evaluate import RESAMPLES
from research.qgqm_act110b.runner import (
    AUTHORITY, CALENDAR, CONFIG, FROZEN_LOCAL, GOVERNANCE, POOL, READ_DIRS, REHAB_ROOT,
    DailyAssetFence, approved_assets, calendar, digest, quote, read_signed, roster, sandbox_denied, source_pins, write,
)
from research.qgqm_act111.engine import FIRST_EVAL, prepare, read_with_opening_view
from research.qgqm_act111.runner import fixture_clock
from research.qgqm_act113.engine import build_pullbacks, check_cooldowns

from .engine import (
    ANTI, ARMS, DOMAINS, EVENTS, FEES, INITIAL_CASH, RAND, SEEDS, TOP, VETO, YEARS,
    CLOSE_DOWN, CLOSE_MISSING, OPEN_LIMIT, OPEN_MISSING, Quotes, candidate_tapes,
    execution_quotes, orders, run_account, simulate, split_day, verdict,
)

MODULE = Path(__file__).resolve().parent
SOURCE = MODULE.parents[1]
ROOT = SOURCE.parent
CONTROLLER = ROOT / "controller"
DELIVERABLES = ROOT / "deliverables"
PROFILE = ROOT / "temp_cache/approved.sb"
SOP = CONTROLLER / "SOP.json"
METHODS = CONTROLLER / "writer_frozen_methods.json"
SOP_ID = "1p6fwjBak3NG14icj0ob8zXmLMCFsJU2DnhqX_1ztTZI"
SOP_REVISION = "AHj4eMRWP9D6FU9S28L3k-t-qCCBBsrqngXOWVl5RjipP7d39rILXPIqI5CK3gFUxRFNzB2W5Jg4MNoEX7BD9_p2eWGiWlg4uDlKooMdWuU"
ANCHOR = (Path.home() / "Desktop/待删除文件夹/ACT113_QGQM_SMALLCAP_ARCHETYPE_20261202/deliverables"
          / "ACT113_QGQM_SMALLCAP_ARCHETYPE_SUMMARY_20261202.json")
ANCHOR_SHA = "04dba319f414a25a35349be8c9402e120eba23f740c05aace96064cd0695295d"
ANCHOR_BYTES = 177086
EVIDENCE = {key: CONTROLLER / f"writer_{key}.json" for key in ("fixtures", "daily_authority", "anchor", "artifacts")}
OUTPUTS = {key: DELIVERABLES / f"ACT115_QGQM_D2A_PAPER_ACCOUNT_{key.upper()}_20261202.{ext}"
           for key, ext in (("summary", "json"), ("report", "md"))}
METHOD = {
    "asof": "2018-06-01..2023-12-29 only; paper-account evaluation starts 2020-01-02.",
    "event_plan": "ACT-113 reviewed E_SURGE and E_PULLBACK plans and whole lag/cooldown ledgers exact. "
                  "SURGE retains inherited E_GAP interaction; PB keeps its separate clock. "
                  "Each simulated account adds an actual-buy inclusive 10-session cooldown.",
    "tiers": "Within each regime and session, sort strictly lagged positive finite 20-session amount and independently "
             "positive finite 60-session amplitude, lexical code tie break and np.array_split into thirds. Tiers do not "
             "condition on D2A qualification. LOW is lowest amount third; LOW_HIGH is its intersection with highest amplitude third.",
    "quintiles": "Within frozen event-day/stratum, original ACT-111 ORTHO on finite known-score names, "
                 "one descending-score, lexical-code total rank. Q5 and Q1 each take exactly floor(n/5) "
                 "from opposite ends of the same order, with no overlap or assigned remainder. "
                 "When n<5 both tails are empty. Freeze before own held/cooldown filters and opening fill. "
                 "RAND alone can plan otherwise eligible DNA-unknown names. VETO draws from known-score non-Q1.",
    "random": "PCG64 seed 107..131 separately per trial and event/domain. Lexical frozen candidate sequence "
              "is shuffled once per seed/date; both random arms and both costs use the same day priority before exclusions. "
              "Cash, lots, entry timestamps, attempts and exits never shared.",
    "execution": "CNY 1e6, 10 slots. Attempt only first available eligible names up to pre-open remaining capacity, "
                 "budget equal to pre-open cash divided by empty slots. Independent ACT-111 causal opens/strict limits. "
                 "Failed/unknown openings leave cash and slot unused for the day; no replacement or retry order. "
                 "Separate future event may qualify if path rules allow. Fractional HFQ units are a paper convention.",
    "fees": {"40bp_buy_sell": [0.001, 0.003], "20bp_buy_sell": [0.0005, 0.0015],
             "identity": "qty=budget/(O*(1+buy_fee)); seller credit=qty*C*(1-sell_fee)"},
    "exits_and_marks": "Opening comes before the same session's close. Earliest sale is at d+5 close, deferring until "
                       "first trusted permitted close for missing closes or observed one-price down proxy vs last trusted "
                       "close; flat without prior direction evidence defers. Hold and gross-mark remainder on 2023-12-29; "
                       "carry latest trusted close when absent, or entry open if there has never been a trusted close. "
                       "Separate exact/stale/proxy marks, no forced liquidation. No official halt, limit, auction or queue evidence.",
    "statistics": "Four-calendar-year CAGR, annual NAV ratios versus prior year-end (starting cash before 2020), "
                  "negative signed close-to-close MaxDD including initial NAV, Calmar=CAGR/abs(MaxDD), "
                  "sample-SD daily Sharpe with sqrt(252) and zero risk-free, exit-fill net win-rate, "
                  "worst ceil(5%*n) mean ES05 separately for daily NAV returns and closed-trade net returns. "
                  "Trade count is round trips, with buy/sell fill counts separate. Flat days refer to close inventory. "
                  "Each path is measured before random mean/p05/p95 aggregation. Daily NAV curves as rounded CNY cents "
                  "for compact delivery, unrounded in all metrics and fingerprints.",
    "gate": "40bp each fixed event/domain book independently. READY: strict TOP CAGR wins against >=23/25 RAND seeds "
            "and TOP annual return exceeds RAND mean in >=3/4 years and TOP−ANTI paired daily log-return moving "
            "3-calendar-month block boot CI95 lower>0 plus positive CAGR difference. 1,999 PCG64(107) "
            "replicates, no fitted parameters. Otherwise WEAK if any same primary book confirms TOP over ANTI. "
            "Reject only when all four primary books have strictly negative paired CI upper; otherwise inconclusive. "
            "Track VETO mean CAGR rank versus RAND and paired per-seed deltas. Gate label is research only.",
}


def profile_text():
    source_pins()
    ids, _ = roster()
    archive, _, _ = approved_assets(frozenset(ids))
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    dependencies = [SOURCE / f"research/qgqm_act{name}" for name in ("105", "107a", "110b", "111", "112", "113")]
    dirs = (MODULE, *dependencies, runtime, DELIVERABLES, PROFILE.parent, *READ_DIRS)
    files = (SOURCE, SOURCE / "research", SOP, METHODS, ANCHOR, POOL, CALENDAR, archive,
             *FROZEN_LOCAL, *EVIDENCE.values())
    allow_dirs = " ".join(f"(subpath {quote(path)})" for path in dirs)
    allow_files = " ".join(f"(literal {quote(path)})" for path in dict.fromkeys(files))
    writes = " ".join(f"(literal {quote(path)})" for path in EVIDENCE.values())
    return "\n".join((
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
        '(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/tmp") (subpath "/private/tmp"))',
        f"(allow file-read-data {allow_dirs} {allow_files})",
        f"(allow file-write* (subpath {quote(DELIVERABLES)}) {writes})",
    ))


def fixture_account():
    opening, closing = np.full((12, 12), 10.), np.full((12, 12), 11.)
    open_state, close_state = np.zeros((12, 12), np.uint8), np.zeros((12, 12), np.uint8)
    open_state[0, 0], open_state[0, 3] = OPEN_MISSING, OPEN_LIMIT
    close_state[5, 1] = CLOSE_DOWN
    close_state[5:, 2] = CLOSE_MISSING
    closing[5:, 2] = np.nan
    empty = np.empty(0, dtype=int)
    plans = [empty for _ in range(12)]
    plans[0] = np.arange(12)
    plans[5] = np.array([10, 11, 1])
    plans[7] = np.array([1, 2])
    plans[10] = np.array([1])
    plans[11] = np.array([1])
    quotes = Quotes(opening, closing, open_state, close_state)
    accounts = {key: run_account(plans, quotes, *fees) for key, fees in FEES.items()}
    for fee, result in accounts.items():
        a = result.audit
        buy, sell = FEES[fee]
        expected = 1.1 * (1 - sell) / (1 + buy) - 1
        require(a["buy_fills"] == 11 and a["opening_attempts"] == 13 and a["sell_fills"] == 9
                and a["unfilled_missing_open"] == a["unfilled_opening_limit_proxy"] == 1
                and a["max_occupied_slots"] == 10 and a["terminal_positions"] == 2
                and a["positions_ever_deferred"] == 2 and a["deferred_then_sold"] == 1
                and a["terminal_stale_trusted_close_marks"] == 1 and a["terminal_deferred_positions"] == 1
                and a["cash_max_error_CNY"] < 1e-6 and np.allclose(result.trades, expected, atol=1e-15, rtol=0),
                f"T1 account cash/fees/cooldown/no-refill/defer fixture {fee}bp")
    fixture_clock()
    return {"cash_max_error_CNY": max(x.audit["cash_max_error_CNY"] for x in accounts.values()),
            "no_refill_open_failure_and_no_retry": True, "opens_precede_same_day_closes": True,
            "T_plus_5_defer_to_legal_close": True, "both_fee_identities": True, "terminal_stale_mark": True,
            "opening_clock": True}


def fixture_paths():
    ids = np.array([f"{i:02}" for i in reversed(range(11))])
    for n in range(1, 12):
        members = np.arange(n)
        quota = n // 5
        tied = split_day(members, np.zeros(11), ids)
        distinct = split_day(members, np.arange(11, dtype=float), ids)
        for row in (tied, distinct):
            require(len(row.top) == len(row.bottom) == quota and len(row.veto) == n - quota
                    and not np.intersect1d(row.top, row.bottom).size
                    and np.array_equal(row.all, members)
                    and np.array_equal(row.top, np.arange(n - 1, n - 1 - quota, -1)),
                    "T2 symmetric floor(n/5) tail membership")
        require(np.array_equal(tied.bottom, np.arange(quota - 1, -1, -1))
                and np.array_equal(distinct.bottom, np.arange(quota)), "T2 lexical ties or anti order drift")
    scores = np.linspace(0, 1, 12)
    scores[11] = np.nan
    day = split_day(np.arange(12), scores, np.asarray([f"{i:02}" for i in range(12)]))
    require(11 in day.all and 11 not in day.top and 11 not in day.bottom and 11 not in day.veto,
            "T2 compare DNAs only on available history")
    quotes = Quotes(np.full((8, 12), 10.), np.broadcast_to(np.linspace(7, 15, 12), (8, 12)),
                    np.zeros((8, 12), np.uint8), np.zeros((8, 12), np.uint8))
    plans = (day,) * 8
    fingerprints = set()
    for seed in SEEDS:
        assigned, same = orders(plans, seed), orders(plans, seed)
        require(all(np.array_equal(a, b) for arm, twin in zip(assigned, same, strict=True)
                    for a, b in zip(arm, twin, strict=True)), "T2 seeded schedule not reproducible")
        require(all(np.array_equal(arm, control[np.isin(control, day.veto)])
                    for arm, control in zip(*assigned, strict=True)), "T2 mismatch in immutable seed priority")
        fingerprints.add(tuple(assigned[1][0]))
    require(len(fingerprints) == 25, "T2 not 25 independent seed priorities")
    top, anti = orders(plans)
    veto, rand = orders(plans, SEEDS[0])
    first = [run_account(schedule, quotes, *FEES["40"]).audit["path_sha256"] for schedule in (top, veto, rand, anti)]
    reverse = [run_account(schedule, quotes, *FEES["40"]).audit["path_sha256"] for schedule in (anti, rand, veto, top)]
    require(first == reverse[::-1] and len(set(first)) == 4, "T2 four paths not independent of order")
    dates = ("2020-01-02", "2020-01-03", "2021-01-04", "2021-01-05",
             "2022-01-04", "2022-01-05", "2023-01-03", "2023-01-04")
    mock = simulate(plans, quotes, dates)
    all_books = {event: {domain: mock for domain in DOMAINS} for event in EVENTS}
    sample = {"books": all_books, "decision": verdict(all_books), "wall_seconds": 0.0, "peak_rss_bytes": 0,
              "qa": {"accounts": 416, "cash_max_error_CNY": 0.0}, "account_dates": dates}
    text = report(sample)
    require(all(value in text for value in (*EVENTS, *DOMAINS, *ARMS, sample["decision"]["label"])),
            "T2 synthetic report missing a branch or book")
    return {"fixed_seed_count": 25, "four_order_independent_paths": True,
            "matched_seed_priority_before_exclusions": True, "report_smoke_check": True,
            "symmetric_tail_sizes": list(range(1, 12)), "tied_tails_disjoint": True}


def fixtures(pool, pins, fence):
    one, two = fixture_account(), fixture_paths()
    keys = packed_day_index((FIRST, LAST))
    counts = {"predecode_noncalendar_records_skipped": 0, "daily_numeric_records_decoded": 0,
              "rehab_later_rows_skipped_before_value_decode": 0}
    legal = next(iter(keys)) + bytes(28)
    future = (20240102).to_bytes(4, "little") + bytes([255] * 28)
    rows = raw_day_records(legal + future, keys, counts)
    factors = b'{"code":"SZ.002242","events":[{"ex_div_date":"2024-01-02"}]}'
    rehab = rehab_prefix(factors, "002242.SZ", 1, counts)
    probes = {
        "network_denied": sandbox_denied("network-outbound"),
        "worktree_nonmarket_read_denied": sandbox_denied("file-read-data", SOURCE / "AGENTS.md"),
        "outside_run_read_denied": sandbox_denied("file-read-data", ROOT.parent / "outside_ACT115"),
        "volumes_denied": sandbox_denied("file-read-data", Path("/Volumes/Ventoy")),
        "daily_authority_write_denied": sandbox_denied("file-write-data", AUTHORITY),
        "source_module_write_denied": sandbox_denied("file-write-data", MODULE),
        "off_pool_open_denied_before_syscall": fence.test(),
    }
    require(set(rows) == {0} and not rehab and all(value == 1 for value in counts.values()) and all(probes.values())
            and pool["count"] == 3875 and pool["KB10_intersection"] == 0 and pool["custodian_all_intersections_zero"],
            "T3 signed roster, forbidden paths or numeric cutoff fence")
    return {"T1": "PASS", "T2": "PASS", "T3": "PASS", "T1_account": one, "T2_paths": two,
            "sandbox_probes": probes, "synthetic_cutoff_counts": counts, "pool": pool, "pins": pins}


def extract(view, arm, metric):
    stats = view["arms"][arm]
    if arm in (TOP, ANTI):
        return stats["trial"]["metrics"][metric]
    return stats["trial_first_distribution"][metric]["mean"]


def percent(value):
    return "UNKNOWN" if value is None else f"{value:+.4%}"



def veto_coverage(payload):
    coverage = payload.get("provenance", {}).get("candidate_coverage")
    if coverage is None:
        return ""
    parts = []
    for event, domain in product(EVENTS, DOMAINS):
        key = f"{event}/{domain}"
        counts = coverage[key]
        total = counts["candidate_stock_days"]
        eligible = counts["dna_known_stock_days"] - counts["q1_stock_days"]
        unknown = counts["dna_unknown_rand_only_stock_days"]
        ratio = f"{eligible / total:.2%} / {unknown / total:.2%}" if total else "UNKNOWN"
        parts.append(f"{key} {ratio}")
    return "按计划候选股票日计，VETO 入围占比 / ALL_RAND 中 DNA 缺证占比分别为 " + "，".join(parts) + "。"


def report(payload):
    sections = [
        "# ACT-115｜D2A_ORTHO 小盘 10 槽纸面账户实测",
        "",
        f"按冻结门槛裁决 **{payload['decision']['label']}**。"
        f"行情内核运行 {payload['wall_seconds']:.2f} 秒。账户窗 {payload['account_dates'][0]}–"
        f"{payload['account_dates'][-1]}，{len(payload['account_dates'])} 个会话，{payload['qa']['accounts']} 条独立路径。",
        "",
        "同一交易日先尝试开盘买入，再处理到期收盘退出。现金按开盘空槽分配，缺开盘、开盘涨停代理或开盘规则缺证留空，"
        "当日无补买。T+5 无可信收盘或一字向下代理时顺延，期末持仓以收盘价估值，缺证沿用最近可信收盘或开盘代理。"
        "实际停牌、特殊涨跌停、成交队列及滑点缺证。随机臂先逐路径计算指标，再取均值及 p05/p95。",
        "",
        "小盘域由制度组内滞后成交额最低三分位定义。高振幅域再取制度组内滞后振幅最高三分位。"
        "域划分使用纯价量证据。每日 Q5 与 Q1 各取有效样本数除以五后向下取整，样本不足五只时两端均为空。"
        "VETO 在 D2A 分数有效的候选中剔除 Q1，并排除 DNA 缺证候选。"
        "ALL_RAND 保留其余条件合格的缺证候选，故 VETO 相对 ALL_RAND 的比较同时包含分数可用性和 Q1 筛选差异。"
        + veto_coverage(payload),
        "",
    ]
    for fee in FEES:
        sections += [
            f"## {fee}bp 账户结果", "",
            "|事件|域|臂|累计|CAGR|MaxDD|Calmar|Sharpe|胜率|日 ES05|逐笔 ES05|完结笔数|空仓日|2020/21/22/23|",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
        for event, domain in product(EVENTS, DOMAINS):
            view = payload["books"][event][domain][fee]
            for arm in ARMS:
                annual = extract(view, arm, "annual") if arm in (TOP, ANTI) else {
                    key: value["mean"] for key, value in view["arms"][arm]["trial_first_distribution"]["annual"].items()}
                metrics = [percent(extract(view, arm, key)) for key in ("cumulative", "CAGR", "MaxDD")]
                metrics += [f"{value:.3f}" if (value := extract(view, arm, key)) is not None else "UNKNOWN"
                            for key in ("Calmar", "Sharpe")]
                metrics += [percent(extract(view, arm, key)) for key in ("win_rate", "ES05_daily", "ES05_trade")]
                metrics += [f"{extract(view, arm, 'trade_count'):.1f}", percent(extract(view, arm, "flat_close_share"))]
                metrics += ["/".join(percent(annual.get(year)) for year in YEARS)]
                sections.append("|" + "|".join([event, domain, arm, *metrics]) + "|")
        sections.append("")
    sections += [
        "## 路径比较", "",
        "|费用|事件|域|TOP / VETO均值超过 RAND|TOP 跑赢随机均值年数|TOP−ANTI CAGR|配对日对数收益差 95% CI|RAND / VETO CAGR P05…P95|",
        "|---|---|---|---|---:|---:|---|---|",
    ]
    for fee, event, domain in product(FEES, EVENTS, DOMAINS):
        view = payload["books"][event][domain][fee]
        c = view["comparison"]
        ci = c["TOP_minus_ANTI_daily_log_block_CI95"]
        bands = [view["arms"][arm]["trial_first_distribution"]["CAGR"] for arm in (RAND, VETO)]
        sections.append("|" + "|".join([
            f"{fee}bp", event, domain, f"{c['TOP_over_RAND25_count']}/25，{c['VETO_mean_over_RAND25_count']}/25",
            f"{c['TOP_years_over_RAND_mean']}/4", percent(c["TOP_minus_ANTI_CAGR"]),
            "…".join(map(percent, ci)) if ci else "UNKNOWN",
            "；".join(f"{percent(x['p05'])}…{percent(x['p95'])}" for x in bands),
        ]) + "|")
    sections += [
        "", "主裁决只用 40bp。同一事件和同一证券域须同时达到随机排名、年度胜出和 TOP−ANTI 三项门槛。"
        "TOP−ANTI 区间基于相同日期两条路径的日对数收益差，按连续三个月移动块重抽样 1,999 次。"
        "分组门槛与本次同一历史样本的多组比较均按研究口径报告。",
        "", "JSON 附每条路径的日度 NAV（人民币分）、本账户现金误差、成交与未成交原因、延期与陈旧估值计数、"
        "年度收益及路径指纹。该历史纸面结果采用日线代理和可分单位。FIT=0/291，2024+ 解码 0 B，"
        "分钟读入 0，PFT V4 接触 0。", "",
    ]
    return "\n".join(sections)


def all_paths(books):
    for event, domain, fee in product(EVENTS, DOMAINS, FEES):
        for arm, data in books[event][domain][fee]["arms"].items():
            if arm in (TOP, ANTI):
                yield data["trial"]
            else:
                yield from data["trials"].values()


def valid_saved(payload):
    days = len(payload["account_dates"])
    paths = list(all_paths(payload["books"]))
    require(len(paths) == 416 and all(len(row["NAV_CNY_cents"]) == days for row in paths), "account scope or dates")
    checks = []
    for row in paths:
        m, a = row["metrics"], row["audit"]
        require(a["max_occupied_slots"] <= 10 and a["buy_fills"] == a["sell_fills"] + a["terminal_positions"]
                and m["trade_count"] == a["sell_fills"] and set(m["annual"]) == set(YEARS)
                and abs(a["terminal_cash"] + a["terminal_marked_holdings"] - m["final_NAV"]) < 1e-6
                and abs(row["NAV_CNY_cents"][-1] - m["final_NAV"] * 100) <= .5000001,
                "slot/terminal/annual account reconciliation failed")
        checks.append(a["cash_max_error_CNY"])
    return {"accounts": len(paths), "cash_max_error_CNY": max(checks),
            "unique_path_sha_count": len({p["audit"]["path_sha256"] for p in paths})}


def run():
    started = monotonic()
    contract = json.loads(SOP.read_bytes())
    require((contract["documentId"], contract["revisionId"]) == (SOP_ID, SOP_REVISION), "ACT-115 SOP revision drift")
    require(json.loads(METHODS.read_bytes()) == METHOD, "ACT-115 pre-decode method freeze drift")
    inherited = read_signed(ANCHOR, ANCHOR_BYTES, ANCHOR_SHA)["provenance"]
    ids, pool = roster()
    pins = source_pins()
    fence = DailyAssetFence(ids)
    fixture_report = fixtures(pool, pins, fence)
    write(EVIDENCE["fixtures"], fixture_report)
    print("T1_T3=3/3 PASS BEFORE_NUMERIC_DECODE", flush=True)
    days = calendar()
    start = days.index(FIRST_EVAL)
    audit = {}
    tape, opening = read_with_opening_view(days, ids, (None,) * len(ids), AUTHORITY, CONFIG, (REHAB_ROOT,), audit,
                                           lambda n, total, _: print(f"AUTHORIZED_HFQ_SYMBOLS={n}/{total}", flush=True))
    boundary = audit["market_source_boundary"]
    require(tape.ids == ids and tape.dates == days and audit["archive_primary_members"] == 3875
            and (boundary["first"], boundary["last"], boundary["later_decoded_bytes"]) == (FIRST, LAST, 0),
            "ACT-115 daily scope drift")
    require(fence.denied == len(READ_DIRS) and fence.opened <= fence.allowed, "ACT-115 asset fence breach")
    audit["daily_asset_fence"] = fence.identity()
    write(EVIDENCE["daily_authority"], audit)
    market = prepare(tape, opening)
    pullback, pb = build_pullbacks(tape, market)
    plans = {"E_SURGE": market.plans["E_SURGE"], "E_PULLBACK": pullback}
    plan_audit = {"E_SURGE": market.event_audit["E_SURGE"], "E_PULLBACK": pb}
    overlap = check_cooldowns(plans)
    require(market.event_audit == inherited["act112_anchor"]["opening_plan_audit"]
            and plan_audit == inherited["event_plan_audit"] and overlap == inherited["holding_window_audit"],
            "ACT113 source event/overlap ledger drift")
    write(EVIDENCE["anchor"], {"ACT113_summary_sha256": ANCHOR_SHA, "status": "EXACT",
                              "event_plan_audit": plan_audit, "holding_window_audit": overlap})
    print("ACT113_FULL_EVENT_CLOCK_LEDGER=EXACT", flush=True)
    candidates, coverage = candidate_tapes(tape, market, plans, start, lambda msg: print(msg, flush=True))
    prices = execution_quotes(tape, market, start)
    dates = days[start:]
    books = {event: {} for event in EVENTS}
    for event, domain in product(EVENTS, DOMAINS):
        books[event][domain] = simulate(candidates[event, domain], prices, dates)
        print(f"ACCOUNT_BOOK_COMPLETE={event}/{domain}", flush=True)
    inventory = {PROFILE.name: {"bytes": PROFILE.stat().st_size, "sha256": digest(PROFILE)}}
    payload = {"task": "ACT-115", "status": "SUCCESS", "fixtures": fixture_report, "governance": GOVERNANCE,
               "sop": {"id": SOP_ID, "revision": SOP_REVISION, "sha256": digest(SOP)}, "method": METHOD,
               "method_sha256": digest(METHODS), "seeds": list(SEEDS), "bootstrap_replicates": RESAMPLES,
               "account_dates": dates, "books": books, "decision": verdict(books),
               "provenance": {"pool": pool, "source_pins": pins, "calendar_sha256": INPUTS["master.json"][2],
                              "local_daily": audit, "act113_summary_sha256": ANCHOR_SHA, "event_plan_audit": plan_audit,
                              "holding_window_audit": overlap, "candidate_coverage": {
                                  f"{event}/{domain}": values for (event, domain), values in coverage.items()}},
               "local_cleanup": {"status": "PENDING_CONTROLLER_VERIFICATION", "files": None, "bytes": None,
                                 "disposable_dir": "temp_cache", "disposable_names": sorted(inventory),
                                 "pre_upload_inventory": inventory},
               "wall_seconds": monotonic() - started, "peak_rss_bytes": getrusage(RUSAGE_SELF).ru_maxrss,
               "computed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()}
    payload["qa"] = valid_saved(payload)
    text = report(payload)
    write(OUTPUTS["summary"], payload)
    with OUTPUTS["report"].open("x", encoding="utf-8") as out:
        out.write(text)
    saved = json.loads(OUTPUTS["summary"].read_bytes())
    require(saved["qa"] == valid_saved(saved) and saved["decision"] == verdict(saved["books"])
            and report(saved) == OUTPUTS["report"].read_text(encoding="utf-8"), "saved account evidence discrepancy")
    manifest = {p.name: {"bytes": p.stat().st_size, "sha256": digest(p)} for p in OUTPUTS.values()}
    write(EVIDENCE["artifacts"], manifest)
    print(json.dumps({"decision": payload["decision"]["label"], "seconds": payload["wall_seconds"],
                      "rss_bytes": payload["peak_rss_bytes"], "qa": payload["qa"], "artifacts": manifest}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--profile", action="store_true")
    mode.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    expected = Path.home() / "Desktop/学习/agents调试/_active_runs/ACT115_QGQM_D2A_PAPER_ACCOUNT_20261202"
    require(ROOT == expected and sys.dont_write_bytecode, "ACT-115 source or bytecode write scope")
    if args.profile:
        print(profile_text())
    elif args.freeze:
        write(METHODS, METHOD)
    else:
        run()


if __name__ == "__main__":
    main()
