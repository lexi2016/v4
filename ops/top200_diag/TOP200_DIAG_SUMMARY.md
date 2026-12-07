# Top200 历史命中与爆发前画像

两套榜分别按结果日名义涨幅和历史报价可买代理排序。画像是事后标签反查特征，使用信号时点可观察的日线。收益按来回 60bp 计，报价为历史代理。

IS 共 3,407 个交易日，OOS 共 1,192 个交易日，两段分别在终点截尾。总期普查汇总两段可加计数及精确分母，分位及画像保留分段口径。收益、命中率和画像分组均见 CSV。

| 策略 | 状态 | 已观测选股 | 命中 | Precision | Lift |
|---|---|---:|---:|---:|---:|
| B1-60 | R1 | 3880 | 362 | 9.33% | 0.94 |
| PFT-OLD28_R1 | R1 | 3924 | 655 | 16.69% | 1.68 |
| V4_DUALCORE | R1 | 7700 | 1001 | 13.00% | 1.31 |
| B3_OPT | R1 | 0 | 0 | NA | NA |
| B1-60 | R2 | 3982 | 300 | 7.53% | 1.02 |
| PFT-OLD28_R1 | R2 | 0 | 0 | NA | NA |
| V4_DUALCORE | R2 | 3982 | 300 | 7.53% | 1.02 |
| B3_OPT | R2 | 0 | 0 | NA | NA |
| B1-60 | R3 | 661 | 50 | 7.56% | 1.01 |
| PFT-OLD28_R1 | R3 | 0 | 0 | NA | NA |
| V4_DUALCORE | R3 | 661 | 50 | 7.56% | 1.01 |
| B3_OPT | R3 | 643 | 62 | 9.64% | 1.38 |
| B1-60 | R4 | 4043 | 346 | 8.56% | 0.94 |
| PFT-OLD28_R1 | R4 | 0 | 0 | NA | NA |
| V4_DUALCORE | R4 | 4043 | 346 | 8.56% | 0.94 |
| B3_OPT | R4 | 1522 | 185 | 12.16% | 1.34 |
| B1-60 | R5 | 611 | 48 | 7.86% | 0.88 |
| PFT-OLD28_R1 | R5 | 0 | 0 | NA | NA |
| V4_DUALCORE | R5 | 611 | 48 | 7.86% | 0.88 |
| B3_OPT | R5 | 0 | 0 | NA | NA |

OLD28 无冻结原分的历史日期单列来源不可用。B3 使用冻结因子与原日线规则复现，已核对五态计数及存档 DNA 样本。历史 ST 和真实可成交性均未获 PIT 认证。

IS 信号来源覆盖为 {"B1-60": {"available_days": 3407, "signal_stock_keys": 10068}, "PFT-OLD28_R1": {"available_days": 3407, "signal_stock_keys": 3290}, "V4_DUALCORE": {"available_days": 3407, "signal_stock_keys": 13268}, "B3_OPT": {"available_days": 3407, "signal_stock_keys": 1732}}。OOS 信号来源覆盖为 {"B1-60": {"available_days": 1192, "signals": 3440}, "PFT-OLD28_R1": {"available_days": 1192, "signals": 795}, "V4_DUALCORE": {"available_days": 1192, "signals": 4225}, "B3_OPT": {"available_days": 1192, "signals": 466}}。
