# ACT-104 第 6/10 轮执行计分器定向修补

## 1. 裁决与证据范围

任务号 `ACT-104-R6-EVALUATOR-P0-PATCH-01`。修补版源码 `py_compile` 通过，P1–P5 和 E1–E5 各 5/5，独立本地复核通过。
证据范围为 `REAL_EVALUATOR_CODE_SYNTHETIC_FIXTURE_VERIFICATION_ONLY`。Mac 沙盒禁网、限读限写。行情文件打开、行情行读取与 2026+ 行情行读取均为 0，`FIT=0`。

## 2. 定向反例与既有回归

| 编号 | 结果 | 核验对象 |
| --- | --- | --- |
| P1 | PASS | 5 席入场后 H3 退出未成交。原持仓、原名次与分母保留，完整点分及 H3 六项指标留空，H4/H5 按各自退出口径核算。 |
| P2 | PASS | 前一上海日信号、晚于截点信号、跨时区折算后非 D 信号均拒绝，合法上海同日信号通过。 |
| P3 | PASS | 完整 BEAR 日加 1 笔共同日历外提交。全局禁出完整点分，分态六项指标留空，日历外违规计数可见。 |
| P4 | PASS | 种子 20261205 锁定，拒绝其他种子。6、7、11、12、100 个共同日重复计算一致。 |
| P5 | PASS | 评分完整性由 score_complete 单独表达，crown_authorized 始终为 false。 |
| E1 | PASS | 40bp/60bp 成本、正零界和执行时钟。 |
| E2 | PASS | 入场未成交留榜与缺失、未知、未成熟分类。 |
| E3 | PASS | 主动违规拒绝与固定分母。 |
| E4 | PASS | 分态字段及熊市尾部、回撤和回退份额手算。 |
| E5 | PASS | 固定成对块重采样与零差区间。 |

共同日历外违规无法归入某个共同槽，按候选全局阻断分态完整收益与尾部统计。违规计数独立于原始共同槽数。退出待处理状态按受影响的窗口单列。

## 3. 交付文件与校验

三件上传至 ACT-084 原目录。机器回执含原始字节数以及源码与合同 SHA-256。Markdown 自身采用归零摘要，校验时把 self_digest_sha256 的值替换为 64 个 ASCII 零，再对整个 UTF-8 文件计算 SHA-256。完整原始字节 SHA-256 记录于分离清单 PREUPLOAD_EXACT_BYTES.json 和主控上传回执。

## 4. 维持缺项与清理

R1 合成 6/6 和 R3 C1–C4 沿用原证据，R2 HOLD_BLOCKER 沿用原回执。三轮均未重跑。数据 authority 仍为 CANNOT_CONFIRM，60 例盲审、JOINT54 去重及经济赛均为 NOT_RUN。第十轮维持 SEALED_UNTOUCHED，runnable_real_evaluation=false。
临时目录已清空，residual_bytes=0。留存证据包含测试日志、源码、冻结合同和交付回执。

