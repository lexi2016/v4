# ACT-104 第 4/10 轮执行与计分器冻结

任务号 `ACT-104-R4-EXEC-SCORER-FREEZE-01`。E1–E5 **5/5 PASS**，`py_compile` 和独立本地审查均通过。`FIT=0`，`NO_GO=true`，`runnable_real_evaluation=false`。

| 证据层 | 可核验结论 |
| --- | --- |
| 代码 | R1 执行与计分规则映射到冻结源码，原 authority 段逐字段保持一致。报告与合同均绑定本轮源码 SHA-256。 |
| 合成 | E1 成本与零界；E2 原排名保留、未知类型和共同分母；E3 主动违规和夺冠资格；E4 完整分态与熊市尾部；E5 成对块置信区间确定性及零差对照。R1 合成 6/6 与 R3 C1–C4 沿用原证据，重跑次数均为 0。 |
| 真实 | Reader、开发窗 PIT 和真实执行准入仍受 R2 阻断。60 例盲审、JOINT54 去重和经济赛均为 `NOT_RUN`。第 10 轮继续封存。 |

40bp 主口径和 60bp 压测都采用 `退出开盘价 / 入场开盘价 - 1 - 成本基点 / 10000`。有理数计算保证正好等于成本时为 miss。按时入场使用 D+1 开盘，延迟后以实际入场开盘为计时起点。执行证据由调用方给定，延缓、拒单和适格数据凭证仍待绑定。

分态报告按成本及 3、4、5 日窗口分别生成。派单覆盖按原始五位核算。主路由和回退份额以已验证派单为分母。成交率使用全程可执行笔数和原始槽数。净收益均值对可执行笔计算。四项尾部统计使用原始五个等权槽组成的机会日收益，已知未成交仅在该代理中贡献零损益。P05 采用经验分布逆函数，CVaR5 取最差 5% 概率质量，按边界权重纳入离散样本。回撤从 NAV=1 起算，代理 NAV 下限为零。存在未解决项时保留分类计数，完整点分和相应收益统计留空。

成对区间使用连续五个共同交易日的重叠移动块。两个候选共享采样日期，默认固定种子 20261205，10,000 次重采样，95% 经验百分位区间。区间含零时输出 `TIE_OR_NO_WINNER`。日期身份不一致、窗口未解决或样本不足时区间留空。经济赛的真实覆盖、风险和独立裁决条件继续待证。

评估进程使用 Mac 禁网和限制文件读写的沙盒。开发数据访问计数全部为 0。临时目录清理完成，`residual_bytes=0`。

回执记录三个交付件的精确字节数。Markdown 自身采用归零后摘要，校验时把回执中的 `self_digest_sha256` 值替换为 64 个 ASCII 零，再计算 UTF-8 文件的 SHA-256。本地分离清单 `PREUPLOAD_EXACT_BYTES.json` 和主控交付回执记录本文件原始字节的 SHA-256。

