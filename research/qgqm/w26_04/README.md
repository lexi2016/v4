# W26-04 · 最后一次 legacy60 机制验证

预登记见 [PLAN.md](PLAN.md)。结果 HOLD，主候选不能冻结。只用 W26-03B 对应的 60 股 2010–2016 日终代理和旧代码，评价 2014–2016。读取父级冻结源并核验输入摘要。输出列除 pp（百分点）和元外，收益、回撤、仓位、浮盈为比例，换手 turn3 为百分数。

## 复现

在本目录设置绝对路径。PATHS 指 W25-02A 的 paths.json，PRIOR 指 W26-02 的 run1，REF 指 W26-02B 的 b2，FEATURES 指 W26-03 的 eod3/legacy60_eod_features.parquet，PREV 指 W26-03B 回签的 b2，OUT 须为不存在的目录。

```sh
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
"$PANEL_PYTHON" -B test_w2604.py
"$PANEL_PYTHON" -B run04.py --paths "$PATHS" --prior "$PRIOR" --ref "$REF" --features "$FEATURES" --prev "$PREV" --out "$OUT"
"$PANEL_PYTHON" -B verify_results.py "$OUT"
```

- entry 和 turn_trades。proxy 为原代理，real 为 W26-03B 足三根，wave 为修正后 1–3 根。三组中 proof、turn3 和 n_yang 都标示当时修正后的证据，便于同股同日比较。只有 wave 用该证据交易。−1 表示无启动阳线或不在波段，−2 缺失，0 超限或等号，1 通过。
- portfolio 与 positions。原代理 All_I，R 恒定 RUNNER，G 仅禁弱开，E 弱时切 FULL，fast 在 G 上原 II 退潮主动全退，res 改为残差 II。tilt 在 G 上按残差 II 和筹码加一份，joint 在 res 上同法加一份。相同股票执行原一份账户成交路径，按单位同比增减。每日现金须覆盖次日所有买入与恢复委托含拒单。归因以每股初始十万加实际累计盈亏为分母，额外风险资金借用组合未投入现金，个股分组收益用于归因。无杠杆。组合真实分母为六百万。weak_II 标记原 II，weak_resII 标记残差 II。
- weak_days、weak_trades 为 30bp 原 E 的逐日及逐笔记录。净值按已付费用及收盘盯市，卖出日只记开盘结算。green_to_red 含曾盈利后首次非正结算，first_below_white 记录首次收于白线下，s1_lag 包含跨越强弱状态的交易日。overnight_pp 含复牌跳空。交易重合的固定开仓影子账 fixed 仅用于归因，未重新分配本金。
- random_draws 的 shuffle 是 199 个整股残差标签错配，equal_count 是固定退出和季度笔数的事后随机加权。随机尾比为大于等于候选次数加一除以 200。不是等风险对照。receipt 中配对检验用于描述。run04.py 失败返回非零并对新运行目录留存 failure.json，重复目录拒绝覆盖。验后只读检查 verify_results.py 独立于回测，不计入回测启动源码清单。

## 本轮核对

首跑在旧 E 的恢复单检查处停止。恢复是原生行为，允许之前减仓后重新买入。已将恢复本金纳入现金预留，并在 verify_results.py 覆盖成交和拒单。正式第二次运行复现旧 E 及原换手对照。没有另选参数。结果目录只存汇总与回执，逐日行情、实际交易路径和随机明细保留在本地。
