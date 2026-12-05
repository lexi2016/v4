"""Serialize the negative dictionary and guarded QA; accepts pinned metadata only."""
import gzip
import json
from hashlib import sha256
from pathlib import Path
from sys import argv

HERE=Path(__file__).resolve().parent
RUN=HERE.parents[2]
OUT=RUN/"output"
LOG=RUN/"logs"
STEM="PK10_TC_R02_EXECUTION_DICTIONARY_AND_SYNTHETIC_QA_20261205"
DNAME="PK10_TC_EXECUTION_DICTIONARY_V1.json"
DECLARED_LIMIT=9_000_000

PINS={
    "scope":{"rel":"PK10_R02_SCOPE_FREEZE.md","sha256":"386b2c3ffccd476aadc537cc1624c32cbc200fbfec6a7cf26fb1a6e2c140eab2"},
    "dispatch":{"rel":"inputs/DELEGATED_R02_DISPATCH.md","sha256":"14e718f57117942e7c7e4eda33fc6bb1fc80bd2bfdfd2bd78c5cadd8030598e4"},
    "input_pins":{"rel":"inputs/PK10_R02_INPUT_PINS.json","sha256":"98fcca56e69888c8cb45add86156b5ed7a222c7be4d4cd5dbad6d87600fc4761"},
    "common_contract":{"rel":"inputs/PK10_COMMON_CONTRACT_V1_1.json","sha256":"4b16e41ab291f8d7351194453c3fdf39aaebbd1b2198e178e9db30b71e8268cc"},
    "seatbelt":{"rel":"logs/PK10_R02_SYNTHETIC_ONLY.sb","sha256":"2580b522969004846ff6cf0e6b15679363fd74c6769942239f6ef939f85cf48f"},
    "qa_stdout":{"rel":"logs/PK10_R02_GUARDED_QA.stdout.json","sha256":"0e9aba74cd8f5c97cd4e189f150ebacacaadceb8f6d7560e4e6bf8371da5248a"},
    "qa_stderr":{"rel":"logs/PK10_R02_GUARDED_QA.stderr.log","sha256":"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"},
    "policy_receipt":{"rel":"output/PK10_R02_S6_POLICY_RECEIPT.json","sha256":"071b0185a3c20d7b78afa9c71acde101787b12c4ea8efc8a0b7dc52d4e9e974c"},
}

BLOCKERS={
    "authoritative_same_day_q_population":None,
    "authoritative_q_numeric_normalization":None,
    "authoritative_rank_ret20_transform":None,
    "authoritative_range_p20_p80_tail_operation":None,
    "integrated_missing_ranking_feature_policy":None,
}

GUARDS={
    "REAL_G0_STATUS":"HOLD_PENDING_BOUNDED_V4_READER","RESEARCH_ONLY":True,"production_allowed":False,
    "buy_gate_updated":False,"orders_sent":False,"fits":0,"grid_trials":0,"formal_backtests":0,
    "reader_calls":0,"real_market_numeric_bytes_read":0,"market_file_open_attempts":0,
    "post_2024_market_numeric_bytes_read":0,"gbbq_bytes_read":0,"qfq_bytes_read":0,
    "v4_parquet_bytes_read":0,"research_panel_writes":0,
}


def digest(raw):
    return sha256(raw).hexdigest()


def read_pin(change):
    raw=(RUN/change["rel"]).read_bytes()
    if digest(raw)!=change["sha256"]:
        raise ValueError(f"pin mismatch: {change['rel']}")
    return raw


def encode(value):
    return (json.dumps(value,indent=2,sort_keys=True,allow_nan=False,ensure_ascii=False)+"\n").encode()


