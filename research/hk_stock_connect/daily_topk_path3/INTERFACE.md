# HK-012C 隔离前瞻工程接口

## 排名

`hk_daily_topk_mvp_v1.py --input <JSON 或 JSON.GZ> --input-sha256 <独立校验> --signal-date <日期> --mode <模式> --output-dir <空目录>`。输入 `hk_daily_topk_mvp_input.v1` 包含 `signal_date`、升序官方通道 `sessions`、官方 `calendar` 来源与 SHA、按日期的 `universes` 和分日代码 `bars`，可另附 `diagnostics`。盘后归档演练显式启用 `CONTRACT_DRYRUN_BEFORE_T0`，不赋 T0、不输出正式台账、不计入效果确认。

正式 `EOD_CLOSE` 另需独立固定 SHA 的 `--freeze-proof`（`hk_daily_topk_freeze.v1`），绑定合同、排名脚本、输入清单哈希、冻结时点和正式 T0。T0 是冻结后首个可证且尚未越过的正式收盘截点。正式日每类输入记录按有出处的发布时间、首次见到、验证完成及其最大值核算。横截面与当日 Top-3/5 写入 `ranking.json`，正式 Top-5 中仅证实普通股类别的条目写入观察用 `ledger.json`。

`universes[D]` 为该日完整官方证据，包含 `source`、`sha256`、`complete` 及 `rows`。每条行包括 `ticker/sh/sz/effective_from/effective_to/sfc_gate/suspended/adjustment_status` 及可选 `board_lot/instrument_class`。权限值为 BUY_SELL、SELL_ONLY 或 NOT_LISTED，停牌缺证留 null。每条 `bars` 包括 `date/ticker/open/high/low/close/amount/volume/return_state/adjusted_return/return_source_sha256`。本地只有真实原始价时，需有逐日无公司行动证明才可用 `VERIFIED_NO_ADJUSTMENT`。证明不存在时填 `UNAVAILABLE`。日期各自计算市场收益篮子，缺该日完整可买池或价格/公司行动证明就保留空值。MVP 标签一律 UNVALIDATED，统计暖机 WARMUP_PENDING。

## 快照

`hk_daily_pit_snapshot_collector.py --manifest <JSON> --manifest-sha256 <独立校验> --asof <目标日期> --output-dir <单日采集父目录>`。清单 `hk_daily_pit_manifest.v1` 的 `items` 每项为明确官方服务及其允许的 HTTPS `source_url`。本地重放选 `mode=LOCAL`，给出原件路径、原件 SHA、原获取/验证回执的 SHA、实际已证时间及解析版本。归一化记录必须有当日内容证据。非日线报价的本地条目须明示 `source_asof_date` 与 `source_asof_verified`，并由清单证据持有方校验官方原件。交易所最新页未证实事件日期时，只存原件和 UNAVAILABLE。

新抓取选 `mode=HTTPS`，显式 `--allow-official-fetch`，无需提前知道首次接触原件 SHA，由采集器记录实际账本。每采集目录、每日期只允许一次外部批次，含失败响应和退避重试的应用层实际响应体上限为 35,000,000 字节，关闭重定向。后续只可重用已经见到的本地原件。HTTP Date 和 Last-Modified 入账为未验证元数据，不冒充数据发布时间。

每代不可变地独立保存 EOD_CLOSE、EOD_LATE、AFTER_EOD_LATE、UNVERIFIED_AVAILABILITY。没有完整三时钟就留 `available_at=null`，即使实际接收已跨 23:59，可证明晚到下界时仍不影响早版或正式入模。十大榜外 NOT_DISCLOSED 需十个已证榜内代码和完整性证明。未发布/获取失败为 UNAVAILABLE，已验证数字零为 VERIFIED_ZERO。HKEXnews 存量标 T_PLUS_2_INVENTORY_NOT_FLOW，SFC 周期日与实际发布日分开。

## 回填 v2

`hk_paper_ledger_backfill_v2.py --ledger <原JSON/CSV> --ledger-sha256 <独立校验> --evidence <JSON> --evidence-sha256 <独立校验> --asof <日期> --output-dir <空目录> --mode <模式>`。正式 `FORMAL_PAPER_TRACK` 分批接收旧待观察台账或上述新 MVP 台账，日历及已收盘逐日行情沿用已验收的 HK-012B 证据合同。02643 旧档校准使用 `CALIBRATION_CASE_ONLY --instrument-class ORDINARY_EQUITY`，严格限于首个实际已收盘的 D+1，不进入正式效果样本。两种模式均原子写入相同列的 `observations.json/.csv` 与 `backfill_report.json`。

分母为 ENTRY_BENCHMARK，H1 仅诊断。固定 `2%/5% × H2/H3/H5`，使用入场日期适用的 HKEX 普通股价位表。日线触达以最高价大于等于目标价，假设收益另报，QUOTE_SUPPORTED 固定 UNVERIFIED 且成交为空。未满观察期格保留 IMMATURE，停牌不补价，缺日不跨越。跨日总回报须有真实公司行动覆盖、只计入 D+1 开盘后已验证且无重复的 HKD 现金分红，已全收益调整的价格不得再加分红。价格触达保留原价证据，费用缺失或超时不能补造参考净值。
