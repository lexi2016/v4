"""ACT-133's offline bounded canary, freeze, and one-shot blind evaluation."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from time import monotonic

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

import execution
import metrics
import signals
from prior_bounded import (
    BASE, BREADTH, CUTOFF, DISPATCH, ORIGINAL, OUTPUT, PINS, POOL, ROOT, ROUTING, STAGE0,
    TASK, V15, WARM, WORK, check_pin, digest, file_stat, save_json,
)

FLAGS = {"RESEARCH_ONLY": True, "FIT": 0, "orders_sent": False, "production_allowed": False,
         "buy_gate_updated": False, "untouched_holdout_attestation": False,
         "port_8873_requests": 0, "port_18874_requests": 0}
BINDING = TASK / "controller/FORMULA_AND_INDUSTRY_BINDING.json"
BINDING_SHA = "8889ceace6b30ec85fd39b5bdbf86c09d2e2a5b4e516ebade4ef597bc35130da"
STAGE0_SHA = "8910af49f9b38f177fcb442625ad8282084cabe0b765e648aac976a414143dd5"
FIRST_TEN = WORK / "ACT133_FIRST_10_SESSIONS_SCORES.parquet"
CANARY = WORK / "ACT133_STAGE1_CANARY.json"
FREEZE = WORK / "ACT133_STAGE1_FREEZE_RECEIPT.json"
SEAL = WORK / "ACT133_STAGE1_FROZEN_DICTIONARY.sha256"
STARTED = WORK / "ACT133_STAGE2_STARTED.json"
DONE = WORK / "ACT133_STAGE2_RECEIPT.json"
DICT = OUTPUT / "TC_V2_1_GOLD_BRICK_YELLOW_FROZEN_DICT_20261207.json"
SCORES = OUTPUT / "TC_V2_1_GOLD_BRICK_YELLOW_PROP_QFQ_DAILY_SCORES_2006_2026.parquet"
SUMMARY = OUTPUT / "ACT133_TC_V2_1_SUMMARY_2006_2026.csv"
CURVES = OUTPUT / "ACT133_TC_V2_1_5SLOT_CURVES_2006_2026.csv"
REPORT = OUTPUT / "ACT133_TC_V2_1_REPORT_20261207.md"
HASHES = OUTPUT / "ACT133_LOCAL_DELIVERABLE_HASH_RECEIPT.json"
CODE = ("act133.py", "signals.py", "execution.py", "metrics.py", "prior_bounded.py",
        "referee.py", "ohlcv_proxy.py", "run_isolated.sh")
IDENTITY_FIELDS = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
RULE = {
    "model_tag": signals.MODEL, "priority_windows": metrics.PRIMARY_WINDOWS, "main_horizons": metrics.PRIMARY_H,
    "strict_min_net_40bp": 15, "strict_min_net_60bp": 0, "paired_excess_must_be_positive": True,
    "paired_significance": {"confidence_familywise": .95, "one_sided_lower_quantile": metrics.TAIL,
                            "pairing": "signal date; usable seat EW against usable same-day exact pool EW",
                            "method": "circular block bootstrap of signal calendar with missing pairs retained",
                            "block_sessions": metrics.BLOCK_LENGTH, "replications": metrics.BOOTSTRAP_COUNT,
                            "seed": 133, "min_pair_days": 80, "family_size": 4,
                            "note": "Both sides pay identical cost, so paired net excess equals paired gross excess."},
    "horizons": execution.HORIZONS, "fees_bp": execution.COSTS, "max_seats": 5,
    "universe": "signed common pool, retrospective latest-name/ST qualification, no historical PIT claim",
    "feature_clock": "TDX per-security preceding observed valid volume/OHLC bars; do not synthesize missing observations",
    "warmup": {"min_observed_bars": 114, "warmup_pin": PINS[WARM][1],
               "white_init": "first close", "brick_sma_init": "first finite x after complete HHV/LLV4"},
    "white": "EMA(EMA(C,10),10)", "yellow": "(MA(C,14)+MA(C,28)+MA(C,57)+MA(C,114))/4",
    "brick_formula_source": "STD_TDX_BRICK_4_6",
    "brick": {
        "VAR1A": "(HHV(H,4)-C)/max(HHV(H,4)-LLV(L,4),1e-8)*100-90",
        "VAR2A": "SMA(VAR1A,4,1)+100", "VAR3A": "(C-LLV(L,4))/max(HHV(H,4)-LLV(L,4),1e-8)*100",
        "VAR4A": "SMA(VAR3A,6,1)", "VAR5A": "SMA(VAR4A,6,1)+100",
        "VAR6A": "VAR5A-VAR2A", "BRICK": "max(VAR6A-4,0)",
        "SMA": "(X[t]+(N-1)*Y[t-1])/N",
        "red": "BRICK[t]-BRICK[t-1]>0", "green": "BRICK[t-1]-BRICK[t]>0",
    },
    "T1_gate": {
        "trend": "WHITE>=YELLOW and YELLOW>=REF(YELLOW,5)",
        "retest": "0.94*YELLOW<=LLV(L,5)<=1.03*YELLOW and C>=0.995*YELLOW",
        "prior_pullback": "REF(C,1)<=0.97*REF(HHV(H,10),1) and C/REF(C,20)-1<0.40",
        "brick_reversal": "prior brick green and >=1 green among D-1..D-3; current red and red height>=2/3 prior green height",
        "up": "C>O and C/REF(C,1)-1>=0.015",
        "veto": "(H-max(O,C))/max(H-L,1e-8)<=0.35 and O/REF(C,1)-1<=0.04 and H>L",
        "elasticity": "MA((H-L)/REF(C,1),20)>=0.03 and positive valid quote/volume",
    },
    "ranking": {
        "weights": [0.4, 0.3, 0.3],
        "inputs": ["red_height/max(prior_green_height,1e-6)", "-abs(LLV(L,5)/YELLOW-1)",
                   "V/max(REF(MA(V,5),1),1e-8)"],
        "percentile": "average rank / number of finite T1 rows; exact rational score comparison",
        "tie": "ascending ts_code", "rank_in_pool": "1-based T1 rank; null for non-T1",
        "unselected": "no substitution/no forced fill",
    },
    "industry": "SW_L1_FIELD_ABSENT_DEGRADED",
    "execution": {
        "board": "pinned PK10 code mapping and ChiNext 2020-08-24 reform",
        "tickets": "raw one-price at stable-factor previous-close nominal board band rounded half-up to cents; 4.8% screens ambiguous flat bars",
        "unknown": "absent/invalid quote (DATA_MISSING); ambiguous one-price or an ordinary open at a calculable adverse band (UNKNOWN_TICKET)",
        "suspension": "delay/deny only with verified suspension; signed panel has no such historical label; absent/invalid/zero-volume bars are missing",
        "schedule": "signal at D close; entry D+1 open; initial exit D+1+H open; delay through proven down-limit/suspension only",
        "fills": "OHLCV-based proxy, not exchange or broker execution evidence",
        "return": "adjusted exit open / adjusted entry open - 1 - float(round-trip bps)/10000",
        "hit": "positive net / (complete open-to-open fills + verified D+1 blocks)",
    },
    "cash_path": {
        "tracks": ["ALL_WEATHER", "R1_ONLY", "NO_R5"],
        "mechanics": "H equal revolving sleeves with five rank slots each; d mod H sleeve, fixed selected ranks, exits settle before open entry",
        "sizing": "prior post-settlement sleeve wealth divided by five; cash-limited by free slots",
        "missing": "unknown entry is skipped and path flagged; unknown exit ties principal at cost and path flagged; end-censored entries and open trades separate",
        "delays": "unsettled rank slots remain unavailable until settled; known D+1 blocked tickets leave their allocation in cash",
    },
}


def read_json(path):
    return json.loads(path.read_bytes())


def source_sha():
    return {name: digest(WORK / name) for name in CODE}


def utc():
    return datetime.now(timezone.utc).isoformat()


def capture(path):
    return {"bytes": path.stat().st_size, "sha256": digest(path)}


def check_authority():
    if digest(STAGE0) != STAGE0_SHA or digest(BINDING) != BINDING_SHA:
        raise RuntimeError("Controller authority changed")
    check_pin(DISPATCH)
    authorized = read_json(STAGE0)
    binding = read_json(BINDING)
    if authorized["status"] != "PASS" or authorized["dispatch_sha256"] != PINS[DISPATCH][1]:
        raise RuntimeError("Stage0 has not approved the exact dispatch")
    by_path = {row["path"]: row for row in authorized["files"]}
    for p in (BASE, POOL, V15):
        row = by_path[str(p)]
        if (row["bytes"], row["sha256"]) != PINS[p] or row["sha256"] != row["expected_sha256"]:
            raise RuntimeError(f"Authority has different pinned input: {p.name}")
        if [row["identity"][key] for key in IDENTITY_FIELDS] != file_stat(p):
            raise RuntimeError(f"Pinned source changed after Stage0 opaque digest: {p.name}")
    if (binding["brick_formula_source"] != RULE["brick_formula_source"]
            or binding["industry"]["mode"] != RULE["industry"]
            or binding["formula_scan"]["unique_matching_local_user_verbatim"]):
        raise RuntimeError("Expected brick/industry ruling was not authorized")
    white_yellow = binding["dual_line_source"]
    if digest(Path(white_yellow["path"])) != white_yellow["sha256"]:
        raise RuntimeError("User dual line source changed")
    return binding


def isolation(phase):
    if os.environ.get("ACT133_ISOLATION_PHASE") != phase:
        raise RuntimeError("Run through the frozen network-denied entrypoint")
    blocked = []

    def guard(event, args):
        if event.startswith("socket."):
            blocked.append(event)
            raise RuntimeError("ACT-133 cannot access any network")
        if event == "subprocess.Popen":
            raise RuntimeError("ACT-133 cannot launch an unguarded child")

    sys.addaudithook(guard)
    return blocked


def verify_dev(proof, phase):
    if set(proof) != {p.name for p in (BASE, POOL, WARM)}:
        raise RuntimeError("Unexpected Stage 1 sources")
    expected_rows = {BASE: 8_929_147, POOL: 8_349_221, WARM: 69_030}
    for p in (BASE, POOL, WARM):
        item = proof[p.name]
        if (item["post_2021_rows_read"] or item["payload_read_blocked_violations"]
                or item["decoded_max"] > CUTOFF.isoformat() or not item["payload_reads"]
                or item["metadata_footer"][1] != item["file_identity"]["before"][2]):
            raise RuntimeError(f"Reader violated physical boundary for {p.name}")
        spans = item["admitted_payload_byte_spans"]
        for lo, hi, _ in item["payload_reads"]:
            if not any(begin <= lo <= hi <= end for begin, end in spans):
                raise RuntimeError("Decoded payload span was not admitted")
        if phase == "stage1" and not (item["decoded_rows"] == expected_rows[p] ==
                                      sum(g["rows"] for g in item["allowed_groups"])):
            raise RuntimeError(f"Full Stage 1 did not decode all admitted rows of {p.name}")
        if phase == "canary" and p != WARM and len(item["allowed_groups"]) != 1:
            raise RuntimeError("Canary admitted more than one 2006 row group")
    return 0


def fixture_curves():
    from execution import Outcome, OPEN, BLOCK, MISSING, NOT_MATURED

    n = 9
    sessions = pd.date_range("2005-01-01", periods=n)
    empty = Outcome(np.array([], dtype=int), np.array([], dtype=int), np.array([], dtype=int),
                    np.array([], dtype=int), np.array([], dtype=float))
    ledgers = [empty for _ in sessions]
    ledgers[0] = Outcome(np.full(5, OPEN), np.full(5, OPEN), np.full(5, 3),
                         np.full(5, 2), np.full(5, .02))
    nav, cash, tied, stats = metrics.curve(sessions, ledgers, 2, 60, np.ones(n, dtype=bool))
    expected = 1 + ((5 * .02 - 60 * 5 / 10000) / 5) / 2
    assert abs(nav[-1] - expected) < 1e-14 and cash[-1] == nav[-1] and not tied.any()
    assert stats["settled_trades"] == 5 and stats["status"] == "FULLY_SETTLED_PROXY"
    outlet = ledgers[0]
    ledgers[0] = Outcome(np.array([BLOCK, OPEN, OPEN, OPEN, OPEN]),
                         np.array([BLOCK, OPEN, MISSING, OPEN, NOT_MATURED]),
                         np.array([9, 4, 3, 3, 9]), np.array([-1, 3, -1, 2, -1]),
                         np.array([np.nan, .02, np.nan, .02, np.nan]))
    ledgers[2] = Outcome(outlet.entry, outlet.status, np.full(5, 5), outlet.holding, outlet.gross)
    nav, cash, tied, stats = metrics.curve(sessions, ledgers, 2, 40, np.ones(n, dtype=bool))
    assert abs(cash[1] - .6) < 1e-14 and nav[1] == 1
    assert stats["entry_known_unfillable"] == 1 and stats["blocked_slot_reuse"] == 3
    assert stats["unresolved_exit_quote_gaps"] == 1 and stats["unmatured_open_trades"] == 1
    assert stats["settled_trades"] == 4 and stats["delayed_settled_trades"] == 1
    assert np.all(tied[:3] == 0) and np.allclose(tied[3:], .1, rtol=0, atol=1e-14)
    assert stats["status"] == "OBSERVABLE_PARTIAL_DATA_GAPS" and stats["terminal_nav"] is None
    return {"five_slot_cases": 2, "zero_overflow": True, "delay_and_missing_slots_tested": True}


def selftest():
    rng = np.random.default_rng(133)
    c = 10 * np.exp(np.cumsum(rng.normal(.0005, .025, 230)))
    o = c / np.exp(rng.normal(.0005, .015, len(c)))
    h = np.maximum(c, o) * (1 + rng.uniform(0, .055, len(c)))
    low = np.minimum(c, o) / (1 + rng.uniform(0, .035, len(c)))
    quotes = np.column_stack((o, h, low, c, rng.uniform(1000, 10000, len(c))))
    full_flag, full_feat = signals.rolling_features(quotes)

    np.testing.assert_array_equal(np.flatnonzero(full_flag), [145])
    np.testing.assert_allclose(full_feat[145], [3.51823241812755, -0.00874360198648927, 1.48765968068958],
                               atol=1e-10, rtol=0)
    axis = pd.date_range("2000-01-01", periods=len(quotes))
    dates = np.array([145, 146])
    codes = pd.Index([f"{i:06d}.SZ" for i in range(7)])
    flat = np.tile([10., 10., 10., 10., 1000.], (len(quotes), 1))
    cube = np.concatenate((np.repeat(quotes[None], 6, axis=0), flat[None]), axis=0)
    pool_dates = np.repeat(dates, len(codes))
    pool_codes = np.tile(np.arange(len(codes))[::-1], len(dates))
    offsets = np.r_[0, np.bincount(pool_dates, minlength=len(axis)).cumsum()]
    synthetic = signals.Market(axis, axis[dates], codes, cube, pool_dates, pool_codes, dates, offsets)
    picks, counts = signals.score(synthetic)
    assert len(picks[1]) == 0 and counts["candidate_t1"] == 6 and counts["selected_seats"] == 5
    np.testing.assert_array_equal(picks[0], np.arange(5))
    sparse = pd.DataFrame([{"model": "V2.1", "window": win, "horizon": h, "round_trip_bps": fee,
                            "net_mean_bp": None, "paired_excess_vs_ew_bp": None, "paired_familywise_lower_bp": None}
                           for win in metrics.PRIMARY_WINDOWS for h in metrics.PRIMARY_H for fee in (40, 60)])
    assert all(not row["economic_pass"] for row in metrics.gates(sparse))

    for end in (114, 119, 150, 229):
        flag, feat = signals.rolling_features(quotes[:end])
        np.testing.assert_array_equal(flag, full_flag[:end])
        np.testing.assert_allclose(feat, full_feat[:end], rtol=0, atol=0, equal_nan=True)

    estimate1 = estimate4 = estimate5 = None
    brick = [np.nan] * 3
    for i in range(3, len(quotes)):
        hi, lo = max(h[i-3:i+1]), min(low[i-3:i+1])
        width = max(hi-lo, 1e-8)
        x = (hi-c[i])/width*100-90
        y = (c[i]-lo)/width*100
        estimate1 = x if estimate1 is None else (x+3*estimate1)/4
        estimate4 = y if estimate4 is None else (y+5*estimate4)/6
        estimate5 = estimate4 if estimate5 is None else (estimate4+5*estimate5)/6
        brick.append(max(estimate5-estimate1-4, 0))
    red = np.diff(brick, prepend=np.nan)
    green = -np.r_[np.nan, red[:-1]]
    np.testing.assert_allclose(full_feat[:, 0], red / np.maximum(green, 1e-6), atol=1e-6, rtol=1e-10)
    return {**execution.reference_cases(), **fixture_curves(), "causal_prefix_cases": 4,
            "brick_scalar_cases": len(brick) - 3, "positive_t1_with_tie_cases": 6,
            "sparse_gate_cases": 4}


def stage1(phase, attempts):
    t = monotonic()
    started = utc()
    binding = check_authority()
    check_pin(WARM)
    test = selftest()
    proof = {}
    market = signals.load(phase, proof)
    _, counted = signals.score(market, FIRST_TEN if phase == "canary" else None)
    verify_dev(proof, phase)
    if attempts or counted["structural_violations"]:
        raise RuntimeError("Stage 1 marker cannot be issued after an isolation/structure violation")
    rec = {"status": "PASS", "phase": phase, "started_utc": started, "finished_utc": utc(),
           "wall_seconds": monotonic()-t, "pid": os.getpid(), "sha256_source": source_sha(),
           "stage0_sha256": STAGE0_SHA, "formula_and_industry_sha256": BINDING_SHA,
           "sandbox_profile_sha256": digest(WORK / f"{phase}.sb"),
           "post_2021_rows_read": 0, "result": counted, "tests": test,
           "network_attempts": attempts, "physical_reads": proof, **FLAGS}
    if phase == "canary":
        rec["first_ten_scores"] = capture(FIRST_TEN)
        save_json(CANARY, rec)
        print(f"CANARY PASS {counted}", flush=True)
        return
    canary = read_json(CANARY)
    if (canary["status"] != "PASS" or canary["pid"] == os.getpid() or canary["post_2021_rows_read"]
            or canary["sha256_source"] != rec["sha256_source"] or canary["first_ten_scores"] != capture(FIRST_TEN)):
        raise RuntimeError("Same-code, separate first-ten-session bounded canary missing")
    if any(p.exists() for p in (DICT, FREEZE, SEAL, STARTED)):
        raise RuntimeError("A prior freeze or execution already exists")
    rec["canary_sha256"] = digest(CANARY)
    rec["canary_result"] = canary["result"]
    frozen = {**RULE, **FLAGS, "stage1": rec, "formula_authority": binding["brick_formula_authority"],
              "white_yellow_authority": binding["dual_line_source"], "industry_evidence": binding["industry"],
              "input_pins": {p.name: dict(zip(("bytes", "sha256"), PINS[p], strict=True)) for
                             p in (BASE, POOL, V15, WARM, BREADTH, ROUTING, DISPATCH)},
              "parquet_metadata_note": "pread 8-byte trailer and exactly the declared footer; future dates from group bounds only; disjoint excluded payload chunks",
              "PIT_certified": False, "sweep_count": 0}
    save_json(DICT, frozen)
    dict_sha = digest(DICT)
    save_json(FREEZE, {**rec, "dictionary_sha256": dict_sha, "dictionary_name": DICT.name})
    with SEAL.open("x") as f:
        f.write(dict_sha + "\n")
        f.flush()
        os.fsync(f.fileno())
    print(f"STAGE1 PASS {counted} {dict_sha}", flush=True)


def cell(value, precision=2):
    if value is None or (isinstance(value, (float, np.floating)) and not np.isfinite(value)):
        return "CANNOT_CONFIRM"
    return f"{value:.{precision}f}" if isinstance(value, (float, np.floating)) else str(value)


def report(summary, curve_stats, checks, timings, comparator, verdict, freeze):
    main = summary.loc[(summary.window.isin(metrics.PRIMARY_WINDOWS))
                       & (summary.horizon.isin(metrics.PRIMARY_H))
                       & (summary.round_trip_bps.isin((40, 60)))]
    text = [
        "# ACT-133｜战法分类 V2.1 金砖黄线反转 20 年同池对照",
        "",
        f"经济裁决 **{verdict}**。{checks['sessions']:,} 个交易日，{checks['rows']:,} 条固定共同池键，单次盲跑，零拟合。",
        "",
        "| 窗口 | H | 40 bp 净均值（bp） | 60 bp 净均值（bp） | 配对超额（bp） | 单侧同时下界（bp） | 门槛 |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for row in metrics.gates(summary):
        text.append("| " + " | ".join(cell(row[k]) for k in
                    ("window", "horizon", "net40_bp", "net60_bp", "paired_excess_bp", "lower_bp"))
                    + f" | {'PASS' if row['economic_pass'] else 'FAIL'} |")
    text += [
        "",
        "H4/H5 在两个主判窗同时要求 40 bp 后净均值严格超过 +15 bp，60 bp 后严格为正，且同日配对净超额的单侧同时下界严格为正。",
        "同日配对使用候选和同池等权各自有完整开盘成交代理的席位。两侧扣相同费用，配对差不随费率变化。对四项主判比较控制 5% 家族错误率，使用 40 日循环块、4,999 次重采样、1.25% 分位下界及至少 80 个配对日。",
        "",
        "## 同池比较",
        "",
        "| 窗口 | 模型 | H | 费用（bp） | 信号日 | 有完整收益席位 | 净均值（bp） | 配对超额（bp） | 实际平均持有日 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in main.to_dict("records"):
        text.append("| " + " | ".join(cell(row[k]) for k in
                    ("window", "model", "horizon", "round_trip_bps", "signal_days", "filled_seats",
                     "net_mean_bp", "paired_excess_vs_ew_bp", "avg_hold_days")) + " |")
    text += [
        "",
        f"V1.5 使用封存 `selected_rank` 逐日 1–5 席，原先占席的分层原样保留。逐行对齐 {comparator['comparator_match_rows']:,} 条共同池键，封存席位 {comparator['v1_5_frozen_selected_seats']:,}。候选仅从当日 T1 取 0–5 席。",
        "V2.1 和 V1.5 收益分布按完结席位统计，共同池对照先在日内等权，再对日收益分布统计。命中率纳入 D+1 已知被阻断的席位作为未命中，缺失和未知单列。到期退出顺延只计入真实观测的退出价代理，持有日按开盘至开盘的交易日序号差。",
        "",
        "## 五槽资金路径",
        "",
        "CSV 保存每个持有期、各费率与三种状态路由的逐日净值。H 个等权资金组按信号日序号轮转，每组五个固定排名槽，D+1 开盘以组权益五分之一为上限入场。先处理当日开盘结算，再从该组可用现金入场。顺延占用该排名槽，缺价退出以成本价显示占款。路径数值基于结算价和未结算成本价。",
        "",
        "| 路由 | H | 费用（bp） | 路径状态 | 可见期末净值 | 完整结算 | 入口缺价/未知 | 出口缺价/未知 | 期末未结算/未到入口 | 占槽无法复用 | 顺延完成 |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in curve_stats:
        row = {**row, "tail": row["unmatured_open_trades"] + row["unmatured_d1_seats"]}
        text.append("| " + " | ".join(cell(row[k], 6) for k in
                    ("track", "horizon", "round_trip_bps", "status", "observable_terminal_nav",
                     "settled_trades", "entry_quote_gaps", "unresolved_exit_quote_gaps",
                     "tail", "blocked_slot_reuse", "delayed_settled_trades")) + " |")
    text += [
        "",
        "## 输入、执行和复核边界",
        "",
        "金砖绑定冻结派工 §3.2 的 `STD_TDX_BRICK_4_6`，白黄线公式来自 `ACTIVE_MA_USER_20261021.txt`。逐股以有效行情观测推进 TDX 滚动算子。冻结字典记录均线预热、SMA 初始值、分位并列、打分、成本与全部来源 SHA-256。",
        "行业降级告警 **SW_L1_FIELD_ABSENT_DEGRADED**。签名底板没有申万 L1 字段，可用快照只覆盖当前行业，缺少历史行业覆盖。同日行业上限未执行。逐年 R1–R5 使用钉住的每日广度重算，并与封存路由逐日核对。",
        "D+1 一字涨停代理和目标日一字跌停代理基于原始价按分取整、可比较的相邻复权因子与已映射的名义涨跌停区间。低幅普通一价行情不归为已知停牌。若可比开盘位于相应涨跌停价附近并且流动性未验证，保留未知。原始行情缺失、零量或状态不可证实保留缺数/未知。签名行情无逐日官方停牌、涨跌停与竞价成交票据，历史状态和实际可成交性均为 CANNOT_CONFIRM。",
        f"独立首十日冒烟核查 {freeze['canary_result']['rows']:,} 个共同池键。钉住的预热数据在第十日最多提供 {freeze['canary_result']['max_observations_per_security']} 根逐股有效观测，0 键达到 114 根，分数与排名均为空。开发段另有确定性合成正样本验证 T1 与并列取席。",
        "Stage 1 的 footer 只读取元数据，物理行情读取与超出 2021-12-31 的压缩数据区间隔离。先独立进程验首十日逐股结果，再完成全开发段结构验证与 SHA-256 冻结。共同池继承事后保留的姓名/ST 资格，可用于固定池比较，PIT 资格及未触碰封存证明均为 false。",
        f"读取投影、信号、回报和出表秒数分别为 {cell(timings['inputs_s'], 1)}、{cell(timings['score_s'], 1)}、{cell(timings['outcomes_s'], 1)}、{cell(timings['metrics_s'], 1)}。完整源码清单在冻结字典和盲跑回执。",
        "代码执行只使用离线历史数据。网络为零，端口 8873/18874 访问为零，未更新 BUY 门，未授权生产，未发送订单。独立复核由主控收录其只读验收凭证，本报告为 Writer 签出。",
        "",
    ]
    REPORT.write_text("\n".join(text), encoding="utf-8")


def stage2(attempts):
    check_authority()
    fr = read_json(FREEZE)
    frozen = read_json(DICT)
    dictionary_sha = digest(DICT)
    if (fr["status"] != "PASS" or fr["post_2021_rows_read"] or fr["dictionary_sha256"] != dictionary_sha
            or SEAL.read_text().strip() != dictionary_sha or frozen["stage1"]["sha256_source"] != source_sha()
            or digest(CANARY) != fr["canary_sha256"] or fr["result"]["structural_violations"]
            or fr["formula_and_industry_sha256"] != BINDING_SHA):
        raise RuntimeError("Exact frozen Stage 1 authority or same-source proof missing")
    if any(p.exists() for p in (SCORES, SUMMARY, CURVES, DONE, REPORT, HASHES)):
        raise RuntimeError("A prior blind execution artifact already exists")
    lock = {"status": "STARTED", "invocations": 1, "dictionary_sha256": dictionary_sha,
            "started_utc": utc(), "pid": os.getpid(), "source_sha256": source_sha(),
            "sandbox_profile_sha256": digest(WORK / "stage2.sb"), **FLAGS}
    with STARTED.open("x") as f:
        json.dump(lock, f, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    print("STAGE2 LOCKED", dictionary_sha, flush=True)
    begin = monotonic()
    for path in (BASE, POOL, V15, WARM, BREADTH, ROUTING):
        check_pin(path)
    identities = {path.name: file_stat(path) for path in (BASE, POOL, V15, WARM, BREADTH, ROUTING)}
    market = signals.load("stage2", {})
    regime, old, comparator = metrics.context(market)
    timings = {"inputs_s": monotonic() - begin}
    t = monotonic()
    candidate, checks = signals.score(market, SCORES)
    if (checks["rows"], checks["sessions"], checks["structural_violations"]) != (13_385_077, 5082, 0):
        raise RuntimeError("Stage 2 score dimensions or structure changed")
    print("STAGE2 SCORES", checks, flush=True)
    timings["score_s"] = monotonic() - t
    t = monotonic()
    engine = execution.Execution(market)
    book = metrics.evaluate(market, engine, candidate, old)
    timings["outcomes_s"] = monotonic() - t
    t = monotonic()
    summary = metrics.summarize(book, market.sessions, regime)
    summary.to_csv(SUMMARY, index=False, float_format="%.12g")
    curve_stats = metrics.curves(book, market.sessions, regime, CURVES)
    timings["metrics_s"] = monotonic() - t
    if attempts or identities != {p.name: file_stat(p) for p in (BASE, POOL, V15, WARM, BREADTH, ROUTING)}:
        raise RuntimeError("Stage 2 network or input identity boundary violated")
    gates = metrics.gates(summary)
    verdict = "PASS_ECONOMIC_GATE_RESEARCH_ONLY" if all(row["economic_pass"] for row in gates) else "FAIL_ECONOMIC_GATE_NO_PROMOTION"
    report(summary, curve_stats, checks, timings, comparator, verdict, fr)
    products = (DICT, SCORES, SUMMARY, CURVES, REPORT)
    for p in products:
        if p.suffix != ".parquet" and p.stat().st_size >= 30_000_000:
            raise RuntimeError(f"Deliverable is not under 30 MB: {p.name}")
    metadata = pq.read_metadata(SCORES)
    if (metadata.num_rows != 13_385_077 or metadata.schema.names != signals.SCHEMA.names
            or len(summary) != 5040 or len(curve_stats) != 45):
        raise RuntimeError("Output row count or 6-column score schema mismatch")
    done = {**lock, "status": "COMPLETE_WRITER", "finished_utc": utc(), "network_attempts": attempts,
            "dimensions": checks, "input_file_identities": identities, "retained_input_pins": frozen["input_pins"],
            "comparator_and_context": comparator, "time_seconds": timings, "economic_verdict": verdict,
            "economic_gates": gates, "cash_path_coverage": curve_stats, "summary_rows": len(summary),
            "curve_rows": len(curve_stats)*len(market.sessions),
            "source_sha256_at_end": source_sha(), "independent_review": "PENDING",
            "actual_trade_fillability": "CANNOT_CONFIRM", "historical_PIT": "CANNOT_CONFIRM"}
    if done["source_sha256_at_end"] != lock["source_sha256"]:
        raise RuntimeError("Blind engine files changed during scoring and evaluation")
    save_json(DONE, done)
    save_json(HASHES, {**FLAGS, "run": "ACT-133", "dictionary_sha256": dictionary_sha, "stage2_invocations": 1,
                       "stage1_post_2021_rows_read": 0, "network_attempts": attempts, "economic_verdict": verdict,
                       "frozen_source_sha256": lock["source_sha256"], "stage2_receipt_sha256": digest(DONE),
                       "deliverables": {p.name: capture(p) for p in products},
                       "local_parquet_only": True, "independent_review": "PENDING"})
    print("STAGE2 COMPLETE", verdict, checks, timings, flush=True)


def main():
    phase = sys.argv[1]
    attempts = isolation(phase)
    if phase == "selftest":
        print(json.dumps(selftest(), sort_keys=True), flush=True)
    elif phase in {"stage1", "canary"}:
        stage1(phase, attempts)
    elif phase == "stage2":
        stage2(attempts)
    else:
        raise RuntimeError("Unknown isolated phase")


if __name__ == "__main__":
    main()
