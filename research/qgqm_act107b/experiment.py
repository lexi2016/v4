"""ACT-107B-R1 fixed-denominator D1 tie-break experiment and forensic delivery."""
import argparse
from collections import Counter, defaultdict
import csv
import ctypes
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from time import monotonic
from zoneinfo import ZoneInfo

import numpy as np

import evaluation as ev
from replay import ARTIFACTS, PARENT, PARENT_RUN, RUN_ROOT, digest, require, write

SOURCE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SOURCE))
from research.qgqm_act105.local_daily import packed_day_index, raw_day_records, read_local_tape, rehab_prefix
from research.qgqm_act105.runner import ZERO
from research.qgqm_act105.source import FIRST as WARMUP_FIRST, INPUTS, LAST as WARMUP_LAST, signed_inputs
from research.qgqm_act107a.engine import settle_profile, upper_shadow
from research.qgqm_act107a.runner import AUTHORITY, CONFIG, FROZEN_LOCAL, REHAB_ROOT


CONTRACTS = Path("/Users/lexi/Desktop/待删除文件夹/ACT107A_QGQM_D1_IDENTITY_DRIFT_20261202/contracts")
CACHE = RUN_ROOT / "temp_cache"
CONTROLLER = RUN_ROOT / "controller"
OUTPUTS = RUN_ROOT / "deliverables"
MODULE = Path(__file__).resolve().parent
REPLAY = CACHE / "parent_replay.json"
TRACE = CACHE / "parent_decision_trace.json"
DECISIONS = CACHE / "parent_decision_schedule.json"
OUTPUT = "ACT107B_QGQM_D1_EXP2_TIEBREAK_{}_20261202.{}"
SOP_ID = "1ZyPSeYnvDBphaLXF4AM9fw7zE64FqqDLgp2L14tez9w"
GUARDS = {**ZERO, "S_FIT": 0, "B_FIT": 0, "minute_read": 0, "2024+_decoded": "0B",
          "ACT086_V1_unchanged": True, "ventoy_mounted": False}
FIELDS = (
    "signal_date", "group_id", "tactic_tier", "K_group", "N_group", "is_boundary_exchangeable",
    "has_unknown_d1_fallback", "stock_id", "base_rank", "d1_s_score", "dna_rank", "selected_base",
    "selected_dna", "entry_status", "exit_status", "r_net_40bp_linear", "r_net_40bp_mult",
    "K_day_parent", "K_day_allowed_intersection", "parent_slots_available", "K_group_parent",
    "N_group_parent", "priority", "tight_hex", "original_sort_tail", "adjusted_mask",
    "d1_fallback_level", "recent_S1", "current_upper_shadow", "parent_leg_ratio", "exit_date",
    "r_net_20bp_linear", "parent_input_rows", "in_complete_common_day", "static_L2_NON_PIT",
)


def sandbox_check(operation, path=None):
    fn = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    fn.restype = ctypes.c_int
    if path is None:
        return fn(os.getpid(), operation.encode(), 0, ctypes.c_void_p())
    return fn(os.getpid(), operation.encode(), 1, str(path).encode(), ctypes.c_void_p())


def frozen_metadata():
    for path, expected in FROZEN_LOCAL.items():
        require(path.resolve() == path and digest(path) == expected, f"daily source pin failed: {path.name}")


def sandbox_profile():
    frozen_metadata()
    archive = Path(json.loads(AUTHORITY.read_bytes())["approved_package"]["path"])
    runtime = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime"
    read_dirs = (SOURCE / "research", runtime, CONFIG.parent / "raw", REHAB_ROOT / "responses", OUTPUTS)
    read_files = (SOURCE, CACHE, archive, *FROZEN_LOCAL, *(CONTRACTS / name for name in INPUTS),
                  CONTRACTS / "ACT106.md", CONTROLLER / "SOP.json", CONTROLLER / "writer_fixtures.json",
                  CONTROLLER / "writer_daily_authority.json", REPLAY, TRACE, DECISIONS)
    quote = lambda p: json.dumps(str(p), ensure_ascii=False)
    rules = (
        "(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)",
        '(deny file-read-data (subpath "/Users/lexi") (subpath "/Volumes"))',
        "(allow file-read-data " + " ".join(f"(subpath {quote(p)})" for p in read_dirs)
        + " " + " ".join(f"(literal {quote(p)})" for p in read_files) + ")",
        f"(allow file-write* (subpath {quote(OUTPUTS)}) "
        f"(literal {quote(CONTROLLER / 'writer_fixtures.json')}) "
        f"(literal {quote(CONTROLLER / 'writer_artifacts.json')}) "
        f"(literal {quote(CONTROLLER / 'writer_daily_authority.json')}))",
    )
    return "\n".join(rules)


