# ACT-087-P0-2R1 前瞻记录器 V1.2

V1.2 是另行复核的独立候选，沿用 ACT-086 原合同和已验签的 V1 策略源码。V1/V1.1 文件与原账本不改。两臂仍为 MODE_A_CORE / MODE_A_STRICT_B2 + EXIT_1_T10。当前为纯合成验收，adoption=NOT_RUN，deployment=NOT_RUN。

## 重开核验

每次 `verify`、`record`、`recover`、`prepare-handover`、`handover`、`adopt-v1-snapshot` 或有账本的跨年 `prepare-release`，先检查签发文件与原机械合同和源码 SHA，再在单个 SQLite 事务快照中走全链。重演从合规前态出发，使用该日封存的候选、广度及精确原始 owner 身份证据，由冻结 ACT084 Book 为两臂重新算状态。恢复日和其后正常日比较完整纸面结果及新留痕字段，现金、持仓、挂单、复权基准和已实现累计按标准 JSON 字节精确比对。旧 V1 离线快照只能在空新库形成独立验签的首段，已批准原末哈希处即封口。

`ACT086_V12_TAMPER_RECOVERY_REPLAY` 和 `ACT086_V12_TAMPER_DAILY_REPLAY` 标记补证或日记重演偏差。单靠账本内部哈希副本不足以解除拒绝。恢复原文作为 UTF-8 保留，与曾独立批准的请求 SHA、原始 HOLD 哈希、证据原文 SHA、会话日、规范 manifest、owner 收据、公开与到达时间交叉核验。补证联合写入及每次后续重开均须提供外部批准映射。映射存于账本之外，由独立核签方传递文件及 SHA。映射根格式为 `{"version":"ACT086_V12_RECOVERY_CUSTODY_V1","initial_release_sha256":"<SHA>","requests":{"20261203":"<approved request SHA>"}}`，精确字节约定不作规范化替换。没有映射、映射摘要错误、账本版本不同或补证 SHA 偏差都保持拒绝。拒绝码 `ACT086_V12_TAMPER_RECOVERY_AUTHORITY`。SQLite 不是秘密密钥容器，外部映射 SHA 的信任来自核签方。若核签方或外部批准根本身被替换，内部重演无法独立证明其身份。普通后续日的原始 owner 观察字节继续沿用入账时的外部预告 SHA 和日记链，整体状态比较可以发现单纯的后态伪造。

候选运行签名与交付 MANIFEST 作用不同。使用 `prepare-release` 生成初始 V1.2 候选，独立签发后用 `initialize` 建立独占的新路径。例：

```sh
"$PANEL_PYTHON" verification/act087_p0_2r1_forward_recovery/run_act086_forward_paper_recorder_v1_2.py \
  verify --repo "$APPROVED_REPO" --owner "$V4_OWNER_CODE_ROOT" --interface "$V4_INTERFACE" \
  --contract "$APPROVED_V1_CONTRACT" --v1-release "$APPROVED_V1_RELEASE" \
  --release "$V12_RELEASE_JSON" --release-sha256 "$APPROVED_V12_RELEASE_SHA" --ledger "$V12_NEW_LEDGER" \
  --recovery-custody-json "$INDEPENDENT_CUSTODY_JSON" --recovery-custody-sha256 "$APPROVED_CUSTODY_SHA"
```

`verify` 只读 ledger、合同与冻结计算源码，跳过生产 Reader 接口文件。两项补证映射参数只在库内没有任何补证、且本次不拟补证时可省。补证操作另提供 `--request-json`、`--request-sha256`、`--execution-json`。恢复不重新读取目标历史行情；原冻结广度或补证仍不足时留 HOLD。未来如需承接 V1，应经独立授权后沿新库离线快照入口。跨年正式发布和官方日历依然需要独立批准。

## 订单与成交证据

`signal_intent_ts` 记录确定的信号形成时钟。V1.2 分开 `order_submission_window_start_ts`、`first_legal_matching_ts` 及 `actual_or_simulated_fill_ts`。只在独立的申报、撮合、成交原始证据支持时写对应值。开盘申报窗口 09:15 和法定撮合 09:25、收盘窗口 14:57 和撮合 15:00 分列。连续竞价从相应窗口起，单笔最早合法时刻还受该单实际申报时间约束。法规来源为上交所 2026 规则 2.4.2、3.3.1 与深交所 2026 规则。[上交所规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml) [深交所规则](https://docs.static.szse.cn/www/lawrules/rule/trade/W020260424690713155663.pdf)

缺失证据的时钟是 null，actual_fill_status 为 UNKNOWN。仅有 legacy Book 成交标记时另存 `legacy_proxy_fill_observation`。匹配观测时间仅是观测，独立成交记录确认后才填写成交时点。轮候未成可记录 UNFILLED，但成交时点仍为空。错用申报时点、倒置、跨会话、非法时段与无关联订单拒绝写入，错误码 `ACT086_V12_TAMPER_ORDER_TIMING`。退出观察继续保留已确认受阻日、残余头寸、历史最差浮亏与同向集中度，对仅凭冻结规则推得的退出日期记录 `exit_trigger_proxy_session`。

## 复现

`SYNTHETIC_ONLY_V1_2.sb` 禁网络、禁历史成果与真实账本读取。子进程路由到实际 `verify` CLI，固定的合成 wall clock 由测试进程内部注入，命令行不提供替换实际时钟选项。允许只读原冻结合同/清单来验证真实源码与入口绑定。实际数据、官方 2027 签发、账本接续与部署均不在本轮。原 V1 的 T01–T09 和 V1.1 的 T10–T14 按原源码和测试 SHA 运行，V1.2 的 T15–T18 使用人工构造行情、订单和账本。机器报告列出每项反例的实际结果。

从独立工作树根目录运行：

```sh
env TMPDIR=/private/tmp PYTHONDONTWRITEBYTECODE=1 sandbox-exec \
  -f verification/act087_p0_2r1_forward_recovery/SYNTHETIC_ONLY_V1_2.sb \
  "$PANEL_PYTHON" verification/act087_p0_2r1_forward_recovery/test_act087_p0_2r1_synthetic.py
```

V1.2 另对原 T12 的合成 V1 快照到跨年链和原 T14 的到期阻塞后继续 HOLD、最近已知暴露做了等价行为探针。