```json
{
  "schema": "ACT104_R6_PATCH_RECEIPT_V1",
  "project": "ACT-104",
  "task_id": "ACT-104-R6-EVALUATOR-P0-PATCH-01",
  "status": "LOCAL_CODE_PATCH_FREEZE_PASS",
  "evidence_scope": "REAL_EVALUATOR_CODE_SYNTHETIC_FIXTURE_VERIFICATION_ONLY",
  "base_commit": "76aab608850f12b26be1fe41fd98e837e335664d",
  "base_evaluator_sha256": "7d8e3da6f13e96365c35f3bcd53eaa0507c51a7721574d624f1ea770c9902a82",
  "base_contract_sha256": "448f5cae208e0b2d8e0c8ec3b739632da0f9512232f2facbbd2eda65f047e80a",
  "runnable_real_evaluation": false,
  "FIT": 0,
  "fixed_research_fits": 0,
  "tuning_fits": 0,
  "STRICT_PIT": true,
  "RESEARCH_ONLY": true,
  "production_allowed": false,
  "buy_gate_updated": false,
  "orders_sent": false,
  "orders": 0,
  "NO_GO": true,
  "P5.15": "0/0/0/0",
  "V2.1": 0,
  "SEALED_OOT_V2_TOUCH": 0,
  "market_payload_paths_opened": 0,
  "market_rows_read": 0,
  "market_rows_2026_plus_read": 0,
  "R1_synthetic_rerun": 0,
  "R2_blocker_rerun": 0,
  "R3_C1_C4_rerun": 0,
  "pre_registered_block_comparison": {
    "block_length": 5,
    "seed": 20261205,
    "replications": 10000
  },
  "preserved": {
    "data_authority": "CANNOT_CONFIRM",
    "reader_binding": "HOLD_BLOCKER",
    "blind_cases_60": "NOT_RUN",
    "JOINT54_cross_ledger_dedup": "NOT_RUN",
    "economic_competition": "NOT_RUN",
    "round_10": "SEALED_UNTOUCHED"
  },
  "runtime": {
    "sandbox": {
      "sibling_read_denied": true,
      "market_format_read_denied": true,
      "sibling_write_denied": true,
      "network_connect_denied": true
    },
    "runtime_audit": {
      "source_reads": 4,
      "stdlib_reads": 8,
      "isolated_bytecode_opens": 1,
      "unexpected_open_attempts": 0,
      "unexpected_network_attempts": 0
    },
    "stdlib_imports": [
      "collections",
      "dataclasses",
      "datetime",
      "decimal",
      "fractions",
      "random",
      "typing"
    ],
    "py_compile": "PASS",
    "tests": {
      "test_E1_cost_boundaries_and_execution_clock": "PASS",
      "test_E2_known_unfilled_separate_from_unresolved": "PASS",
      "test_E3_active_violations_hold_original_denominator": "PASS",
      "test_E4_regime_metrics_exact_bear_tail_and_fallback": "PASS",
      "test_E5_paired_blocks_reproduce_and_zero_difference_ties": "PASS",
      "test_P1_unfilled_exit_keeps_held_position_and_unresolved_score": "PASS",
      "test_P2_signal_clock_requires_shanghai_session_and_cutoff": "PASS",
      "test_P3_off_calendar_violation_blocks_regime_and_point_scores": "PASS",
      "test_P4_paired_ci_rejects_other_seeds_and_replays_fixed_samples": "PASS",
      "test_P5_complete_score_never_authorizes_crown": "PASS"
    },
    "suite_count": 10,
    "python_version": "3.14.6",
    "source_sha256": "d7b98bb668e35a4c3f1f1533a848be76b63cf48d1794084443d3e263658c11c3",
    "test_sha256": "b51b93906e2ce1e4d2e36953a09a626369108447395d9b616e15c90fcf220ff0",
    "profile_sha256": "438acc328cc0ca754a8314f74456ab632343f7358b2705ba9f3e82398a1902d6",
    "runner_sha256": "1d5d464cbc532d0d3513d156e61b384ec78c94f08940a0f96f921ab3e3c2cc5a",
    "suite_log_sha256": "96d245b010f167804e1c85f1021df470a1b602dbafd53ce25bd9b0d23850ab77",
    "market_payload_paths_opened": 0,
    "market_rows_read": 0,
    "market_rows_2026_plus_read": 0
  },
  "test_source": {
    "name": "test_evaluator.py",
    "bytes": 25326,
    "sha256": "b51b93906e2ce1e4d2e36953a09a626369108447395d9b616e15c90fcf220ff0"
  },
  "independent_review": {
    "status": "PASS",
    "role": "sol_high_reviewer",
    "model": "gpt-6.2-sol",
    "reasoning_effort": "high",
    "scope": "same-SHA R6 targeted code diff, 10-case synthetic evidence, and contract guard inspection",
    "source_sha256": "d7b98bb668e35a4c3f1f1533a848be76b63cf48d1794084443d3e263658c11c3",
    "test_sha256": "b51b93906e2ce1e4d2e36953a09a626369108447395d9b616e15c90fcf220ff0",
    "base_commit": "76aab608850f12b26be1fe41fd98e837e335664d",
    "suite_rerun": false,
    "market_payload_paths_opened": 0,
    "findings": [],
    "boundaries": [
      "synthetic code-level verification",
      "real delayed exit and rejection policy still unbound"
    ]
  },
  "cleanup": {
    "status": "PASS",
    "owner": "ACT-104-R6-EVALUATOR-P0-PATCH-01",
    "runner_removed": "tmp/pft_v4_pk_execution_evaluator.pyc",
    "removed_probes": [
      {
        "path": "tmp/synthetic_probe.csv",
        "bytes_before": 28,
        "allocated_bytes_before": 4096
      },
      {
        "path": "controller/synthetic_probe.txt",
        "bytes_before": 28,
        "allocated_bytes_before": 4096
      }
    ],
    "residual_dirs": 0,
    "residual_files": 0,
    "residual_bytes": 0
  },
  "artifacts": [
    {
      "name": "ACT104_R6_pft_v4_pk_execution_evaluator.py",
      "bytes": 23055,
      "sha256": "d7b98bb668e35a4c3f1f1533a848be76b63cf48d1794084443d3e263658c11c3"
    },
    {
      "name": "ACT104_R6_COMMON_CONTRACT_V1_2_1_CODE_FROZEN.json",
      "bytes": 8125,
      "sha256": "5ced530327b55a83805d93f525ec1880bf3a0a314afde491737461f59b78730b"
    },
    {
      "name": "ACT104_R6_PATCH_RECEIPT_AND_SUMMARY.md",
      "bytes": 7725,
      "self_digest_sha256": "bd312d5d1db7f98529159407ede57b419b75f22440525d2ee6c5ffeb2c22f175"
    }
  ]
}
```
