"""Build revised dictionary and exact two-file synthetic handoff from pinned evidence."""
import gzip
import json
from hashlib import sha256
from pathlib import Path

HERE=Path(__file__).resolve().parent
RUN=HERE.parents[2]
OUT=RUN/"output"
STEM="PK10_TC_R02_REV1_DICTIONARY_PATCH_QA_20261205"
DNAME="PK10_TC_EXECUTION_DICTIONARY_V1_1.json"
VERDICT="SYNTHETIC_DICT_V1_1_PASS"
REAL_G0="HOLD_PENDING_BOUNDED_V4_READER"
DECLARED_LIMIT=9_000_000
NEW=["C1","C2","C3","S2","S5"]
REUSED=["S1","S3","S4","S6"]

PINS={
    "dispatch":("inputs/DELEGATED_R02_REV1_DISPATCH.md","67df1abd7218bd5a8ed5f50cf130bcf993261b25b990143af04b09ed7fe7fa5a"),
    "input_pins":("inputs/PK10_R02_REV1_INPUT_PINS.json","2cb310f267e76977288a050a07071ae86f176ea0b30ad462ff8ef4d5ae6612e8"),
    "profile":("logs/PK10_R02_REV1_SYNTHETIC_ONLY.sb","d47d39fe34a23245ab334f9b2a0d9db964ca786cf0ec513677306f4e0e4c3b2a"),
    "qa_stdout":("logs/PK10_R02_REV1_GUARDED_QA.stdout.json","ac018cab58e9a859a6ffdb76e196d60bd4adef05b80a2122576e232dd97e58c5"),
    "qa_stderr":("logs/PK10_R02_REV1_GUARDED_QA.stderr.log","e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
    "qa_attempt1_stdout":("logs/PK10_R02_REV1_GUARDED_QA.attempt1.stdout.json","e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
    "qa_attempt1_stderr":("logs/PK10_R02_REV1_GUARDED_QA.attempt1.stderr.log","ea776c7ba795dc4030066d94a678607604c8bd2fa9f9b8a4db7a01de0547c521"),
    "deny":("output/PK10_R02_REV1_DENY_POLICY_RECEIPT.json","5cf05689b4ab61661b4ff3d727bda0baac55beffbf00888f9767dad39cd89a23"),
    "custody":("output/PK10_R02_REV1_SYNTHETIC_CUSTODY.json","e2a3b2712e8075c08c07fb23c9d694ff7724c98164de0a62138df8557d298fa8"),
}

ZERO_KEYS=["fits","formal_backtests","grid_trials","research_panel_writes","reader_calls","market_file_open_attempts",
           "orders_sent","real_market_numeric_bytes_read","post_2024_market_numeric_bytes_read",
           "gbbq_bytes_read","qfq_bytes_read","v4_parquet_bytes_read"]


def digest(data):
    return sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value,indent=2,sort_keys=True,allow_nan=False,ensure_ascii=False)+"\n").encode()


def pinned_inputs():
    data={}
    for name,(path,expected) in PINS.items():
        raw=(RUN/path).read_bytes()
        if digest(raw)!=expected:
            raise ValueError(f"pin mismatch: {path}")
        data[name]=raw
    return data