```json
{
  "schema": "ACT104_R4_EVALUATOR_FREEZE_RECEIPT_V1",
  "task_id": "ACT-104-R4-EXEC-SCORER-FREEZE-01",
  "decision": "LOCAL_EXECUTION_AND_SCORER_CODE_FREEZE_PASS",
  "evidence_scope": "REAL_EVALUATOR_CODE_SYNTHETIC_FIXTURE_VERIFICATION_ONLY",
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
  "R3_C1_C4_rerun": 0,
  "frozen_inputs_sha256": {
    "R1_contract": "9abc4f591ab1ad64d2b07d53d9675bd426eae3dc709e1a9640f6b392ae4f2646",
    "R2_receipt": "3f5bab2cefbd3f3ac94a8aad325e5a497a27e827db0dbd5a141c652b9b5583ab",
    "R3_router": "e99a97c671b2e04703aa55eb7183d312c74985d9bae0d9fc3d5f9227042b2ff0",
    "R3_route_config": "deb9a476e58d2f7184d51c1d9fe2ac6f21cf815ab51e4dcba6aff6a697ca3376"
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
      "test_E5_paired_blocks_reproduce_and_zero_difference_ties": "PASS"
    },
    "suite_count": 5,
    "python_version": "3.14.6",
    "source_sha256": "7d8e3da6f13e96365c35f3bcd53eaa0507c51a7721574d624f1ea770c9902a82",
    "test_sha256": "f8840c3c7c673c5f471f2ec3165f2af89b6dbcb76e4e2a610dc821395e77122b",
    "profile_sha256": "438acc328cc0ca754a8314f74456ab632343f7358b2705ba9f3e82398a1902d6",
    "runner_sha256": "fb09a1198f6a614c56472fb5e2505867aa8bdfc0fe1815bb32bae5c78c07bd3d",
    "unittest_log_sha256": "862900ab386949ba1e8241a0626a84a0fe15b0e53cdeea181146008001be383c"
  },
  "independent_review": {
    "status": "PASS",
    "role": "sol_high_reviewer",
    "model": "gpt-6.2-sol",
    "reasoning_effort": "high",
    "scope": "frozen R4 synthetic execution scorer, independent read-only inspection",
    "source_sha256": "7d8e3da6f13e96365c35f3bcd53eaa0507c51a7721574d624f1ea770c9902a82",
    "test_sha256": "f8840c3c7c673c5f471f2ec3165f2af89b6dbcb76e4e2a610dc821395e77122b",
    "r1_sha256": "9abc4f591ab1ad64d2b07d53d9675bd426eae3dc709e1a9640f6b392ae4f2646",
    "suite_rerun": false,
    "market_payload_paths_opened": 0,
    "findings": [],
    "boundaries": [
      "opportunity-day proxy",
      "real delay and rejection policy unbound",
      "structural crown eligibility only"
    ]
  },
  "test_source": {
    "name": "test_evaluator.py",
    "bytes": 15496,
    "sha256": "f8840c3c7c673c5f471f2ec3165f2af89b6dbcb76e4e2a610dc821395e77122b"
  },
  "cleanup": {
    "status": "PASS",
    "owner": "ACT-104-R4-EXEC-SCORER-FREEZE-01",
    "safety_basis": "self-generated, no active subprocesses or delivery dependency",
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
      },
      {
        "path": "controller/policy_probe.sb",
        "bytes_before": 180,
        "allocated_bytes_before": 4096
      }
    ],
    "retained": [
      "implementation",
      "controller frozen evidence",
      "output delivery"
    ],
    "residual_dirs": 0,
    "residual_files": 0,
    "residual_bytes": 0
  },
  "pre_registered_block_comparison": {
    "block_length": 5,
    "seed": 20261205,
    "replications": 10000,
    "confidence_level": "0.95",
    "paired_unit": "COMMON_SESSION"
  },
  "remaining": {
    "real_data_binding": "HOLD_BLOCKER",
    "development_PIT_authority_and_scope": "CANNOT_CONFIRM",
    "real_market_anchors": "NOT_RUN",
    "blind_cases_60": "NOT_RUN",
    "JOINT54_cross_ledger_dedup": "NOT_RUN",
    "economic_competition": "NOT_RUN",
    "round_10": "SEALED_UNTOUCHED"
  },
  "baseline_commit": "b4719b0f36fcaec237f34c88aaab56a6996a0296",
  "source_branch": "codex/pft-act104-r4-exec-scorer-freeze-01",
  "artifacts": [
    {
      "name": "pft_v4_pk_execution_evaluator.py",
      "bytes": 21928,
      "sha256": "7d8e3da6f13e96365c35f3bcd53eaa0507c51a7721574d624f1ea770c9902a82",
      "drive_name": "ACT104_R4_pft_v4_pk_execution_evaluator.py"
    },
    {
      "name": "ACT104_R4_COMMON_CONTRACT_V1_2_CODE_FROZEN.json",
      "bytes": 7770,
      "sha256": "448f5cae208e0b2d8e0c8ec3b739632da0f9512232f2facbbd2eda65f047e80a"
    },
    {
      "name": "ACT104_R4_EVALUATOR_FREEZE_RECEIPT_AND_SUMMARY.md",
      "bytes": 8140,
      "self_digest_sha256": "981da9a8a88d07ecaa43f9ae171a4763e10a67e77205f40278225763823370b7"
    }
  ]
}
```
