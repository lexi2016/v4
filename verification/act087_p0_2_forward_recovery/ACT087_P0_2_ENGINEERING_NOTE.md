# ACT-087-P0-2 前瞻记录器 V1.1

V1.1 是独立研究候选版，复用经 SHA-256 校验的 V1 代码做双臂信号、候选排序、纸面账本推进和原始执行证据校验。CORE 和 STRICT 均沿用 EXIT_1_T10。测试使用合成行情、合成交易日与合成 V1/V1.1 SQLite 文件。交付 ZIP 的 MANIFEST.json 固定交付字节。可运行的 release JSON 则需独立签发并由操作者从可信渠道取得预期 SHA-256。本包未代签运行文件，也未启用 V1.1。

## 初始独立版

下面的 `launch` 包装仅供复核后的获准运行。开发与测试无需调用真实 Reader。工作区须含原 ACT-086 源码和依赖，使用冻结 Python 环境。

```sh
launch() {
  "$PANEL_PYTHON" verification/act087_p0_2_forward_recovery/run_act086_forward_paper_recorder_v1_1.py "$@" \
    --repo "$APPROVED_REPO" --owner "$APPROVED_V4_OWNER_REPO" \
    --interface "$APPROVED_V4_INTERFACE" --contract "$V1_CONTRACT" --v1-release "$V1_FREEZE"
}
launch prepare-release --release "$V11_RELEASE_JSON"
launch initialize --release "$V11_RELEASE_JSON" --release-sha256 "$APPROVED_V11_SHA" --ledger "$NEW_V11_SQLITE"
```

先独立核对候选 release 文件，再以批准 SHA 创建新的 V1.1 SQLite。初始化使用独占新路径，日常 `record --session YYYYMMDD` 只接收当日签名交易日、上海时间 15:30 后的规范数据。对同日同来源重复运行只返回既有记录。所有命令使用当前签名的 `--release`、`--release-sha256`、`--ledger`。`verify` 打开只读数据库并验证全链。

## A 追加恢复

在 V1.1 库已产生 HOLD 的日期，用 `recover --request-json "$OWNER_LATE_RECEIPT" --request-sha256 "$APPROVED_RECEIPT_SHA" --execution-json "$OWNER_EXECUTION_BYTES"` 追加。补证请求须绑定原缺证哈希、证据来源 SHA-256、公开时间、实到时间与收件凭据，字段见 Schema。双臂必须都可由相同冻结的原机械排名、原广度和已核验前态复算。仍缺日内原始/复权价格、前态未闭合或原锁定截面有效广度未知时保留 HOLD。证据公开时间、原始观察时间、实际到达时间独立验序。

每个补证节点存原始证据字节、来源清单、原候选及结果哈希、原缺证回执引用和统一账本前哈希。先补早日，再补后续受阻日。账本下一记录引用有效的恢复节点，同时永久保留每个旧 HOLD 和迟到补证标记。恢复重建不签发历史可执行时点。代理状态只用于连续纸面记账。

## B 跨年续链

正式接入 V1 历史表须另行批准。合成验收使用同一入口读取独立离线 V1 SQLite 快照。获准后先由数据所有方提供无 WAL/SHM/回滚日志的快照和独立的快照/末记录 SHA。使用下列命令引入此前缀，目标仅可为空的、另行初始化的 V1.1 库。原字节从只读 immutable 连接读取，原回执作为独立来源留存。旧库人审表仍由原件保存。

```sh
launch adopt-v1-snapshot --release "$V11_RELEASE_JSON" --release-sha256 "$APPROVED_V11_SHA" --ledger "$NEW_V11_SQLITE" \
  --legacy-snapshot "$AUTHORIZED_OFFLINE_V1_COPY" --legacy-snapshot-sha256 "$APPROVED_OFFLINE_V1_COPY_SHA" \
  --legacy-tail-sha256 "$APPROVED_V1_TAIL_SHA"
launch prepare-release --release "$V11_RELEASE_JSON" --release-sha256 "$APPROVED_V11_SHA" --ledger "$NEW_V11_SQLITE" \
  --new-release "$NEXT_RELEASE_JSON" --official-calendar-json "$APPROVED_CALENDAR_JSON" \
  --official-calendar-sha256 "$APPROVED_CALENDAR_SHA" --official-calendar-doc "$SSE_DOCUMENT" --official-calendar-doc "$SZSE_DOCUMENT"
launch prepare-handover --release "$V11_RELEASE_JSON" --release-sha256 "$APPROVED_V11_SHA" --ledger "$NEW_V11_SQLITE" \
  --new-release "$NEXT_RELEASE_JSON" --new-release-sha256 "$APPROVED_NEXT_RELEASE_SHA" --handover-id "$APPROVED_HANDOVER_ID"
launch handover --release "$V11_RELEASE_JSON" --release-sha256 "$APPROVED_V11_SHA" --ledger "$NEW_V11_SQLITE" \
  --new-release "$NEXT_RELEASE_JSON" --new-release-sha256 "$APPROVED_NEXT_RELEASE_SHA" --request-json "$APPROVED_HANDOVER_BODY_JSON" \
  --handover-body-sha256 "$INDEPENDENTLY_APPROVED_HANDOVER_BODY_SHA"
```

官方日历 JSON 须由操作者对照双交易所公布的原始文件核订，并包含来源、公开时间、文件 SHA 与逐会话清单。构造命令验证两份证据文件实际字节与清单 pin。续链校验只能向原日历严格追加次年交易日，保留原始 20 个信号日、序号及机械合同和原料锚。需 12/31 末完整有效双臂状态，与传入审批正文中的现金、持仓含基准与剩余交易日、挂单、退出待单、末日与原有效/原始账本哈希精确闭合。复核新的日历与 `prepare-handover` 输出的 `body` 后才授权 SHA。后续以新 release SHA 使用同一 V1.1 新库。回滚操作由后续签发流程处理，保留所有已落节点。

## C 执行证据与风险

候选、尝试开仓、持仓或退出各按臂和股票落字段。候选意图形成时间是原记录时间，首次合法时间为计划的下个 09:15 提交窗口。到期退出的 14:57 是固定到期的收盘集合竞价窗口。实际或有据模拟成交时间只取独立提供且通过时序校验的 `simulated_fill_at`，成交观测时钟本身仅作证据时间。仅存在 Book 代理买卖时写 PROXY_RESEARCH_ONLY，实际成交时间、实际整手数量和价格保留 UNKNOWN/null。手续费估算仅对已验证开盘订单，以预先可用的原价 × 委托股数 × 冻结买入费率计算。

阻塞天数计算有确认的 SELL 受阻交易日，缺证日不推断新增天数。未退出风险按同一持仓保留最早触发时点，披露剩余股数、标记价值、最差浮亏与卖向待退市值占剩余持仓比例。连续 HOLD 保存末次已知代理暴露并标明陈旧。成交、资金和结转始终是代理记录，真实资金额、订单和成交未获确认。

## 合成验收

原 V1 9 项按固定源码哈希执行，新增 T10–T14 覆盖继续缺证、顺序追加恢复、实际 V1 格式合成旧库跨年冒烟、非法签名与日历拦截及三时点和 T+10 受阻落盘。用本批 `SYNTHETIC_ONLY.sb` 禁止网络、真实数据及历史成果目录读取，并只允许合成临时目录和本批目录写入。复现路径与结果见机器报告。
