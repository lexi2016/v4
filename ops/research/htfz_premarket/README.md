# 沪深比例 QFQ｜193 离线前向

该入口用于冻结模型研究。数据口径为 `PROPORTIONAL_QFQ_SH_SZ_RESEARCH`，市场为 SH/SZ，PIT 未认证。原始榜可独立于市值代理生成，研究观察榜按总市值代理、20 日均额和静态 ST 状态过滤。输入日期缺签或身份不符时，入口以非零退出码关闭，不颁发有效冻结表。

使用现有 `PANEL_PYTHON`，把两个示例配置复制成工作配置并填写已有权威输入路径。配置包含比例 QFQ 物理分区及 SHA、交易日历、日增量签收目录、冻结 True-192 原始依赖、117 槽模型中的活动分裂特征和回归金样。三线配置还绑定既有双核离线引擎。外置路径和 SHA 由使用方从签收材料登记，原研究档案和模型不复制到 Git。

```sh
"$PANEL_PYTHON" run_v193_daily_prop_qfq_infer.py --config v193_prop_qfq_config.json --date 2026-10-15 --output verify
"$PANEL_PYTHON" run_v193_daily_prop_qfq_infer.py --config v193_prop_qfq_config.json --date 2026-12-09
"$PANEL_PYTHON" run_htfz_line_premarket_3leg.py --config premarket_config.json --date 2026-12-09 --dry-run
```

把本地 10/15 回归回执和 193 配置的 SHA 填入三线配置后再运行三线。10/15 要求共同域 25/25、Top5 5/5、Spearman 1。12/09 双核 10 行子集应保持冻结基线原字节，三线输出 15 行。总入口仅接受离线干跑。

配置、运行输出及失败回执存放于获准的研究隔离目录。当前权威面板及调度由现有 owner 管理。交付源码不登记任何定时任务。运行生成的临时缓存沿现有工作区观察池处理。