def make_dictionary(pins,witnesses):
    return {
        "dictionary":"PK10_TC_EXECUTION_DICTIONARY_V1","task":"PK10-TC-R02","status":"FAIL_STOP",
        "definition_complete":False,"authoritative_slate_entrypoint":None,"guards":GUARDS,
        "lineage":{"R1_GZ_SHA":pins["R1_GZ_SHA"],"R1_contract_SHA":pins["R1_contract_SHA"],
                   "ACT117_signals_sha256":pins["ACT117_signals_sha256"],
                   "ACT117_reference_only":{"quantile":"finite linear quantile, signals117.py:134–139",
                                            "B2_style_ret20":"simple C[D]/C[D-20]-1, signals117.py:101–102",
                                            "M3_rank":"tied average rank / eligible cohort size, signals117.py:165–166"}},
        "clock":{"latest_inclusive":"D","provided_primitive_axis":"integer exchange-session ordinals",
                 "fixed_windows_require_contiguous_sessions":True,
                 "admitted_duplicate_or_unordered":"REJECT","future_rows":"ignored before admitted-order checks"},
        "market":{"BEAR":["R1","R2"],"RANGE":["R3"],"BULL":["R4","R5"],
                  "UNKNOWN":"missing/unclassified state or invalid/unavailable coverage or coverage < 0.80",
                  "unknown_route":"T3","coverage_min_inclusive":0.8},
        "stock_stage":{"order":[
            {"tag":"TREND_UP","when":"C > MA20 > MA60"},
            {"tag":"OVERSOLD_DEFENSE","when":"C < MA20 and ln(C[D]/C[D-20]) < 0"},
            {"tag":"RANGE_CHOP","when":"complete valid stage facts and neither preceding stage applies"}],
            "unknown":"STAGE_UNKNOWN on missing required inputs; T3 only"},
        "features":{"rng":"H[D]-L[D]","upper":"(H[D]-max(O[D],C[D]))/rng",
                    "CLV":"(2*C[D]-H[D]-L[D])/rng","VR20":"V[D]/median(V[D-20..D-1]), denominator > 0 required",
                    "vol20":"sample stdev of 20 daily log returns through D",
                    "amt20":"arithmetic mean of 20 daily amounts through D",
                    "amp20":"arithmetic mean of 20 (H-L)/prior close through D",
                    "max20":"max of 20 daily simple returns through D","rank_ret20":None},
        "veto":{"M03":{"rule":"upper >= 0.45 and CLV <= 0","upper_min":0.45,"CLV_max":0},
                "M04":{"rule":"average of 4 adjacent interval IoUs >= 0.65","slots":4,"through":"D",
                       "intervals":5,"denominator_floor":1e-12,"min_mean":0.65},
                "F4":{"rule":"VR20 > 1.5 and CLV < -0.5 and C < O",
                      "VR20_lower_exclusive":1.5,"CLV_upper_exclusive":-0.5},
                "undefined":"no false/clean substitution; do not promote unknown to T1/T2"},
        "rank_formulas":{"q":"same-day midrank percentile per delegated text; unresolved exact scope below",
                         "BEAR":"mean(q(-vol20),q(CLV),q(-abs(VR20-0.85)))",
                         "RANGE":"mean(q(P20/P80 tail operation on ret20/max(vol20,1e-8)),q(-amp20))",
                         "BULL":"mean(q(ret20),q(-upper))",
                         "BULL_T1":"0.50 <= q(ret20) <= 0.85 and max20 < 0.095",
                         "T3":"mean(q(amt20),q(-vol20)); only known common pool and complete rank facts",
                         "authoritative_rank_executable":False},
        "slate":{"target_max":5,"amount_min_T1_T2_inclusive":150_000_000,
                 "candidate_missing_rank_imputation":False,
                 "T1":"known stage and market, valid candle, amount floor, known clean veto, same-state admission",
                 "T2":"same score and liquidity floor, relax M03/M04/F4/BULL admission only; retain valid and known facts",
                 "T3":"remaining known common pool with complete verified amount/volatility rank facts; direct on UNKNOWN",
                 "sort":["score DESC","amt20 DESC","symbol ASC"],
                 "fields":["rank","symbol","tier_source","market_stage","stock_stage","route"],
                 "objective_shortfall":"OBJECTIVE_POOL_LT5 only when known common-pool size < 5",
                 "partial_helper_unverifiable_shortfall":"DATA_UNVERIFIABLE_ANOMALY; no fabricated pick"},
        "resolved_pure_implementations":{"veto_and_features":"rules_r02.veto, rules_r02.day_features",
                                         "stage":"rules_r02.market_route, rules_r02.stock_stage",
                                         "ties_with_supplied_scores":"rules_r02.layer_order",
                                         "partial_fixture_routing":"rules_r02.assemble; preannotated test input only"},
        "unbound":BLOCKERS,"counterexamples":witnesses,
    }