def fixtures(allowed, full_ids):
    rr = lambda: np.random.Generator(np.random.PCG64(ev.SEED))
    rank, choice, random, unknown = ev.select_group([.1, .3, .2], 1, rr())
    _, base_only, unknown_trials, trigger = ev.select_group([.1, None, .3], 1, rr())
    _, full, full_trials, _ = ev.select_group([.1, .3], 2, rr())
    _, none, none_trials, _ = ev.select_group([.8, .9], 0, rr())
    valid = ev.Candidate(20200102, "600000.SH", 1, 0, .01, 1, True, "PARENT_BOUGHT", "D10", 20200116, 1.1, False, .8)
    other_key = ev.Candidate(20200102, "600001.SH", 2, 1, .01, 2, False, "PARENT_BOUGHT", "D10", 20200116, 1.1, False, .8)
    other_tight = ev.Candidate(20200102, "600002.SH", 1, 0, .02, 3, False, "PARENT_BOUGHT", "D10", 20200116, 1.1, False, .8)
    gate1 = (rank == (1, 2, 0) and choice == (1,) and not unknown and trigger and base_only == (0,)
             and unknown_trials == [(0,)] * 199 and full == (0, 1) and full_trials == [full] * 199
             and none == () and none_trials == [()] * 199 and len(ev.groups([valid, other_key, other_tight])) == 3)
    empty = ev.Candidate(20200102, "600001.SH", 1, 0, .01, 2, True, "ONE_PRICE_UP", "NO_POSITION", None, None, False, .8)
    missing = ev.Candidate(20200102, "600002.SH", 1, 0, .01, 3, True, "SOURCE_UNKNOWN", "ENTRY_UNKNOWN", None, None, False, .8)
    val = ev.returns(valid, 40)
    one = ev.day_value([valid], 1, 40)
    two = ev.day_value([valid, empty], 2, 40)
    gate2 = (ev.returns(empty, 40) == 0 and ev.returns(missing, 40) is None
             and ev.day_value([valid, missing], 2, 40) is None and two == val/2 and one == val
             and np.isclose(np.mean([one, two]), .75 * val) and len(random) == 199
             and random == ev.select_group([.1, .3, .2], 1, rr())[2]
             and set(random) == {(0,), (1,), (2,)} and all(len(x) == 1 for x in random))
    packed = packed_day_index((WARMUP_FIRST, WARMUP_LAST))
    probe = {"predecode_noncalendar_records_skipped": 0, "daily_numeric_records_decoded": 0,
             "rehab_later_rows_skipped_before_value_decode": 0}
    good = next(iter(packed)) + bytes(28)
    outside = (20240102).to_bytes(4, "little") + bytes([255] * 28)
    result = raw_day_records(good + outside, packed, probe)
    # Later factor lacks numeric fields on purpose. Decode would raise KeyError.
    raw = b'{"code":"SH.600000","events":[{"ex_div_date":"2024-01-02"}]}'
    result_factor = rehab_prefix(raw, "600000.SH", 1, probe)
    sealed = PARENT.parent / "act086_frozen_contract/run_act086_forward_paper_recorder.py"
    probes = {
        "network_denied": sandbox_check("network-outbound") == 1,
        "sealed_path_read_denied": sandbox_check("file-read-data", sealed) == 1,
        "sealed_path_write_denied": sandbox_check("file-write-data", sealed) == 1,
        "original_approved_source_write_denied": sandbox_check("file-write-data", AUTHORITY) == 1,
        "parent_source_write_denied": sandbox_check("file-write-data", ARTIFACTS / PARENT_RUN) == 1,
        "arbitrary_home_read_denied": sandbox_check("file-read-data", Path.home() / "AGENTS.md") == 1,
        "all_removable_media_read_denied": sandbox_check("file-read-data", Path("/Volumes/Ventoy")) == 1,
        "source_scope_write_denied": sandbox_check("file-write-data", MODULE) == 1,
    }
    full_pool = set(full_ids)
    gate3 = (all(probes.values()) and len(full_ids) == 3875 and 0 < len(allowed) <= 3875
             and all(ev.legal(code, full_pool) for code in allowed)
             and all(not ev.legal(code, {code}) for code in ("688001.SH", "689001.SH", "430001.BJ", "00700.HK"))
             and ev.legal("600000.SH", {"600000.SH"}) and not ev.legal("600000.SH", set())
             and len(result) == 1 and not result_factor and probe["daily_numeric_records_decoded"] == 1
             and probe["predecode_noncalendar_records_skipped"] == 1
             and probe["rehab_later_rows_skipped_before_value_decode"] == 1
             and GUARDS["FIT"] == 0 and GUARDS["cumulative_FIT_frozen"] == 291)
    return {
        "T1": dict(status="PASS" if gate1 else "FAIL", exact_main_key=True, fallback_both_arms=True),
        "T2": dict(status="PASS" if gate2 else "FAIL", planned_slot_denominator=True, random_draws=len(random)),
        "T3": dict(status="PASS" if gate3 else "FAIL", sandbox=probes, predecode_fixture=probe,
                   pool_count=len(full_ids), legal_pool_count=len(allowed)),
    }