def verify_evidence(pinned):
    inputs=json.loads(pinned["input_pins"])
    qa=json.loads(pinned["qa_stdout"])
    custody=json.loads(pinned["custody"])
    deny=json.loads(pinned["deny"])
    if sorted(qa)!=NEW or any(qa[k]["status"]!="PASS" for k in NEW) or pinned["qa_stderr"]:
        raise ValueError("required five gated outcomes did not all pass")
    if int(deny["network_outbound_denied"])!=1 or deny["status"]!="DENY_POLICY_PASS":
        raise ValueError("missing network deny proof")
    if any(type(deny[k]) is not int or deny[k]!=0 for k in ZERO_KEYS):
        raise ValueError("nonzero or mistyped custody counter")
    categories={"GBBQ","OHLCV_NATIVE","QFQ","V4_BACKTEST_PARQUET","V4_SELECTOR_PARQUET"}
    if any(set(deny[k])!=categories or any(v!=1 for v in deny[k].values()) for k in ("read_policy","write_policy")):
        raise ValueError("OS read/write deny evidence incomplete")
    expected={
        "task":"PK10-TC-R02-REV1","status":"NEW_SYNTHETIC_CUSTODY_PASS",
        "V1_before":inputs["V1_before"],"V1_after":inputs["V1_before"],
        "ACT117_source_before":inputs["ACT117_source_sha256"],"ACT117_source_after":inputs["ACT117_source_sha256"],
        "guarded_stdout_bytes":len(pinned["qa_stdout"]),"guarded_stdout_sha256":PINS["qa_stdout"][1],
        "deny_policy_sha256":PINS["deny"][1],"input_pins_sha256":PINS["input_pins"][1],
        "REAL_G0_STATUS":REAL_G0,"new_tests":NEW,"reused_old":REUSED,"deny_policy":deny,
    }
    if any(custody[k]!=value for k,value in expected.items()) or deny["profile_sha256"]!=PINS["profile"][1]:
        raise ValueError("new custody mismatched approved test, inputs, policy, or hashes")
    if inputs["new_QA_required"]!=NEW or inputs["old_QA_reused"]!=REUSED or inputs["dispatch_sha256"]!=PINS["dispatch"][1]:
        raise ValueError("input scope mismatch")
    return inputs,qa,custody


def dictionary():
    return {
        "dictionary":"PK10_TC_EXECUTION_DICTIONARY_V1_1","task":"PK10-TC-R02-REV1","status":VERDICT,
        "unbound":[],"definition_complete":True,"entrypoint":"rules_rev1.select_at_close",
        "inputs":{"day":"D exchange-session ordinal; all computations through D inclusive",
                  "common_pool":"explicit certified CommonPool_D of unique symbols",
                  "stock_rows":"symbol -> ordered exchange-session rows. D integer; O/H/L/C price, C PIT, V volume, amount CNY, halt",
                  "market_rows":"ordered rows with D, state (integer 1..5), coverage. Missing D/current state is UNKNOWN",
                  "absence":"NaN or unavailable; do not impute. Post-D payload fields are never inputs for D"},
        "market":{"BEAR":["R1","R2"],"RANGE":["R3"],"BULL":["R4","R5"],
                  "UNKNOWN":"missing/invalid market state or coverage, coverage <0.80, or ambiguous admitted date order",
                  "UNKNOWN_route":"T3 directly"},
        "stock_stage_order":[
            {"tag":"TREND_UP","on":"C[D] > MA20 > MA60"},
            {"tag":"OVERSOLD_DEFENSE","on":"C[D] < MA20 and ret20[D]<0"},
            {"tag":"RANGE_CHOP","on":"other complete valid observations"},
            {"tag":"STAGE_UNKNOWN","on":"missing/unverifiable needed facts; T3 only if its own required facts known"},
        ],
        "features":{
            "MA20/MA60":"simple mean of current-inclusive PIT closes in 20/60 valid consecutive exchange sessions",
            "ret20":"ln(C[D]^PIT/C[D-20]^PIT), complete contiguous 21 sessions with finite positive closes; invalid/duplicate/unordered -> NaN",
            "vol20":"sample standard deviation of the 20 log daily returns",
            "amt20":"mean CNY amount on 20 current-inclusive sessions",
            "amp20":"mean of 20 (H-L)/previous close values through D",
            "max20":"max of 20 simple daily returns through D. Strict BULL threshold evaluated using an exact input-price ratio",
            "rng":"H[D]-L[D]","upper":"(H[D]-max(O[D],C[D]))/rng","CLV":"(2*C[D]-H[D]-L[D])/rng",
            "VR20":"V[D]/median(V[D-20..D-1]); prior median >0 required",
        },
        "veto_at_D":{
            "M03":"upper>=0.45 and CLV<=0",
            "M04":"mean of four adjacent interval intersection/union ratios through D, with denominator floor 1e-12, >=0.65",
            "F4":"VR20>1.5 and CLV<-0.5 and C[D]<O[D]",
            "missing":"unknown veto or unknown candle disables T1/T2; do not fill missing with false",
        },
        "cross_section":{
            "U_liq":"CommonPool_D intersect valid known current candle (positive range/volume, nonhalt) intersect amt20>=150000000",
            "q":"(count(value<x)+0.5*count(value==x))/n; ascending, midpoint ties; singleton 0.5",
            "timing":"one rank per feature's finite subset of U_liq before exclusions; negate before ranking if specified",
            "RANGE":{
                "S_rv":"finite U_liq rv_mom=ret20/max(vol20,1e-8)",
                "P20_P80":"Type 7 with h=p*(m-1), adjacent linear interpolation; singleton/all-equal bounds equal the observed value",
                "operation":"clip within these bounds preserving every S_rv member; re-rank clipped values once on S_rv",
            },
        },
        "rank_formulas":{
            "BEAR":"[q(-vol20)+q(CLV)+q(-abs(VR20-0.85))]/3",
            "RANGE":"[q(clip(rv_mom,P20,P80))+q(-amp20)]/2",
            "BULL":"[q(ret20)+q(-upper)]/2",
            "BULL_T1":"0.50<=q(ret20)<=0.85 and max20<0.095",
            "T3":"[q(amt20)+q(-vol20)]/2, within the qualified residual set after T1/T2",
        },
        "tiers":{
            "T1":"known route, complete ranking/stage/veto facts in U_liq, clean vetoes and BULL admission when applicable",
            "T2":"same rank and liquidity, skip previously selected, relax veto hits and BULL admission, preserve completeness",
            "T3":"unselected CommonPool_D subset with finite amt20>0 and finite vol20>=0; rerank on that remaining finite set only",
            "ranking":["score DESC","amt20 DESC","symbol ASC"],
            "output":["rank","symbol","tier_source","route","market_stage","stock_stage","score","q"],
            "list_length_max":5,
            "shortfall":{
                "OBJECTIVE_POOL_LT5":"confirmed common pool below 5 when all available picks exhausted and all its symbols evaluable",
                "DATA_UNVERIFIABLE_ANOMALY":"insufficient otherwise, with no manufactured ranks",
            },
        },
        "guards":{"REAL_G0_STATUS":REAL_G0,"RESEARCH_ONLY":True,"production_allowed":False,
                  "buy_gate_updated":False,**{key:0 for key in ZERO_KEYS}},
    }