def write_report(dictionary_receipt,tests,final_ref):
    return f"""# PK10-TC-R02 阶段、排雷与排序字典合成核验

**裁决 FAIL_STOP**。唯一确定的阶段、排雷、时间边界与层内排序已写入机器字典。当日 q 截面及 RANGE 关键定义未绑定，完整排序入口留空。正式读数未运行，现实门禁仍为 `HOLD_PENDING_BOUNDED_V4_READER`。

## 阻断证据

- 7 个合成牛市标的 A–G 依 ret20 升序，A、B 均额低于 1.5 亿元，其余条件使 D 可以比较。以共同池求中秩，D 的 q 为 1/2，进入 T1；先筛均额再求中秩，D 为 3/10，未达 T1。换用 ACT-117 的平均秩除以集合大小，两边仍为 4/7 和 2/5，依然翻转。ACT-117 的集合由各臂定义，当前委派文本未指明 R02 使用哪一种集合。
- RANGE 的 ret20 若沿用 ACT-117 的简单收益，两个样本的收益波动比分别为 5.0000 和 4.6512；若用对数收益则为 4.0547 和 4.2400，顺序翻转。个股防御阶段的 20 日对数收益已经单独冻结。P20/P80 的截尾未明确为压至端点还是移出两端，用合成序列 [0,1,2,3,4] 演示分别保留 5 与 3。缺失排序字段保留未知，测试仅接受事先声明完整的字段或分数。

## 合成验收

| 项目 | 状态 | 核验范围 |
| --- | --- | --- |
| S1 | PASS | M03 的 0.45/0，M04 四对、0.65 和缺档，F4 严格边界与前 20 日成交量，中止无效蜡烛。 |
| S2 | PARTIAL | 已注入分数的熊市名单按 T1/T1/T2/T3/T3 补满，UNKNOWN 五票均为 T3。q 与同态评分的端到端回退待绑定。 |
| S3 | PASS | 确认的共同池仅 3 只，输出 3 个名次与 OBJECTIVE_POOL_LT5。因缺数据少于 5 仍保留不可核验状态。 |
| S4 | PASS | 独立测试分数、成交额、代码三重排序和阶段、路径、tier 标签，顺序 A/B/C/D。 |
| S5 | PARTIAL | 扰动、乱序或重复的未来行未改变已知 D 特征；当期以前的重复、乱序和固定窗缺档独立测试。完整 D 名单待权威排序。 |
| S6 | {tests['S6']['status']} | 实际 Seatbelt 沙箱确认行情、GBBQ、qfq、两类 Parquet 读写策略拒绝及网络拒绝。V1 合同、manifest 与 recorder 三个 SHA-256 前后一致。 |

合计 4 项完整通过、2 项部分核验，未触发 SYNTHETIC_DICT_PASS。当前委派正本 SHA-256 `{PINS['dispatch']['sha256']}`。测试使用代码内合成夹具，沙箱执行退出码 0，stderr 0 B；观察到的真实行情数值、2025+ 行情数值、GBBQ、qfq、V4 Parquet 均为 0 B，Reader 调用、FIT、网格、正式回测、订单、面板写入均为 0。RESEARCH_ONLY=true，production_allowed=false，buy_gate_updated=false，orders_sent=false。

机器字典 {dictionary_receipt['bytes']:,} B，SHA-256 `{dictionary_receipt['sha256']}`。S6 最终回执 SHA-256 `{final_ref['sha256']}`。机器报告保留完整的前后 V1 校验、合成反例、源文件摘要和拒绝口径。
"""


