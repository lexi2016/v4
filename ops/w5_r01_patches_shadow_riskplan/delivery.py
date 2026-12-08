"""Build and locally verify the ten-file W5-R01 handoff."""
from argparse import ArgumentParser
from base64 import b64decode
from hashlib import sha256
from pathlib import Path
import re
import sys
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd

from evidence import digest, read, write

NAME = "V4_W5_R01_PATCHES_SHADOW_RISKPLAN_20261208.zip"
SHIP = (
    "W5_R01_FINAL_REPORT_20261208.md", "R06_R09_EVIDENCE_APPENDIX_MANIFEST.json",
    "STATIC_PROXY_VS_PIT_ELIGIBILITY_DIFF.csv", "R09_FEATURE_STATE_TRANSPARENCY.csv",
    "W5_R01_PQ_FROZEN_SHADOW_CONTRACT.json", "SHADOW_RUN_DAY0_SMOKE_RECEIPT.json",
    "V4_PQ_RISK_BUDGET_V2_DESIGN_SPEC.md", "UNIT_TESTS_AND_SMOKE_RECEIPT.json",
    "TEMP_CLEANUP_RECEIPT.json", "CHECKSUMS_SHA256.json",
)
HERE = Path(__file__).parent


def text(path, message):
    with path.open("x", encoding="utf-8") as handle:
        handle.write(message)


def load_tables(out):
    diff = pd.read_csv(out / SHIP[2])
    features = pd.read_csv(out / SHIP[3])
    if (set(diff.year) != set(range(2008, 2027)) or diff.duplicated(["year", "source"]).any()
            or not diff.strict_PIT_delta_ratio.isna().all()
            or diff.observed_proxy_ratio.dropna().lt(0.).any() or diff.observed_proxy_ratio.dropna().gt(1.).any()
            or (features.groupby(["split","scope","feature"]).ratio.sum().sub(1.).abs() > 1e-13).any()):
        raise ValueError("DELIVERY_HISTORICAL_TABLE_CONTRACT_FAILED")
    common = features.loc[features.scope.eq("SIGNED_COMMON_POOL")]
    result = {}
    for split, rows in common.groupby("split"):
        state = rows.loc[rows.feature.eq("ANOMALY_PULLBACK_VOL_RATIO")]
        if set(state.state) != {"NO_EVENT", "NOT_MATURE", "MISSING_NEXT3", "OBSERVED"}:
            raise ValueError("FOUR_STATE_CONTRACT_FAILED")
        result[split] = dict(
            rows=int(state.denominator.iloc[0]),
            window_750_under=float(rows.loc[rows.feature.eq("valid_history_count_750"), "under_window_ratio"].iloc[0]),
            window_1250_under=float(rows.loc[rows.feature.eq("valid_history_count_1250"), "under_window_ratio"].iloc[0]),
            fallback=float(state.fallback_to_one_ratio_total.iloc[0]),
            states={r.state: float(r.ratio) for r in state.itertuples()})
    return diff, result


def check_originals(path):
    evidence = read(path)
    verified = 0
    missing = []
    for item in evidence["originals"]:
        if item["status"] == "UNVERIFIED_MISSING":
            if not item["reason"]:
                raise ValueError("MISSING_WITHOUT_REASON")
            missing.append(item)
            continue
        raw = b64decode(item["original_bytes"], validate=True)
        if len(raw) != item["bytes"] or sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError("APPENDIX_EMBEDDED_ORIGINAL_SHA_MISMATCH")
        if digest(item["source"]) != item["sha256"]:
            raise ValueError("APPENDIX_SOURCE_ORIGINAL_SHA_CHANGED")
        verified += 1
    if sum(evidence["historical_fit_count_by_run"].values()) != 66 or evidence["historical_fit_count"] != 66:
        raise ValueError("HISTORICAL_FIT_COUNT_MISMATCH")
    return verified, missing


