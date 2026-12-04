# HK-012B 前瞻纸面回填

输入仍是 HK-012A 原始待观察台账，支持同合同的 JSON 行数组或 CSV。有效输入行的身份为 `PENDING_D1_OPEN`、冻结观察档位和止盈比例、SFC `NO_ACTIVE_MATCH`，以及全部统一的正式或回放入账来源。每个输入文件需从可信证据持有方取得独立 SHA-256。程序读取原件，每次用同一原台账与包含完整已确认历史的证据重建结果，输入字节保持原样。

## 运行

```text
PANEL_PYTHON -B hk_paper_ledger_backfill.py \
  --ledger <原待观察台账.json 或 .csv> --ledger-sha256 <原件 SHA-256> \
  --evidence <日历及逐日证据.json> --evidence-sha256 <证据原件 SHA-256> \
  --asof 2026-12-04 --output-dir <HK 隔离运行内空子目录> \
  --allow-sample-preview
```

末项只用于回放，正式入口省略。回放必须使用 `mode=SAMPLE` 和 `OFFLINE_REPLAY_SAMPLE_ONLY` 行，输出 `sample_backfill.json/.csv`，始终带 `SAMPLE_D1_OBSERVATION` 和 `eligible_for_formal_statistics=false`，推进范围仅 D+1。正式必须是 `mode=FORMAL` 与 `COMPLETE_DATED_PAPER_SCAN` 行，输出 `paper_backfill.json/.csv`。正式标识证明资料来源符合正式扫描合同。统计时还应按 `forward_status`、`observation_status` 和可用指标筛除未成熟或缺证观察。两种模式写同列 JSON、CSV 及 `backfill_report.json`，完成后原子发布到空目录。本地硬闸或落盘失败退出 3 并保留既有输出和输入。

## 证据形状

| 字段 | 约束 |
|---|---|
| `schema, mode, asof, observed_at, ledger_sha256` | `hk_paper_ledger_observation_evidence.v1`、SAMPLE 或 FORMAL、截至日期、带时区采集时刻、原台账文件 SHA |
| `ticker_lanes` | 字典，逐五位代码对应已获验证的 `SH` 或 `SZ` 官方通道，可同时包含两者 |
| `calendars` | 每通道 `source/sha256/covered_from/covered_through/complete/sessions`。来源为官方 URL，SHA 为原证据字节哈希，日期为 ISO。交易日严格递增、覆盖 D 至截至日期，并确认 D 是该代码所属通道的交易日 |
| `quotes` | 逐 `date/ticker/status/open/high/low/close/source/source_sha256/observed_at`。同代码按日期递增，TRADED 需要价序一致的正数 OHLC，SUSPENDED 仅在有证据时使用且各价留空。可用来源为官方 URL 或受管 V4 Reader 的 `V4_READER_HK:<generation>`。观察时点至少为香港报价日 16:10，可在之后补采，不能超出证据采集时点 |
| `fees` | 缺可靠费率填 null。可选 HKD 比例参考载明 `convention=PROPORTIONAL_SOUTHBOUND_REFERENCE`、`excluded_nonproportional` 和各段 `effective_from/effective_to/buy_rate/sell_rate/source/source_sha256`。生效截止日为排他端点，可空。费率为小数比例，入场和估值分别查日期，不能外推已过期费率 |

两通道均适用时取已确认的官方通道日并集。D+1 是 D 后首个已收盘且有通道日证据的日子。交易日历以外或未来行情会被拒绝，报价缺失只更新已确认的连续前缀。D+1 已确认停牌标记跳过，后续确认停牌消耗对应通道日且不生成新价格。若期限最后一天确认停牌，保留已有状态并记录到期缺平仓代理价，不用后续价格替代。止盈按整日最高触及固定限价代理优先于同日到期收盘，退出后不吸收后续行情。

`ret_close_pct/mfe_pct/mae_pct` 是百分数数值，价格为 HKD。盘中极值来自完整日线，无法确定触价前后顺序。授权比例参考净值为 `(mark*(1-sell_rate)/(open*(1+buy_rate))-1)*100`，省略清单所列非比例项，无需假定份额或资金。缺费率或任一估值日期超出验证区间时净值为 null，原始价格和涨跌幅维持可用。
