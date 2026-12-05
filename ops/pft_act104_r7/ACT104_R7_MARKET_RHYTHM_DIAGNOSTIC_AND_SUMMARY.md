# ACT-104 R7 真实开发窗准入停机回执

## 1. 基线对照与逻辑边界

任务号 `ACT-104-R7-REAL-DEV-BASELINE-AND-MARKET-RHYTHM-01`。裁决 **HOLD_BLOCKER**。开发窗 CN_A 2020-01-17 至 2025-12-31。

三只预定标的中有两只返回键。实际 Reader 投影通过，入口过滤后 2888 行，日期 20200117 至 20251231，2026+ 下游键行 0。范围仅为标识、交易日期和市场字段。
方案 A 采用逻辑截断。Reader 内部物理解码的 2026+ 行数为 `CANNOT_CONFIRM`，R3、R6 和实证诊断的输入行数均为 0。

| 项目 | 结果 | 直接证据 |
| --- | --- | --- |
| CAND_R3_PURE_ROUTER | NOT_RUN | V4 生产者回执 `pit_certified=false`。CN_A 面板为 as-of 2026-12-04 的 `QFQ_ASOF`，缺逐日可见的复权版本与发布时间。 |
| 共同合格池 | CANNOT_CONFIRM | `is_st_snapshot` 为沿用的 `LEGACY_STATIC_CONTEXT`，限价字段为沿用估计。逐日 ST、停退牌及开盘执行状态未完成同一来源的 PIT 绑定。`predicate_sha256`、`N_common_days` 和客观不足五席日计数留空。 |
| CAND_OLD31_FROZEN_BASE | HOLD_BLOCKER | 已定位的 T5 开发窗评分折为 2022–2025 年、两历史容量池 8/8 文件有路径。2020–2021 缺折。全窗同日同池无法成立。 |
| 40/60bp 3/4/5 日命中率、17 项分态指标、配对 95% CI | NOT_RUN | 共同日历、池和开盘执行准入未完成。 |

## 2. 大盘节奏与极端窗

十个真实前缀锚点执行 0/10。切换滞后、四个极端窗与分年×分态诊断均为 `NOT_RUN`。已核对的日期键证明入口限制，无法据此判定真实路由前缀不变。

## 3. RSI 残差与 R8

缺少已准入的同日票据、开盘结果与市场时点绑定。命中／未命中两组的均值差、SMD 和 R8 单变量结论均为 `NOT_RUN`。
继续研究所需的权威输入为逐日 PIT 复权版本及可见时刻、完整的历史状态与开盘执行证据、共同上市交易日历及明确的信号截点。OLD_31 另需补齐缺折且确认共同池覆盖。

## 4. 产物、边界与清理

本批三个文件保存只读准入证据、机读未执行状态和复现脚本。脚本的 `py_compile` 通过，运行回执记录实际测试命令及退出码。

| 文件 | 字节数 | SHA-256 |
| --- | ---: | --- |
| ACT104_R7_REAL_DEV_BASELINE_RESULT.json | 17660 | `710c20f08d2ad0b36e0830325c9aeb47cb7245f5528076dda1f41e5c08b6eabd` |
| ACT104_R7_RUN_SCRIPT.py | 20067 | `ce86f3e37e201e8372f31be4f1eafc5fee3d3a4d35ba884eaeba5b32fa7ff506` |
| ACT104_R7_MARKET_RHYTHM_DIAGNOSTIC_AND_SUMMARY.md | 3106 | 归零摘要 `3817d0e8fa1e661ee99eef937d9ce531dad67d10c9cee277e5118551b37bc0eb` |

校验本 Markdown 归零摘要时，将表中归零摘要的值替换成 64 个 ASCII 零，再对完整 UTF-8 字节计算 SHA-256。原始字节 SHA-256 由本地分离清单与交付回执记录。

R1 合成 6/6、R3 C1–C4、R6 P1–P5/E1–E5 已有结果沿用，重跑与拟合均为 0。保留第十轮封存状态和 `runnable_real_evaluation=false`、`crown_authorized=false`。临时目录清理后 `residual_bytes=0`。
