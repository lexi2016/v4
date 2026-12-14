# QGQM-W25-01A 研究交接

本目录仅用于隔离研究。现役项目不依赖此目录。两份 DEV 切片不可用作正式面板。W25-01A 永久停止 extra287 的任何后续读取；留给另行授权的 W25-02。导出脚本只作留档，不是重放入口。

## W25-02 组装接口

使用 PANEL_PYTHON 3.14.6、-B、PYTHONDONTWRITEBYTECODE=1。冻结 qgqm_adaptive_ops.py 的 SHA-256 为 7ceef1cc11309c0c846efcd17e6972005cb4a9bafafa75682515785d2c146042，需事先校验并放入 PYTHONPATH。配套 numpy、pandas、pyarrow，图册另需 reportlab、兼容 Pillow 与中文字体。所有接口仅生成研究数据。禁止依赖未来事件标签。

1. 对已授权的 legacy60 输入，传入固定路径、冻结哈希和实际代码白名单给 load_dev。对单股升序有效日调用 dev_symbol，或对原始独立切片调用 causal_prices。成交额元、成交量股，手数调用须显式传 lot_size=100。缺参考前收或 VWAP 越界立即拒绝。停牌行从指标序列排除，账本保留交易日时钟。
2. 分段后取冻结 A2 的 compute_base_primitives。对每段调用 w23_reference.personal(seg, p) 获取 old、ready 和三项滞后指纹，再调 P1_DUAL_CLOCK_HYSTERESIS(old, p, reference_red(p))。颜色 0 黄、1 绿、2 橙、3 红、-1 未就绪，消费时另与 ready 相交。中性消融用 w23_reference.neutral 单独生成买点。勿把 P1 的结果倒灌本轮固定入场对照。
3. 对候选退出特征调用 s1_signals(p, e) 获取 runner_ok 和 runner_break。white_break 为收盘严格跌破白线。三列按日历对齐到 SleeveInput，均须布尔型。s1_any 和 fangmaifei_score 来自同版本 A2。传入 raw_open、ref_prev_close 和小数限幅，明确已知小盘硬清、停牌、退市、止损和卖出流动性证据。使用 verify_dev.sleeve 时需注意该适配器只针对研究输入，默认 10% 和队列日期并集，不具备真实逐日状态认证。
4. run_swing(sleeves, calendar, policy, fee_bps) 可选 NATIVE、FULL、DEFENSIVE、RUNNER。首个合格 S1 发起减半，成交前遇硬退出可升级，成交后 RUNNER 仅跟随白线及账本硬止损，DEFENSIVE 额外响应后续派发。保持单笔一次减半和关闭回补。deferred_bars_total 仅为已完成全清延迟之和，deferred_sell_bars_total 包含所有卖单受阻日。信号收盘至成交的不利差额不代表可实现的反事实成交价。

## 复现范围

工作目录需有独立 evidence 子目录。W23 和 W24 环境变量分别指向冻结材料，W23 清单的 roots 指向只读输入。先验证当前文件身份和沙箱路径。研究进程拒绝网络、所有 FULL_01 年度源、extra287、封存文件及 W22 混合表。不要把旧沙箱的可写路径原样用于新目录。仅用已有单队列文件及导出回执，禁止再次拆片。无权读取原材料时只能跑合成套件。

```sh
export PYTHONDONTWRITEBYTECODE=1
"$PANEL_PYTHON" -B test_stage_b_portfolio_ledger_v2_3.py --out-json W25_01A_LEDGER_PASS.json
"$PANEL_PYTHON" -B test_w25.py
# 以下仅限已授权的新隔离环境，输出到独立目录
sandbox-exec -f evidence/research.sb "$PANEL_PYTHON" -B verify_dev.py canary
sandbox-exec -f evidence/research.sb "$PANEL_PYTHON" -B verify_dev.py legacy
sandbox-exec -f evidence/research.sb "$PANEL_PYTHON" -B verify_design.py canary
sandbox-exec -f evidence/research.sb "$PANEL_PYTHON" -B verify_design.py design
```

atlas.py 只读计算生成的局部图形证据。report.py 还需要本轮独审摘要与 test_w25b.log，不应将本轮独审移作其他版本的审查。原始 W23、W24、A2、V2.2 都没有改动。Git 仅包含研究脚本、精简结果和文档，不含行情、订单、账号或共享路径。使用完成后由 owner 审查退出条件，不自动删除、部署或合并。
