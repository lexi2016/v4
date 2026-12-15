# QGQM W25-03 · 个股结构开发试验

只做隔离的历史研究。主计划见 [PLAN.md](PLAN.md)，主试验的九项内容绑定 [freeze.json](freeze.json)。[followup.md](followup.md) 是看过结果后的补充检查。没有在线入口，无下单、调度、部署或写数据源操作。禁止将此开发集作为独立验证集。

## 复现

在本目录运行。需要已批准的 02A 路径配置 `PATHS`、已出具的 02A 归因表 `ATTRIBUTION` 以及新建的研究输出位置 `RUN`。复用相邻的 w25_02a、w25_01a 源码，原始行情与本机路径完全留在获准环境。输入文件名和原字节 SHA 由 w25_02a/pins.json 绑定。各运行子目录必须不存在。参考环境为 Python 3.14.6、pandas 3.0.5、NumPy 2.5.2 和本地现有 Parquet Reader。

```sh
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 OMP_NUM_THREADS=1
"$PANEL_PYTHON" -B test_rules.py
"$PANEL_PYTHON" -B run.py "$PATHS" "$RUN/dev2"
"$PANEL_PYTHON" -B check_profiles.py "$PATHS" "$RUN/dev2" "$RUN/profiles_check.json"
"$PANEL_PYTHON" -B examine.py "$PATHS" "$RUN/dev2" "$RUN/inspect2"
"$PANEL_PYTHON" -B reconcile.py "$RUN/dev2" "$RUN/inspect2" "$ATTRIBUTION" "$RUN/recon2"
"$PANEL_PYTHON" -B reader.py "$RUN/dev2" "$RUN/inspect2" "$RUN/结构复盘.html"
node check_reader.mjs "$RUN/结构复盘.html"
```

- inputs.py 核实先前源码，复用封闭输入校验及原生账本。structure.py 在连续行情段内逐日形成结构和先后关系。habits.py 仅使用已成熟的历史样本，正确、反向与 199 份错配共用候选。accounts.py 计算含现金的组合净值。outcomes.py 在信号冻结后单独生成事件后续表现。exit_tests.py 处理固定入场的退出对照。
- 补充核验由 check_profiles.py 截断四股原历史、examine.py 追溯金砖与核算退出组合、reconcile.py 对回逐股、逐笔与旧事件。reader.py 只渲染结果，HTML 内含用于揭晓的数据，遮挡仅供复盘。DOM 脚本检查显示范围和切换，无浏览器自动化依赖。
- 输出日期前缀为股票信号日，账户流水的 date 才是入场日。收益用小数，pp 是对全部资金的百分点贡献，bp 是逐笔收益变动基点。事件收益不可相加作组合净值。失败保留 failure.json 和标准错误。冻结源码或输入不符即终止。

## 开发裁决

HOLD。2014–2016 的 60 股上，All_Unified、C_match、旧 01B 的波段净收益依次为 1.1228%、1.6090%、4.9373%。个股化对近黄线 B1 和金砖各改变 0 个信号。正确画像两主指标均未超过 199 次错配的第 95 百分位，参与度仅 4/5。单独研究高分半仓仍有价值。详见 [精简结果](summary.json)。没有对其他股票池做任何验证。
