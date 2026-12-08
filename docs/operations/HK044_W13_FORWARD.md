# HK-044 W13 港股通前瞻账

适用范围从 2026-12-09 港股通服务日开始。孤立运行目录保存三本独立 PAPER/MODELED 资金账和一本 WATCH_ONLY 雷达事件账。配置指纹绑定账本实参、策略来源、报价合同、脚本和 V4 Reader。启动前核对 HK-043、HK-041 和 HK-046 的配置与规则 SHA，结果使用独立账本事件序号跟踪。

## 开账与校验

从仓库根运行，`HK044_RUN` 指向本批受控运行目录。首次 `init` 创建四个 SQLite 文件。验收 `inspect` 检查完整性、各账独立身份、初始资金、冻结 SHA-256 和事件数。参数、源码或受管 Reader 变化时须用新的冻结标识和账本目录。保留原账作为历史证据。

```sh
"$PANEL_PYTHON" -B -m ops.hk044_forward --ledgers "$HK044_RUN/ledgers" init
"$PANEL_PYTHON" -B -m ops.hk044_forward --ledgers "$HK044_RUN/ledgers" inspect
"$PANEL_PYTHON" -B -m ops.hk044_forward --ledgers "$HK044_RUN/ledgers" source-check
"$PANEL_PYTHON" -B -m pytest -p no:cacheprovider -q tests/test_hk044_forward.py
```

`source-check` 分阶段列出已登记的签名接收端。当前冻结的市场接收端注册为空。已有 V4 约 09:20 预开参考与盘中分钟线的行情身份均与最终 POS、可执行深度不同。市场包使用配置登记的接收端 Ed25519 公钥校验完整内容，并校验原始证据 SHA。任何获 owner 核实的市场接收端需要正式锁定新版本。

## 冻结与阶段时钟

全部时间当天 HKT。收盘后运行 `capture_public` 的 `report`、`sfc` 与 `roster`，分别保存实际港交所收盘、SFC 公告与沪深名单回执。后续 `postclose` 从显式输入调用有界 V4 Reader，校验公开报价、两日结算前后日期、港股通资格和相关日历。带 `--ledgers` 时落盘 D-1 事件与 S1。原始 2026+ 历史封存分区与历史重跑排除在入口之外。仅使用当前服务日的实际收盘及现有 V4 受管滚动投影。历史妖性字段使用签名冻结的 HK-034 事件窗，截至 2025-12-31，缺失保持 UNKNOWN。

- 09:22:00–09:22:59 通过 `auction --session ... --night-packet ... --packet ... --proof ...` 锁定实际收到的最终 IEP。缺源、缺 IEP、缺参考、迟到和非法时钟有独立状态。策略 gap 以 D-1 策略收盘计算，另存交易所前收、POS 参考价与 POS gap。
- 09:31:00–09:31:59 通过 `entry` 读实收卖盘。冻结最大新鲜度五秒。深度逐价档、整手、含费、按冻结排名生成纸面成交。entry_delay_bps 相对最终 IEP 计算。
- H3 从入场服务日计为第一日。计划退出在 15:59 前冻结意图。15:59–15:59:59 的连续竞价买盘走 `exit-cts`，16:08–16:10 最终 CAS 可执行对手盘走 `exit-match`，只处理余量。缺有证深度的份额继续占用头寸并在下一服务日再排退出。已有同日退出款进入当日收盘现金，次日才可用于入场。
- `close` 在收市后封存当日 NAV。无已核实的最终持仓标记时 NAV 保持 UNKNOWN。影子账按前一服务日收盘 NAV 的 12% 或 20% 分配，(1,000,000) 港元为首日权益。不可确定同一证券是单腿还是双腿时冻结该次排名风险。
- `radar-outcome` 以开盘后已证连续成交路径计算开盘至盘中最高和收盘的涨跌。竞价前变动与盘中路径独立保留。S2A 与 S2B 原各自名次保留，并集按代码去重，将标签和未知结果分别入账。
- 各阶段可用 `--no-source` 记录本机缺源。共享阶段的三本纸面账原子提交。 `--lane paper` 与 `--lane radar` 可分别冻结或排查同一阶段，覆盖输入变更须留待下一个有界运行。

资金上限含已建模的港交所和法定费用。单票综合四舍五入，印花税向上进位至港元。券商收费未纳入。成交状态属于纸面模拟。只有已核实资格、盘口、时钟及整手证据可入账。普通连续竞价盘口与 CAS 残量来源独立验证。

## 本地产物管理

阶段成果、测试日志、冻结回执与封存验签由 HK-044 owner 保存在本批运行目录。成功的可再采集临时 HTTP 原文按 7 天观察期复核，未决、失败、暂停与交付证据继续保留。原数据、署名回执、账本、代码、配置和原 SHA 不在该临时清理范围。当前运行目录写入上限 64 MB，证据 ZIP 和摘要各遵循单件 9 MB。阶段入口使用 0 表示正常结果和明确 NOOP，真实输入或执行故障返回 2。

公开证据入口

- [港交所竞价及连续交易时段](https://www.hkex.com.hk/Global/Exchange/FAQ/Securities-Market?sc_lang=en)
- [港股通准入名单](https://www.hkex.com.hk/Mutual-Market/Stock-Connect/Eligible-Stocks/View-All-Eligible-Securities?sc_lang=en)
- [香港证监会股权高度集中公告](https://www.sfc.hk/en/News-and-announcements/High-shareholding-concentration-announcements)
- [港交所最小报价单位](https://www.hkex.com.hk/Services/Trading/Securities/Overview/Trading-Mechanism/Reduction-of-Minimum-Spreads?sc_lang=en)
- [香港结算股票交收费](https://www.hkex.com.hk/News/Market-Communications/2025/250221news?sc_lang=en)