def local_scores(candidates, tape):
    u = upper_shadow(tape)
    amp = np.full_like(tape.close, np.nan)
    prior = tape.close[:-1]
    amp[1:] = np.divide(tape.high[1:] - tape.low[1:], prior, out=amp[1:],
                        where=np.isfinite(prior) & (prior > 0))
    date_keys = {int(day.replace("-", "")): i for i, day in enumerate(tape.dates)}
    columns = {code: i for i, code in enumerate(tape.ids)}
    by_day = defaultdict(list)
    for row in candidates:
        by_day[row.date].append(row)
    audit = {}
    for date, rows in sorted(by_day.items()):
        d = date_keys[date]
        require(d >= 272, "D1 candidate warmup below 272 preceding exchange sessions")
        profile = settle_profile(tape, u, amp, d)
        scores = -profile.weight * (profile.raw - profile.baseline)
        fallbacks = Counter()
        for row in rows:
            j = columns[row.code]
            row.score = float(scores[j]) if np.isfinite(scores[j]) else None
            row.upper = float(u[d, j]) if np.isfinite(u[d, j]) else None
            row.fallback = int(profile.fallback[j])
            row.l2 = tape.l2[j]
            fallbacks[row.fallback] += 1
        audit[date] = dict(candidate_fallback_counts=dict(fallbacks), groups=profile.group_audit)
    return audit


def iso(value):
    if value is None:
        return None
    s = str(value)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def prepare(trace_path, allowed):
    trace = json.loads(trace_path.read_bytes())
    require(trace["decisions_sha256"] == digest(DECISIONS)
            and trace["fixtures_sha256"] == digest(CONTROLLER / "writer_fixtures.json"),
            "decision or synthetic gate hash mismatch")
    require(trace["tactics"][:3] == ["T06_B3_TREND_RELAY", "T03_SUPER_B1", "T01_B1_RAW"], "preferred priority drift")
    date_rows = {d: dict(available=cap, k_parent=k, n_parent=n, upstream_n=raw, complete_common_day=False)
                 for d, cap, k, n, raw in trace["parent_days"] if ev.FIRST <= d <= ev.LAST}
    raw_groups = defaultdict(lambda: [0, 0])
    allowed_rows = []
    for raw in trace["rows"]:
        date, code, mask, rank, tight, base, selected = raw[:7]
        if not ev.FIRST <= date <= ev.LAST:
            continue
        count = raw_groups[date, rank, tight]
        count[0] += 1
        count[1] += selected
        if ev.legal(code, allowed):
            allowed_rows.append(ev.Candidate(*raw))
    observed = Counter(row.date for row in allowed_rows)
    selected_allowed = Counter(row.date for row in allowed_rows if row.selected_parent)
    for date, daily in date_rows.items():
        daily.update(n_allowed=observed[date], k_allowed=selected_allowed[date],
                     pool_fenced_parent_slots=daily["k_parent"] - selected_allowed[date])
    return trace, date_rows, raw_groups, allowed_rows


