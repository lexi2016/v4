# W5-R01 研究队列

`runner.py` 只消费已发布并可按 SHA 验证的 W3-P0 同锚日增量与同日 V4_DUALCORE 研究意图。W4 复用原字节参数和实现，输入路径与 SHA 来自原合同。历史审计及 Day0 样例不写自然影子记录。V4 端口和 broker 不在运行路径内。

## 输入

- `r09_lock`、`market_manifest`、`routing` 绑定已签 R09 锁和 SH/SZ 20 年底盘。
- `continuations` 载入从底盘末日下一场起连续的日回执，每项为 `path,sha256`。收盘后生产者先发布日基础报价、共同池、市场宽度/档位和复权桥。接口沿用 W3-P0，增量日期必须覆盖到计划入场日前一个市场交易日。
- `incumbent` 为该信号日已发布的 W3-P0 V4_DUALCORE 意图，含 `path,sha256`。意图必须绑定原 W2 策略标识，并给出两个子腿的票池和每票权重。
- 2027 会话在正式交易所安排发布后经 `official_calendar_extension` 的 `path,sha256` 引入，登记官方来源和验收证据，首次使用将日期清单和 SHA 追加锁定到影子账本。缺输入时只登记失败或明确 NOOP。

## 命令

使用项目 `PANEL_PYTHON` 环境。在合同同级的 `shadow_ledger` 路径执行 `snapshot --entry YYYY-MM-DD` 和收盘后 `observe --entry YYYY-MM-DD`，共同传入 `--inputs`、`--contract`、`--contract-sha256`、`--ledger`。以实际 Asia/Shanghai 系统时钟自动登记，最迟在 09:15 之前计算结束并冻结，计划开盘时刻为 09:30。原记录已存在会返回 NOOP。无须开启服务。

锁定从 2026-12-09 起连续 60 个市场交易日。之后再留十天只读缓冲排序，禁止新开仓。到第 60 个入场日的 H10 计划退出日收盘且报价可用后，用相同四项路径参数执行 `settle`；输出到该账本 `_settlement/REVEAL.json`。截至 H10 的延期退出、尚有持仓和缺失列在回执。更正用 `correct --entry ... --supersedes ... --note ...`，原始信号及验收资格维持。

## 收尾

固定路径的账本、冻结合同、运行回执、待重试或失败证据按研究记录保留。测试临时目录随测试进程释放。无常驻服务注册，无市场数据持久副本。
