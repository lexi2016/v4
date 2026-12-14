# 千股千面 W25-02A　历史损益归因

冻结口径见 [PLAN.md](PLAN.md)。该离线诊断仅接受经批准的同一份 legacy60 物理切片和冻结的参考脚本、汇总，禁止在混表、其他股票或封存集上运行。没有现役调用方、自动任务、写回路径或策略参数搜索。需要 Python 3.14、NumPy、pandas、SciPy、PyArrow 及 Node（仅检验阅读器）。本次已验证的环境为 PANEL_PYTHON 3.14.6、NumPy 2.5.2、pandas 3.0.5。

在本目录使用命令。PATHS 是本机映射文件，每一个键与 pins.json 相同，值为对应文件的绝对路径字符串。只允许已批准分片的真实路径，文件名和内容必须匹配。RUN 是隔离的输出目录。权限与用户路径不提交。

```sh
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
"$PANEL_PYTHON" -B test_diagnostic.py -v
"$PANEL_PYTHON" -B canary.py "$PATHS" > "$RUN/canary.json" &&
"$PANEL_PYTHON" -B run.py --paths "$PATHS" --canary "$RUN/canary.json" --out "$RUN/results" --fixed
"$PANEL_PYTHON" -B atlas.py "$PATHS" "$RUN/results" "$RUN/read.html"
node check_reader.mjs "$RUN/read.html"
```

接收单次结果的目录必须不存在。run.py 运行异常签发 failure.json 并非零退出。成功有 receipt.json。无定时入口或 NOOP。验签、季度截点、原值核对失败立即停止。首次三股需全体 60 股的同期无标签截面生成季度排名，仅对三股做交易复现。利用 Python 返回事件只读提取冻结函数的判定向量，结束即解除观察，不替换函数。按交易日逐元素比对门的合取和原始买点、资金代理，以防归因条件与实现不一致。

- frozen.py 绑定 12 项输入并交叉校验校正序列。A 与 D 亦用历史 V2.2 重放，以 V2.3 原生净值对齐。旧版仅在行情缺口处将缺失阶段转整数时会出现 pandas 告警，evidence.py 断言其与停牌掩码相同且没有入场。
- portfolio.py 生成四格交叉、迟滞组合、逐笔资金贡献和信号并集。signals 中包含 P1 独有的机会。位于两版交集的成交以同股同日为键，源仓位的现金余额复利，未平仓按末日估值。交易费后 ret 为小数，pp 为组合百分点。共同开仓先按旧本金算单笔收益率差，再算资金基数差。
- evidence.py、proxy_detail.py 追溯通过与未通过的条件。A_other_blocks 是旧入场在新版被拒的原因，多个条件用竖线并列，进一步分解见 wave25_blocks。P1 在 01B 已处理阶段上调用 01A 的原函数，再由 01B 原生 stage_override 入口消费。沿用此入口的 lock 语义，不对结果追加第二轮阶段覆盖。
- fixed.py 单事件回放允许跨事件重叠。FOUR 与 FOUR4 仅为诊断现金流，余仓硬止损使用 V2.3 同一函数，触发前原生卖出优先。其他退出直接调用账本。FOUR4 中 4% 指收阳且相较前收上涨至少 4%。未做分时择价。fixed_summary 的 better、worse 与 mean_delta_bp 均以各自的 X25 为参照。
- atlas.py 与 reader.html 用于本次特定结论展示，选择 9 个回看案例，HTML 只有事件窗口图和成交证据，无服务依赖。配套测试只覆盖离线脚本与数据，不是浏览器验收。

矩阵见 [summary.json](summary.json)。这是重复使用开发集的研究记录，未验证预演或盲测。阶段 A、B、C、D 四个字母在矩阵内仅指实验组，均未运行项目 Stage B。