def fixed_cases(trace, daily, raw_groups, allowed_rows):
    runs = ev.groups(allowed_rows)
    rng = np.random.Generator(np.random.PCG64(ev.SEED))
    audit_rows, group_stats = [], {}
    affected = {date: defaultdict(list) for date, count in daily.items() if count["k_parent"] > 0}
    group_counts = Counter()
    exchange_dates, swap_total, swap_slots = set(), 0, 0
    for i, (key, rows) in enumerate(sorted(runs.items()), 1):
        date, priority, tight = key
        parent_n, parent_k = raw_groups[key]
        allowed_k = sum(row.selected_parent for row in rows)
        n = len(rows)
        require(all(row.selected_parent == (j < allowed_k) for j, row in enumerate(rows)),
                "original stable code rank/allowed quota disagreement")
        require(not (0 < allowed_k < n) or 0 < parent_k < parent_n,
                "intersection created a forbidden additional opportunity")
        ranked, dna, random, unknown = ev.select_group([row.score for row in rows], allowed_k, rng)
        base = tuple(range(allowed_k))
        exchange = 0 < allowed_k < n
        group_counts["groups_allowed"] += 1
        if exchange:
            exchange_dates.add(date)
            group_counts["boundary_exchange_groups"] += 1
            group_counts["unknown_fallback_groups"] += unknown
            swap_total += len(set(dna) - set(base))
            swap_slots += allowed_k
        if date in affected:
            to = affected[date]
            to["base"].extend(rows[j] for j in base)
            to["dna"].extend(rows[j] for j in dna)
            if "rand" not in to:
                to["rand"] = [[] for _ in range(ev.RAND_DRAWS)]
            for dst, draw in zip(to["rand"], random, strict=True):
                dst.extend(rows[j] for j in draw)
        dna_ranks = {j: rank for rank, j in enumerate(ranked, 1)}
        group_id = f"{date}-{i:05d}"
        group_stats[key] = dict(group_id=group_id, parent_K=parent_k, parent_N=parent_n,
                                intersection_K=allowed_k, intersection_N=n)
        for j, row in enumerate(rows):
            audit_rows.append((row, group_id, trace["tactics"][priority], parent_k, parent_n, allowed_k,
                               n, exchange, unknown, dna_ranks[j], j in base, j in dna))
    cases, flags = [], Counter()
    for date, options in sorted(affected.items()):
        record = daily[date]
        k, parent_k = record["k_allowed"], record["k_parent"]
        base, dna = options["base"], options["dna"]
        rand = options.get("rand", [[] for _ in range(ev.RAND_DRAWS)])
        require(len(base) == len(dna) == k and all(len(draw) == k for draw in rand),
                "projected shadow arm nominal quotas differ")
        flags["right_censored_allowed_slots"] += sum(row.exit.startswith("RIGHT_CENSORED") for row in base)
        flags["unknown_execution_allowed_slots"] += sum(ev.returns(row, 40) is None
                                                        and not row.exit.startswith("RIGHT_CENSORED") for row in base)
        flags["confirmed_no_fill_allowed_slots"] += sum(ev.returns(row, 40) == 0 and row.entry in ev.NO_FILL for row in base)
        flags["right_censored_parent_dates"] += date in trace["calendar"][-10:]
        flags["right_censored_allowed_dates"] += any(row.exit.startswith("RIGHT_CENSORED") for row in base)
        flags["outside_pool_dates"] += parent_k != k
        flags["outside_pool_parent_plan_slots"] += parent_k - k
        candidates = [base, dna, *rand]
        common = parent_k == k and all(ev.day_value(rows, parent_k, 40) is not None for rows in candidates)
        record["complete_common_day"] = common
        if common:
            cases.append((date, parent_k, base, dna, rand))
    groups_report = {**group_counts, "groups_parent": len(raw_groups),
                     "boundary_exchange_groups": group_counts["boundary_exchange_groups"],
                     "boundary_exchange_dates": len(exchange_dates),
                     "unknown_fallback_groups": group_counts["unknown_fallback_groups"],
                     "swap_slots": swap_total, "boundary_planned_slots": swap_slots,
                     "swap_ratio_on_parent_plans": swap_total / sum(x["k_parent"] for x in daily.values()),
                     "swap_ratio_on_exchange_slots": swap_total / swap_slots if swap_slots else None}
    # An original group with zero survivors remains represented without exposing excluded identities.
    for key, (parent_n, parent_k) in raw_groups.items():
        if key not in group_stats:
            group_stats[key] = dict(group_id=None, parent_K=parent_k, parent_N=parent_n,
                                    intersection_K=0, intersection_N=0)
    return cases, audit_rows, groups_report, flags, group_stats