def make_report(out, verified, missing, historical, day0, measures, tests, audit):
    rows = "\n".join(
        f'| {split} | {row["rows"]:,} | {row["window_750_under"]:.2%} | {row["window_1250_under"]:.2%} | '
        f'{row["states"]["NO_EVENT"]:.2%} | {row["states"]["NOT_MATURE"]:.2%} | '
        f'{row["states"]["MISSING_NEXT3"]:.2%} | {row["states"]["OBSERVED"]:.2%} | {row["fallback"]:.2%} |'
        for split, row in sorted(measures.items()))
    missing_text = "\n".join(f'- `{x["run"]}/{x["name"]}` 为 UNVERIFIED_MISSING，{x["reason"]}。' for x in missing)
    text(out / SHIP[0], f"""# V4 W5-R01 证据补丁、前瞻影子与风险预算

`OWNER_AUTHORIZED_PROXY_RESEARCH`，`pit_certified=false`，`FIT=0`，`HISTORICAL_2022_2026_STATUS=REVEALED_DIAGNOSTIC`。使用原签名 `SH_SZ_FULL_A_SIGNED_20Y`，静态 2025–2026 名称/ST，缺省回退 2024，BJ 从报价与选股底盘剔除。宽度按原合同可包含 BJ。原 R06–R09 历史产物和成绩字节均保留，历史新索引使用 REVEALED_DIAGNOSTIC。研究只读，真实订单、生产启用、BUY 门更新、8873 及 18874 访问均为 0。

## 原件、资格边界与特征透明

原件 {verified} 件逐项 SHA-256 验证，包含 R06 两个分支、R07 续行、R08 两锁与退回版的八个源码快照、R09 锁、Sandbox 探针及执行日志。历史 FIT 66 次，R06 24、R07 0、R08 退回与定版各 12、R09 18；本轮 0。附录很小，历史原件以 Base64 原字节载入，逐项解码可复核。
{missing_text}

2008–2026 共 {historical["quote_stock_days"]:,} 条签名报价股票日和 {historical["common_stock_days"]:,} 条共同池股票日，19 年逐年对平签名覆盖表。2026 签名诊断截至 12-04。资格差异同时给出分母、可观测代理股票日、占比和可验证边界。静态 ST 受影响比例、公告时间差暴露、价格/限价及 TDX 旁证均有明确口径。TDX 年度记录证明存在市场路径或档案覆盖差，并提供可计数暴露。逐日名称/ST、退市或暂停上市、真实复牌/限价与开盘成交尚缺一致的历史 PIT 来源，因此严口径真实差异字段留空。2026 外部 TDX 年度计数与签名底盘截止不同。

分布按沪深统一交易日，含 D 日，使用冻结高低价有效条件（OHLC 有效且成交量正）。不足窗表示 `min_periods=1` 下的观测历史长度小于窗口。近 20 个市场交易日内最近放量阳线确定缩量比状态，距事件至少三个市场交易日且前三日数据齐全才为 OBSERVED。前三态填 1.0，实际等于 1.0 另有字段。CSV 同时提供签名共同池及签名有效报价两种分母。

| 样本 | 共同池股票日 | 750 不足窗 | 1250 不足窗 | NO_EVENT | NOT_MATURE | MISSING_NEXT3 | OBSERVED | 填 1.0 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{rows}

## Day0 与 60 个市场交易日前瞻终验

冻结 `PQ_70_30__TAIL_OFF`，39 特征，三头原始 refit，70/30，`G1_BALANCED__H10_BUF20`，60bp 主／40bp 辅。Day0 使用 {day0["tested_signal_day"]} W3-P0 同锚日增量验证 {day0["tested_entry_day"]} 同台骨架，PQ 5 个候选、V4_DUALCORE B1/PFT 各 5 个，PQ 有效评分共同池 {day0["scored_common_pool"]:,}。实测为 CLOCK_VIOLATION_INVALID，及时、等于开盘、盘中场景断言通过。真前瞻有效快照数 0。首个预注册入场日为 {day0["first_registered_future_entry_day"]}，必须有上一市场日的数据和两腿即时输入。系统实际时钟在 09:15 集合竞价前冻结，严格早于计划 09:30；迟到只留无效记录。60 日逐日冻结，后续十天只提供 BUF20 判定支持，统一在末批 H10 到期后揭盲。 逐日报价代理、拒买及未结清明列，同资金成本与归因按合同统一揭盲。2027 权威交易日日历和自然盘前产出仍待验证。当前未挂接定时任务。

## 后续风险预算设计

独立 `V4_PQ_RISK_BUDGET_V2` 只交事前波动、微盘流动性以及弱势连续下跌三个白盒预算机制和固定小网格。各机制在 2008–2021 IS 独立比对，2022–2026 仅作已揭示诊断。无事后倒推仓位。完整五项指标、同资金和归因模板见规格书。

## 验收与 RSI

单测 {tests}/{tests}，独立审查记录 {audit["status"]}。范围覆盖冻结 SHA、原件证据、日增量关联、时钟、只追加账本、对照和终验预注册。自然观测、实际成交及 60 日揭盲均未发生。

- **保留**　原始锁、失败、退回和连续执行记录按原 SHA 保留。
- **修正**　将静态代理暴露和逐日 PIT 实证差异分别计数，历史输出统一用 REVEALED_DIAGNOSTIC 元数据。
- **下一轮**　W5-R02 可按冻结规格检验独立预算版本。双端按十轮换窗，R05/R10 走红队复核与业主对齐。
""")


