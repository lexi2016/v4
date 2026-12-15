# W26-03　旧股日的真实普通换手和浮盈

按本轮授权沿用 2010–2016 年共享库混股分区。只把原开发名单的特征接到既有决策日。日终历史代理最早次日使用，未把供应商字段标成严格 PIT。没有策略变更或新交易。边界详见 [PLAN.md](PLAN.md)。

## 复现

在同一工作树本目录中用绝对路径设置输入变量。PANEL 为 W25-01A 的 DEV_LEGACY60_2010_2016_ISOLATED.parquet，LOADER 是同版清洗模块，ROSTER 为 W26-01 的 LEGACY60_COUNTS.csv，READER 为 SHARED_A_SHARE_PIT_BASE_02/src/reader.py。沿用现有归档挂载和该 Reader 的原有 pack.stream。PATHS 为 02A 冻结文件配置，PRIOR 为 W26-02 首轮结果目录，WHOLE 为 W26-02B 的 whole.csv。OUT 必须是全新目录。

```sh
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 OMP_NUM_THREADS=1
"$PANEL_PYTHON" -B test_inputs.py
"$PANEL_PYTHON" -B ingredients.py --panel "$PANEL" --loader "$LOADER" --roster "$ROSTER" --reader "$READER" --out "$OUT"
"$PANEL_PYTHON" -B signals.py --paths "$PATHS" --prior "$PRIOR" --whole "$WHOLE" --out "$OUT"
```

## 消费口径

- 复合键 ts_code、trade_date。turnover_rate 用百分数，circ_mv 用万元，holding_ret 是小数。估算筹码成本为 250 根可比收盘按当日换手及之后每日未换手比例加权，再除以权重和。浮盈为可比收盘除以成本减一。遇缺失、超过 30 自然日断档或异常跳变重新累计。只依赖信号日及更早的数据。
- 仅 source_id=0 和同一 Tushare daily_basic 压缩归档原记录。早期共享层遗漏的 2,374 个原键从同日期同代码补回，未覆写共享库。保留 archive_recovery 标志。开仓观测仅以信号日连接。
- 质检将原报换手与成交股数除以普通流通股本比较。绝对差大于 0.01 个百分点时 turn_conflict 为真。原报值和基于原报换手的浮盈仍保留。研究优先读 turnover_rate_checked、holding_ret_checked，缺失时不填零。后者在涉及任一异常换手的滚动窗口为空。
- [覆盖率](coverage.csv)与[信号接入](signal_coverage.csv)是本次汇总，交易明细与特征留本机。账本和门禁未改，不能据字段完整度推出收益提升。