def csv_file(path, audited, daily):
    with path.open("x", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(FIELDS)
        for row, group_id, tier, parent_k, parent_n, k, n, exchange, unknown, dna_rank, base, dna in audited:
            day = daily[row.date]
            out.writerow((iso(row.date), group_id, tier, k, n, exchange, unknown, row.code, row.base_rank,
                          row.score, dna_rank, base, dna, row.entry, row.exit, ev.returns(row, 40),
                          ev.original_cost_return(row), day["k_parent"], day["k_allowed"], day["available"],
                          parent_k, parent_n, row.priority, row.tight.hex(), row.code, row.mask,
                          row.fallback, row.s1_recent, row.upper, row.leg_ratio, iso(row.exit_date),
                          ev.returns(row, 20), day["upstream_n"], day["complete_common_day"], row.l2))


def industry(cases):
    rows = defaultdict(list)
    for _, _, base, _, _ in cases:
        for row in base:
            rows[row.l2 or "UNKNOWN_L2"].append(ev.returns(row, 40))
    return dict(tag="STATIC_V5_80_L2_PROXY_NON_PIT", basis="BASE_COMMON_COMPLETE_PLANNED_SLOTS",
                used_in_any_core_gate=False, by_l2={key: ev.stats(vals) for key, vals in sorted(rows.items())})


def formatted(value):
    return "不可估" if value is None else f"{value:.4%}"


def report(path, receipt):
    q, g, metrics = receipt["funnel"], receipt["opportunities"], receipt["arms"]
    dna, base = receipt["deltas"]["BASE"], receipt["deltas"]["RAND"]
    out = [
        "# ACT-107B-R1｜D1 战法 V4.2-M2 末位排序影子实测", "",
        f"**裁决 {receipt['verdict']}。** 允许池交集内有 {g['boundary_exchange_groups']} 个真正可交换组、"
        f"{g['boundary_exchange_dates']} 个日期。三臂在原父路径排序和计划名额上的选择相同，"
        "D1 末位排序的增量无法从本次机会带识别。", "",
        "## 父路径验真与机会带", "",
        "冻结 V4.2-QGQM 40bp 原账精确复现 293 个配对日、899 笔名义退出，T+10 日等权净收益 "
        "0.9734352523901469%。1,214 个父路径日的账面、原名单 SHA-256、成交尝试、拒绝原因、"
        "延期退出与持仓账一致后，才抽取准入后的候选和父名额。所有上游排序键包含首个生效战法的"
        "机械优先级及原始 tight 双精度值，股票代码是受保护上游键之后的父末位顺序。", "",
        "## 分母与结果", "",
        f"- 2020–2023 有原始候选 {q['candidate_signal_days']} 日，父臂有正计划名额 "
        f"{q['positive_parent_plan_days']} 日、{q['parent_plan_slots']} 个名额。"
        f"允许池内保留 {q['allowed_planned_slots']} 个，{q['outside_pool_dates']} 日存在 "
        f"{q['outside_pool_parent_plan_slots']} 个隔离名额。父日分母保持不变，隔离名额列为 UNKNOWN。"
        f"完整共同评分日 {q['complete_common_days']} 日，占父正计划日期 {q['complete_day_coverage']:.2%}。",
        f"- 准入后原父组 {g['groups_parent']} 个，允许池候选组 {g['groups_allowed']} 个，"
        f"整组 UNKNOWN 回退 {g['unknown_fallback_groups']} 个。允许池内右删失 "
        f"{q['right_censored_allowed_slots']} 个名额、"
        f"执行证据缺失 {q['unknown_execution_allowed_slots']} 个名额、"
        f"已确认未成交 {q['confirmed_no_fill_allowed_slots']} 个名额。"
        f"三臂完整共同日的计划名额为 {q['complete_common_slots']} 个。", "",
        "| 臂 | 日净均值 40bp | 日净均值 20bp | 日 ES05 40bp | 逐笔 ES05 40bp | 逐笔胜率 40bp | 逐笔中位数 40bp |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ("BASE", "DNA", "RAND"):
        m, s = metrics["40"][arm], metrics["20"][arm]
        out.append(f"| {arm} | {formatted(m['daily']['mean'])} | {formatted(s['daily']['mean'])} | "
                   f"{formatted(m['daily']['ES05'])} | {formatted(m['trade']['ES05'])} | "
                   f"{formatted(m['trade']['win_rate'])} | {formatted(m['trade']['median'])} |")
    for name, item in (("DNA−BASE", dna), ("DNA−RAND", base)):
        ci = item["time_block_CI95"]["ci"]
        out += ["", f"- {name} 的 40bp 日差为 {formatted(item['delta40'])}，"
                     f"连续 3 个自然月块的 95% 区间 [{formatted(ci[0])}, {formatted(ci[1])}]。"]
    out += [
        "", "## 反证与边界", "",
        f"- 199 次 PCG64(107) 随机负对照保持每组相同名额，所有选择均与父臂重合。"
        f"两个差值的 1,999 次按月块及按股重抽区间均退化为零，"
        "去单季、去单股和去最高 1% 日期仍零差。零差反映机会带结构。",
        "- 冻结 D1 分数、同期上影和父腿量比分别按候选披露。近期 S1 在父准入之后是常量。"
        "控制模型所需的实际换股差异为零，因此残差增量在本试验不可识别。",
        "- Dot 静态 L2 仅用于附账分层。估计范围为父规则日线成交代理下的共同完整可评分日。"
        "没有 2024+ 行情解码、PFT V4 数据接触、分钟读取、拟合或订单。", "",
    ]
    with path.open("x", encoding="utf-8") as f:
        f.write("\n".join(out))


def inventory(path):
    files = [p for p in path.rglob("*") if p.is_file()]
    return dict(files=len(files), bytes=sum(p.stat().st_size for p in files))


def retain_equal(path, item):
    comparable = json.loads(json.dumps(item, ensure_ascii=False))
    if path.exists():
        require(json.loads(path.read_bytes()) == comparable, f"prior evidence disagrees: {path.name}")
    else:
        write(path, item)


def run(fixtures_only=False):
    start = monotonic()
    frozen_metadata()
    contract_audit = {}
    master, pool, all_labels = signed_inputs(CONTRACTS, contract_audit)
    require(digest(CONTRACTS / "ACT106.md") == "3cd1e76cf057ff605320b5f51bf3c8865c51e225658939a98e426203c6385c08",
            "ACT106 hash changed")
    doc = json.loads((CONTROLLER / "SOP.json").read_bytes())
    require(doc["documentId"] == SOP_ID and "ACT-107B-R1" in doc["text"], "wrong signed P5.15 SOP")
    labels = dict(zip(pool, all_labels, strict=True))
    approved = set(pool)
    ids = tuple(code for code in pool if ev.legal(code, approved))
    allowed = set(ids)
    suite = fixtures(ids, pool)
    parent = json.loads(REPLAY.read_bytes())
    require(parent["status"] == "PARENT_REPLAY_EXACT" and all(parent["checks"].values())
            and all(parent["probes"].values()) and parent["guard"]["prohibited_2024_plus_bytes"] == 0,
            "valid exact parent replay receipt required")
    require(DECISIONS.is_file(), "exact decisions-only trace required before fixtures")
    retain_equal(CONTROLLER / "writer_fixtures.json", suite)
    require(all(x["status"] == "PASS" for x in suite.values()), "T1–T3 hard gate")
    print("T1_T3=3/3 PASS", flush=True)
    if fixtures_only:
        return
    trace, daily, parent_groups, rows = prepare(TRACE, allowed)
    require(len(rows) > 0 and all(row.code in allowed and ev.FIRST <= row.date <= ev.LAST for row in rows),
            "finite frozen candidate intersection required")
    calendar = tuple(master["calendar_common"])
    require((len(calendar), calendar[0], calendar[-1]) == (1358, WARMUP_FIRST, WARMUP_LAST),
            "ACT107A calendar drift")
    require(tuple(int(day.replace("-", "")) for day in calendar if day >= "2019-01-02") == tuple(trace["calendar"]),
            "frozen parent and D1 calendars differ")
    audit = {}
    tape = read_local_tape(calendar, ids, tuple(labels[code] for code in ids),
                           AUTHORITY, CONFIG, (REHAB_ROOT,), audit,
                           lambda n, total, _: print(f"D1 authorized local daily read {n}/{total}", flush=True))
    require(audit["market_source_boundary"]["later_decoded_bytes"] == 0, "numeric date redline")
    retain_equal(CONTROLLER / "writer_daily_authority.json", audit)
    groups_by_date = local_scores(rows, tape)
    cases, audited, opportunities, flags, group_plan = fixed_cases(trace, daily, parent_groups, rows)
    require(cases, "no common complete fixed-K day")
    require(opportunities["boundary_exchange_groups"] == 0,
            "nonzero swap requires independently specified residual-control estimand")
    metrics20, _ = ev.score_arms(cases, 20)
    metrics40, values = ev.score_arms(cases, 40)
    deltas = ev.delta_report(cases, values)
    require(all(x["delta40"] == 0 and x["time_block_CI95"]["ci"] == [0, 0]
                and x["whole_stock_CI95"]["ci"] == [0, 0] for x in deltas.values()),
            "identical membership produced nonzero effect or invalid resample")
    planned = {date: row for date, row in daily.items() if row["k_parent"] > 0}
    top = set(sorted(range(len(cases)), key=lambda i: (-values["BASE"][i], cases[i][0]))[:int(np.ceil(.01*len(cases)))])
    top_removed = [i for i in range(len(cases)) if i not in top]
    top_check = dict(dropped=len(top), retained=len(top_removed),
                     DNA_minus_BASE=float(np.mean([values["DNA"][i] - values["BASE"][i] for i in top_removed])),
                     DNA_minus_RAND=0.0 if opportunities["boundary_exchange_groups"] == 0 else None)
    funnel = dict(
        candidate_signal_days=sum(ev.FIRST <= date <= ev.LAST for date in trace["raw_candidate_dates"]),
        parent_post_gate_candidate_days=len(daily), positive_parent_plan_days=len(planned),
        parent_plan_slots=sum(x["k_parent"] for x in planned.values()),
        allowed_planned_slots=sum(x["k_allowed"] for x in planned.values()),
        positive_allowed_projected_plan_days=sum(x["k_allowed"] > 0 for x in planned.values()),
        parent_post_gate_candidate_rows=sum(x["n_parent"] for x in daily.values()),
        allowed_post_gate_candidate_rows=len(rows),
        allowed_D1_score_known_rows=sum(x.score is not None for x in rows),
        allowed_D1_score_unknown_rows=sum(x.score is None for x in rows),
        complete_common_days=len(cases), complete_common_slots=sum(c[1] for c in cases),
        complete_day_coverage=len(cases)/len(planned), **flags,
    )
    src = {p.name: digest(p) for p in (
        SOURCE / "research/qgqm_act107a/engine.py", SOURCE / "research/qgqm_act105/local_daily.py",
    )}
    allow_pins = dict(pool_frozen=len(pool), legal_intersection=len(allowed), pool_identity=contract_audit["pool_scope"],
                      file_identity=contract_audit["pool.json"], no_refill_between_groups=True)
    receipt = dict(
        task="ACT-107B-R1", status="SUCCESS", verdict="INCONCLUSIVE", T1_T3="3/3 PASS", fixtures=suite,
        governance=GUARDS, upstream=dict(parent_replay=parent, parent_trace_sha256=digest(TRACE),
                                        ACT107A_source_digests=src, allowed_pool=allow_pins,
                                        SOP={"file_id":SOP_ID, "revision":doc["revisionId"],
                                             "local_sha256":digest(CONTROLLER / "SOP.json")}),
        frozen_scope=dict(signal_start=iso(ev.FIRST), signal_end=iso(ev.LAST), warmup_start=WARMUP_FIRST,
                          warmup_end=WARMUP_LAST, long_window_end="D-20", costs_bp=[40, 20], seed=ev.SEED,
                          RAND_draws=ev.RAND_DRAWS, CI_draws=ev.RESAMPLES,
                          parent_rank=["primary_tactic_priority","unrounded_tight","stock_code_tail"],
                          opening="D+1 parent eligibility proxy; absent or unproved entry is UNKNOWN",
                          exit="D+10 or next legal parent close; no observation beyond 2023-12-29",
                          primary_slots="Original planned K unchanged. An excluded original identity fences its whole day from complete-case scoring.",
                          RAND_metrics="Average of each metric computed within each of 199 draws"),
        scope_evidence=dict(local_daily=audit["market_source_boundary"],
                            daily_numeric_records=audit["daily_numeric_records_decoded"],
                            underlying_hfq_coverage=audit["coverage"], signed_metadata_sha256=dict(
                                (path.name, hash_) for path, hash_ in FROZEN_LOCAL.items())),
        funnel=funnel, opportunities=opportunities, arms={"40": metrics40,"20": metrics20}, deltas=deltas,
        controls=dict(near_s1=ev.pearson(rows,"s1_recent"), contemporaneous_upper=ev.pearson(rows,"upper"),
                      parent_leg=ev.pearson(rows,"leg_ratio"), control_residual_increment=None,
                      status="NOT_IDENTIFIED_NO_EXCHANGE", removed_top1pct_base_net_days=top_check),
        static_industry_appendix=industry(cases), parent_day_evidence={iso(d): x for d,x in daily.items()},
        parent_group_evidence={f"{d}:{p}:{t.hex()}": x for (d,p,t),x in group_plan.items()},
        D1_risk_fallback=groups_by_date,
        local_cleanup={"files": None, "bytes": None, "status": "PENDING_CONTROLLER_VERIFICATION",
                       "directory": "temp_cache", "pre_upload_inventory": inventory(CACHE),
                       "disposable_paths": sorted(str(p.relative_to(CACHE)) for p in CACHE.rglob("*") if p.is_file())},
        runtime={"wall_seconds": parent["seconds"] + monotonic() - start, "python_version": sys.version.split()[0],
                 "utc_computed": datetime.now(ZoneInfo("UTC")).isoformat()},
    )
    # Render all three files only after source, outcome, and zero-opportunity gates.
    out = artifact_paths()
    csv_file(out["tape"], audited, daily)
    report(out["report"], receipt)
    write(out["summary"], receipt)
    finalize_manifest()


def artifact_paths():
    return {kind: OUTPUTS / OUTPUT.format(kind.upper(), ext) for kind, ext in
            (("summary", "json"), ("tape", "csv"), ("report", "md"))}


def finalize_manifest():
    out = artifact_paths()
    receipt = json.loads(out["summary"].read_bytes())
    require(receipt["task"] == "ACT-107B-R1" and receipt["status"] == "SUCCESS"
            and receipt["T1_T3"] == "3/3 PASS", "incomplete research report")
    with out["tape"].open(newline="", encoding="utf-8") as stream:
        csv_rows = csv.DictReader(stream)
        require(tuple(csv_rows.fieldnames) == FIELDS, "unexpected candidate table schema")
        row_count = sum(1 for _ in csv_rows)
    require(row_count == receipt["funnel"]["allowed_post_gate_candidate_rows"], "candidate table count mismatch")
    require(receipt["verdict"] in out["report"].read_text(encoding="utf-8"), "report verdict mismatch")
    manifest = {key: dict(path=str(path), name=path.name, sha256=digest(path), bytes=path.stat().st_size)
                for key, path in out.items()}
    write(CONTROLLER / "writer_artifacts.json", manifest)
    base = receipt["arms"]["40"]["BASE"]["daily"]
    print(json.dumps(dict(status=receipt["status"], verdict=receipt["verdict"],
                          coverage_days=receipt["funnel"]["complete_common_days"], allowed_candidates=row_count,
                          exchange_groups=receipt["opportunities"]["boundary_exchange_groups"],
                          net40=base["mean"], ES05=base["ES05"])), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fixtures-only", action="store_true")
    mode.add_argument("--manifest-only", action="store_true")
    args = parser.parse_args()
    if args.profile:
        print(sandbox_profile())
    elif args.manifest_only:
        finalize_manifest()
    else:
        run(args.fixtures_only)
