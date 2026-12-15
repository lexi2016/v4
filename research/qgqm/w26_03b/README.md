# QGQM W26-03B · 三组开发集诊断

研究 HOLD。以 [预先登记的比较](PLAN.md) 为准。输出的 summary、changes、bands、size、quarter 和 checks 为汇总，trades 逐笔数据只留本地。费用为单边基点，比例列小数表示，后缀 pp 为相对初始 600 万的百分点。年收益沿用上一年末净值。各模型独立持有 60 个 10 万账户，仓位为空时保留现金。

## 本地复现

在本目录用原冻结版输入设置绝对路径。PATHS 指向 W25-02A 的 paths.json，PRIOR 指向 W26-02 的 run1，REF 为 W26-02B 的 b2，FEATURES 为 W26-03 的 eod3/legacy60_eod_features.parquet，OUT 为不存在的输出目录。

```sh
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
"$PANEL_PYTHON" -B test_w2603b.py
"$PANEL_PYTHON" -B study.py --paths "$PATHS" --prior "$PRIOR" --ref "$REF" --features "$FEATURES" --out "$OUT"
```

- proxy 是原 LOCKUP_WAVE_PROXY。real 只换成足三根的日终普通换手判据。trades 的 proof 用 −1、−2、0、1 分别表示未满三根或不在波段、缺数、换手超限和通过。按股票与信号日配对，后续开仓仍受仓位占用影响。原生 W25-01B 认证函数可在不足三根时放行，本实验单独实现足三根的判据。未检验不足三根放行版本。
- R 不择时且恒定 RUNNER，G 仅禁弱市新仓，E 禁弱开且弱市所有旧仓用 FULL，D 禁弱开且仅 II 类或市值下半区旧仓用 FULL。FULL 是原 S1 退出策略，适用完整原退出逻辑，不等于变弱时强平。强弱与股性取前收盘已知状态。summary 始终按原类别归因。
- size 固定原 All_I E 账户，只改变统计标签。dna=0 合计，1/2 表示按指定 dimension 分类。balanced 每日各取大小市值层组合收益的 1/2，不代表实际成交贡献。carry 为区间期初已持仓市值占比均值。quarter 中点估计与删块残差的相关性和 EB 后排名相关性分列。summary 的 resid 才重新用残差画像交易。
- bands 锁定信号日分档，逐笔从入场前一日净值到退出日或期末。mean_trade_dd 为每笔自身回撤的均值，dd 为将该档实际逐日净损益计入原 600 万后的回撤，未知单列。交易跨策略重复，不能将所有行合并作为独立观测。
- checks 的 p_one_sided 是按日净收益差中心化的单侧区块检验，另留学生化版本。仅作复用开发集诊断。按研究合同不自动重试，不覆盖旧目录，失败为非零退出。无定时入口及 NOOP。