def markdown(receipt,custody):
    return f"""# PK10-TC-R02-REV1 字典修订与合成验收

**SYNTHETIC_DICT_V1_1_PASS**。签定的三项规则已接入同一个截至 D 日的纯内存选股入口，五项受影响用例全部通过，字典未绑定项为零。现实门禁保持 `{REAL_G0}`。

- T1/T2 在均额达 1.5 亿元、当前蜡烛有效的共同池中，对每个特征的有限值单独计算中秩。排雷、BULL 门控或 T2 补位均不重算原分。T3 只在 T1/T2 实选后的剩余池内，以正均额和非负波动率完整值重排。
- 个股防御阶段、RANGE 分子与 BULL 共享 PIT 20 日对数收益。需要连续 21 个交易日的有限正收盘价。缺行、有效期内重复、乱序或非正收盘价保留 NaN。
- RANGE 在有限 rv_mom 子集上用 Type 7 计算 P20/P80，压尾后保留所有样本，端点平值并列取中秩。

| 用例 | 状态 | 实测 |
| --- | --- | --- |
| C1 | PASS | 7 股夹具仅 C–G 进入流动性截面，D 的 q 为 0.30，T1 不合格、T2 仍为 0.30。检验 max20 恰 9.5% 与两侧，恰等时不通过。 |
| C2 | PASS | 从合成价格重算 A、B 的对数收益/波动率为 4.054651、4.240036，B 高于 A。 |
| C3 | PASS | [0,1,2,3,4] 的 P20/P80 为 0.8/3.2，保留 5 只，中秩为 0.1/0.3/0.5/0.7/0.9。共用字典 RANGE 实现。检验单样本、全相等、空集合和压尾并列。 |
| S2 | PASS | BEAR/RANGE/BULL 各跑 T1→T2→T3，UNKNOWN 直入 T3，全部补到 5 只。T3 缺失触发 DATA_UNVERIFIABLE_ANOMALY。 |
| S5 | PASS | D+1 至 D+5 的极端改价、乱序及重复行不改变 D 日大盘/个股阶段、排雷、截面分数及名单。D 日及以前的缺行、重复和乱序独立触发不可核验处理。 |

S1、S3、S4、S6 复用原 R02 本地封档的 PASS，未重跑。新一轮使用独立沙箱、五类行情路径读写拒绝和网络拒绝政策。真实行情、2025+、GBBQ、qfq、V4 Parquet 数值读取均 0 B，Reader、FIT、网格、正式回测、订单和研究面板写入均为 0。V1 合同、manifest、recorder 三个哈希及 ACT-117 源码哈希本轮前后相同。整个入口只接受调用方提供的截至 D 的已认证共同池和序列，未接实盘 Reader。

独立字典 `{DNAME}` 为 {receipt['bytes']:,} B，SHA-256 `{receipt['sha256']}`，随 JSON.GZ 内嵌。新合成 stdout {custody['guarded_stdout_bytes']:,} B，SHA-256 `{custody['guarded_stdout_sha256']}`。本轮保管证据 SHA-256 `{PINS['custody'][1]}`。
"""