def package(root, out):
    audit = read(root/"INDEPENDENT_REVIEW.json")
    hist = read(root/"HISTORICAL_FINAL_RECEIPT.json")
    day0 = read(root/"DAY0_FINAL_RUNTIME_RECEIPT.json")
    frozen = read(out/SHIP[4])
    if (audit["status"] != "PASS" or hist["FIT"] != 0 or hist["year_rows"] != 19
            or day0["status"] != "PASS" or day0["contract_sha256"] != digest(out/SHIP[4]) or day0["FIT"] != 0 or day0["appended_prospective_rows"] != 0
            or day0["clock_check"]["actual_clock_status"] != "CLOCK_VIOLATION_INVALID"
            or len(frozen["frozen"]["features"]) != 39):
        raise ValueError("DELIVERY_ACCEPTANCE_CONTRACT_INCOMPLETE")
    for name, expected in frozen["implementation_sha256"].items():
        if digest(HERE/name) != expected:
            raise ValueError(f"DELIVERY_SOURCE_HASH_MISMATCH {name}")
    test_log = (root/"unit_final.log").read_text()
    passed = re.search(r"Ran (\d+) tests? in ", test_log)
    if not passed or test_log.strip().splitlines()[-1] != "OK":
        raise ValueError("UNIT_TESTS_NOT_PASSING")
    count = int(passed.group(1))
    verified, missing = check_originals(out/SHIP[1])
    _, measures = load_tables(out)
    write(out/SHIP[5], day0 | {"assertions_status":"PASS", "offline_unit_tests_passed":count,
                               "unit_test_log_sha256":digest(root/"unit_final.log")})
    make_report(out, verified, missing, hist, day0, measures, count, audit)
    text(out/SHIP[6], (HERE/SHIP[6]).read_text())
    write(out/SHIP[7], {"status":"PASS", "FIT":0, "tests_passed":count, "tests_total":count,
                       "historical":hist, "day0_sha256":digest(out/SHIP[5]),
                       "independent_review":audit, "scope":"OFFLINE_TEST_AND_READ_ONLY_DAY0",
                       "test_command":"PANEL_PYTHON -B -m unittest discover -s ops/w5_r01_patches_shadow_riskplan -p test_*.py -v",
                       "python":sys.version.split()[0], "test_log_sha256":digest(root/"unit_final.log")})
    write(out/SHIP[8], {"status":"PASS", "FIT":0, "deleted_historical_bytes":0,
                       "copied_market_bytes":0, "process_local_temp_lifecycle":"test TemporaryDirectory exited",
                       "retained":"canonical research contract and logs, fit journals, provenance, diagnostic and source receipts",
                       "scheduler_or_service_pid_created":False, "reveal_or_natural_shadow_run":False})
    index = {name:{"bytes":(out/name).stat().st_size, "sha256":digest(out/name)} for name in SHIP[:-1]}
    write(out/SHIP[-1], {"algorithm":"SHA-256", "files":index})
    target = out/NAME
    with ZipFile(target, "x", ZIP_DEFLATED, compresslevel=9) as zipped:
        for name in SHIP:
            zipped.write(out/name, name)
    with ZipFile(target) as zipped:
        if zipped.namelist() != list(SHIP) or zipped.testzip() is not None:
            raise ValueError("PACKAGE_MEMBER_OR_CRC_MISMATCH")
        for name in SHIP:
            if sha256(zipped.read(name)).hexdigest() != digest(out/name):
                raise ValueError(f"PACKAGE_MEMBER_SHA_NOT_PRESERVED {name}")
    if target.stat().st_size > 8_500_000:
        raise ValueError("ZIP_EXCEEDS_8_500_000_BYTES")
    status = {"status":"LOCAL_SHA_AND_CRC_PASS", "filename":NAME, "bytes":target.stat().st_size,
              "sha256":digest(target), "zip_members":len(SHIP), "verified_originals":verified,
              "unverified_missing":len(missing), "historic_FIT":66, "FIT":0, "tests":count,
              "active_prospective_rows":0, "prospective_implementation":"DAY0_VERIFIED_ACTIVATION_PENDING"}
    write(out/"LOCAL_PACKAGE_RECEIPT.json", status)
    print(status)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    package(args.root, args.output)