def main():
    if len(argv)!=3 or not argv[1].startswith("PK10_R02_S6_") or "/" in argv[1] or "\\" in argv[1]:
        raise SystemExit("usage: package_r02.py PK10_R02_S6_<final>.json <sha256>")
    final_ref={"rel":"output/"+argv[1],"sha256":argv[2]}
    final=json.loads(read_pin(final_ref))
    for p in PINS.values():
        read_pin(p)
    inputs=json.loads(read_pin(PINS["input_pins"]))
    policy=json.loads(read_pin(PINS["policy_receipt"]))
    if policy["status"]!="PASS_DENY_ONLY_WITHOUT_OPEN" or not policy["network_denied"]:
        raise ValueError("S6 denial proof incomplete")
    for mode in ("read_policy","write_policy"):
        if len(policy[mode])!=5 or any(value!=1 for value in policy[mode].values()):
            raise ValueError("all five market categories must be denied")
    for key in ("reader_calls","market_file_open_attempts","real_market_numeric_bytes_read",
                "post_2024_market_numeric_bytes_read","gbbq_bytes_read","qfq_bytes_read","v4_parquet_bytes_read"):
        if policy[key]!=0:
            raise ValueError("positive prohibited counter")
    if (final["task"],final["test"],final["status"])!=("PK10-TC-R02","S6","PASS"):
        raise ValueError("final S6 status mismatch")
    if any(final[key]!=0 for key in ("FIT","grid_search_count","formal_backtest_count",
                                     "reader_calls","research_panel_writes")) or final["orders_sent"] is not False:
        raise ValueError("S6 final custody counters mismatch")
    expected_binds={
        "guarded_synthetic_stdout_SHA256":PINS["qa_stdout"]["sha256"],
        "guarded_synthetic_stdout_bytes":len(read_pin(PINS["qa_stdout"])),
        "input_pins_SHA256":PINS["input_pins"]["sha256"],
        "policy_receipt_SHA256":PINS["policy_receipt"]["sha256"],
        "profile_sha256":PINS["seatbelt"]["sha256"],
        "ACT117_signals_SHA256_before":inputs["ACT117_signals_sha256"],
        "ACT117_signals_SHA256_after":inputs["ACT117_signals_sha256"],
        "real_G0_status":GUARDS["REAL_G0_STATUS"],
        "policy":policy,
    }
    if any(final[key]!=value for key,value in expected_binds.items()):
        raise ValueError("final S6 evidence binding mismatch")
    before,after=final["V1_before"],final["V1_after"]
    if before!=after or before!=inputs["V1_before"]:
        raise ValueError("V1 custody mismatch")
    qa=json.loads(read_pin(PINS["qa_stdout"]))
    witnesses=qa.pop("witnesses")
    if {key:item["status"] for key,item in qa.items()}!={"S1":"PASS","S2":"PARTIAL","S3":"PASS","S4":"PASS","S5":"PARTIAL"}:
        raise ValueError("guarded test statuses do not match the negative packaged scope")
    qa["S6"]={"status":"PASS","V1_before":before,"V1_after":after,"policy":policy,
              "final_receipt":final,"final_pin":final_ref}
    dictionary=make_dictionary(inputs,witnesses)
    dictionary_raw=encode(dictionary)
    receipt={"filename":DNAME,"bytes":len(dictionary_raw),"sha256":digest(dictionary_raw)}
    code={}
    for file in ("primitives_r02.py","rules_r02.py","qa_r02.py","package_r02.py"):
        raw=(HERE/file).read_bytes()
        code[file]={"bytes":len(raw),"sha256":digest(raw)}
    payload={
        "task":"PK10-TC-R02","overall_verdict":"FAIL_STOP","reason":"PRIOR_DICTIONARY_DEFINITION_NOT_UNIQUE",
        "authoritative_performance_or_real_verdict":"NOT_RUN",
        "tests":qa,"counts":{"PASS":4,"PARTIAL":2,"FAIL":0,"NOT_RUN":0},
        "guards":GUARDS,"dictionary_receipt":receipt,"dictionary":dictionary,"input_receipts":PINS,
        "input_provenance":inputs,"code":code,"known_new_behavior_runs":"SYNTHETIC_ONLY",
    }
    md=write_report(receipt,qa,final_ref).encode()
    gz=gzip.compress(encode(payload),mtime=0)
    if any(not 0<len(raw)<=DECLARED_LIMIT for raw in (md,gz,dictionary_raw)):
        raise ValueError("deliverable byte limit")
    check=json.loads(gzip.decompress(gz))
    if digest(encode(check["dictionary"]))!=receipt["sha256"]:
        raise ValueError("embedded dictionary roundtrip mismatch")
    for name,raw in ((DNAME,dictionary_raw),(STEM+".md",md),(STEM+".json.gz",gz)):
        path=OUT/name
        with path.open("xb") as stream:
            stream.write(raw)
        print(f"{name} {len(raw)} {digest(raw)}")


if __name__=="__main__":
    main()