def main():
    pinned=pinned_inputs()
    inputs,qa,custody=verify_evidence(pinned)
    # Human and machine reports describe this shared pure implementation without implying deployment.
    qa["C3"]["uses_shared_dictionary_range_kernel"]=qa["C3"].pop("uses_production_range_kernel")
    qa["C2"]["actual_OHLCV_entrypoint"]=qa["C2"].pop("actual_HLCV_entrypoint")
    d=dictionary()
    dictionary_raw=encode(d)
    receipt={"filename":DNAME,"bytes":len(dictionary_raw),"sha256":digest(dictionary_raw)}
    files=("primitives_r02.py","rules_r02.py","rules_rev1.py","qa_rev1.py","package_rev1.py")
    code={name:{"bytes":len(raw),"sha256":digest(raw)} for name in files if (raw:=(HERE/name).read_bytes())}
    report={
        "task":"PK10-TC-R02-REV1","verdict":VERDICT,"real_verdict":"NOT_RUN","new_tests":qa,
        "new_test_PASS":len(qa),"reused":{name:"PASS_REUSED_NOT_RERUN" for name in REUSED},
        "old_receipts":{key:value for key,value in inputs.items() if key.startswith("old_R02_")},
        "inputs":{key:{"path":path,"sha256":value,"bytes":len(pinned[key])} for key,(path,value) in PINS.items()},
        "guarded_output_label_aliases":{"actual_HLCV_entrypoint":"actual_OHLCV_entrypoint",
                                        "uses_production_range_kernel":"uses_shared_dictionary_range_kernel"},
        "guarded_attempt1":{
            "exit_code":1,"failure":"S2 expected tier trace",
            "cause":"Baseline synthetic control bars O=C and symmetric H/L were at CLV near 0 and upper near .50, so original M03 veto held.",
            "correction":"Fixture only: set L=C-2*w, H=C+w to clear M03 for control bars; retain the intended explicit veto case.",
            "engine_changed_between_attempts":False,"stdout_pin":"qa_attempt1_stdout","stderr_pin":"qa_attempt1_stderr",
        },
        "new_sandbox_custody":custody,"code":code,"dictionary":d,"dictionary_receipt":receipt,"guards":d["guards"],
    }
    gz=gzip.compress(encode(report),mtime=0)
    if encode(json.loads(gzip.decompress(gz))["dictionary"])!=dictionary_raw:
        raise ValueError("embedded dictionary SHA parity failed")
    outputs={DNAME:dictionary_raw,STEM+".md":markdown(receipt,custody).encode(),STEM+".json.gz":gz}
    if any(not 0<len(data)<=DECLARED_LIMIT for data in outputs.values()):
        raise ValueError("output exceeds dispatch size")
    if any((OUT/name).exists() for name in outputs):
        raise FileExistsError("preserve the existing release outputs")
    for name,data in outputs.items():
        with (OUT/name).open("xb") as stream:
            stream.write(data)
        print(f"{name} {len(data)} {digest(data)}")


if __name__=="__main__":
    main()
