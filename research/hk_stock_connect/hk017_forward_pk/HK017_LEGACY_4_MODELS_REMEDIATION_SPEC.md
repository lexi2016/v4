# HK-017 四套优先旧模型只读排雷规格

清理后 Z 哥妖股量价可占未来候选席，港股通 D−1 预选与富昌 FAS D1_ONLY 依数据条件阻断，LeadLag R4 淘汰。本规格未激活任何自然采集。

## 港股通 D−1 预选

**CONDITIONALLY_BLOCKED_FEED**。旧入口使用 TDX 港股通板块、非 AH 低实际流通、高跌幅和活跃度，按层级排候选。原文要求 D−1 可见且把盘中量价与席位留作验证。

原件与 SHA-256 已固定，并核对 HK-016 盘点相同文件。 [港股通预选股票池规则_20260610.md](</Users/lexi/Desktop/学习/数据/港股/agents调试/数据层/hkconnect_preselect_rules_20260610/港股通预选股票池规则_20260610.md>)

|排雷项|旧证据与处理|
|---|---|
|CCASS_T_minus_2|NO_SCORE_USE_IN_SOURCE；原文禁止 D0 席位倒写 D−1，旧实际流通字段的历史 raw/PIT 证据需另核|
|A00003_A00004|排雷新式不读 CCASS；不把旧自由流通代理认成经南向席位剔除的持仓|
|wrong_adjustment|CANNOT_CONFIRM；旧 TDX 路径没有逐日 raw/adj 和公司行动验签|
|delisted_halts_SFC|CANNOT_CONFIRM；静态板块无法证明退市成员及逐日买卖，仅观察评级不等于非停牌/SFC 门禁|
|blacklist|P2_FLOOR_RELAX 潜在放行风险，原文对严重低流动性可降级保留，未证明统一两硬底线；其余黑名单签名不保留|

On non-AH verified float_cap=free_float_shares*raw_close_D/1e8 ≤100, add the original 30/24/16 tiers at ≤10/≤30/≤100. Add 22 if ret20≤−.10 OR dd60≤−.20, plus 16 if ret20≤−.15 OR dd60≤−.25; require first oversold predicate. Diagnostic old core status, narratives and intraday triggers omitted. Ret20=adj_close_D/adj_close_D-20−1, dd60=adj_close_D/max(adj_high_D-59..D)−1, activity=amount_D/mean(amount_D-20..D-1). Add 5*clip(−ret20/.35,0,1)+5*clip(−dd60/.60,0,1)+5*clip(activity−1,0,1) as fixed bounded tie differentiation. Original documents do not define these continuous weights numerically; this is the frozen prospective proposal with no history optimization.

Get independently certified date-bound non-AH/free float, official share changes, then prove frozen D1 feed as-of and materiality from the actual original before authorizing the seat. No float proxy or old watch label can substitute.

## Z 哥妖股量价

**CLEAN_CANDIDATE_FOR_PK**。本地 TDX 形态脚本评分 ≥55 选票，使用五日超跌/振幅/成交量及 BBI、单根长下影、尾盘 proxy、跳空。

原件与 SHA-256 已固定，并核对 HK-016 盘点相同文件。 [hk_yao_selector.py](</Users/lexi/Desktop/学习/Z哥方法论/hk_yao_selector.py>)

|排雷项|旧证据与处理|
|---|---|
|CCASS_T_minus_2|NOT_USED_BY_RETAINED_SOURCE；新式禁入席位/CCASS|
|A00003_A00004|不适用，源码保留项无此数据|
|wrong_adjustment|CANNOT_CONFIRM；旧 LDAY 缺官方逐日原价/行动证据，且量比旧代码零分母可回填默认值|
|delisted_halts_SFC|静态板块缺历史只卖、退市和 SFC 365 完整门；旧源不是候选硬池证书|
|blacklist|US3 单日长下影为明确旧加分项；移除 BBI 穿越（US2 形态近邻）、冲近高点放量、跳空与旧观察条件。无 RSI、不开 TP15、不改价格/金额硬底线。|

Sum points from six sessions ending D. ret5=C_D/C_D−5−1, range5=max(H_D−4..D)/min(L_D−4..D)−1, vol_ratio5=V_D/mean(V_D−5..D−1). Count strictly negative returns across five one-day moves. Rank only score≥55 as in source. Remaining max 55, so missing/unqualified never padded. All inputs must certify PIT through D. Deterministic code tie-break.

Structural candidate on common certified OHLCV only. requires source/operating authority and unified activation before natural use. Sparse/zero ballots are valid, no threshold loosening.

## 富昌 FAS D1_ONLY

**CONDITIONALLY_BLOCKED_FEED**。旧报告以 D−1:D−5 对手方证据及此前 OpenD 日 K 加权，明确排除事后 CCASS、事件高点、实时 broker queue。prior 日期及样本覆盖尚未核证。

原件与 SHA-256 已固定，并核对 HK-016 盘点相同文件。 [FAS_PRE_SCORE_D1_ONLY_replay_summary_20260616.md](</Users/lexi/Desktop/学习/数据/港股/富昌/05_扫描规则/FAS_PRE_SCORE_REPLAY_20260616/FAS_PRE_SCORE_D1_ONLY_replay_summary_20260616.md>)

|排雷项|旧证据与处理|
|---|---|
|CCASS_T_minus_2|不是已证的旧回填；历史 D1D5 日期映射明确未知，新式严禁按结算反填交易日|
|A00003_A00004|旧摘要未证独立去除，必须按完整参与者快照先剔两南向总户，不能用 top10 截图作分母|
|wrong_adjustment|旧报告引用 OpenD K 线，完整 raw/adj 与公司行动未核证|
|delisted_halts_SFC|旧精选事件样本未证退市、停牌及 SFC 365 日完整边界，本式只接受完整已核覆盖|
|blacklist|不得把单根长影、旧平台突破、低 RSI、V4 BUY gate、P2 放宽或 M3-05 独立派发轴当新入口|

Only if separately authorized matrix and D−1..D−5 full PIT have qualified_role_evidence and explicit denominator: 30*clip(verified_ex_SB_prior_support,0,1) + 20*clip(-ret5/.50,0,1) + 20*clip(ret1/.05,0,1) + 10*clip(vol_ratio5-1,0,1). Here support is count of five observed sessions with positive signed direction of fixed, documented role ledger / 5; reject ambiguous rollup. Component caps preserve old form except data quality is a gate, and rebound scales are new frozen design choices. Custody anomaly cancels score; no assertion of party identity from net change.

Separately activate only with licensed broker/participant observation + raw share identity, announcement/custody settlement clock and all five days' complete proof. No public CCASS scraper, inferred dealer rename, proxy feed, or lookup of next day.

## LeadLag R4

**REJECT_AFTER_CLEANUP**。固定 U_D Top100 来覆盖下一交易日真实收盘收益 Top20。融合冻结 v0.2 rank 0.75、CatBoost 概率 rank 0.25，以及 WQ84 滞后图；旧 handoff 明确称未证目标增量。

原件与 SHA-256 已固定，并核对 HK-016 盘点相同文件。 [HANDOFF_HKCONNECT_LEADLAG_R4_20260906.md](</Users/lexi/Desktop/学习/90_历史归档与系统配置/因子与数据_残余归档/因子工厂/HANDOFF_HKCONNECT_LEADLAG_R4_20260906.md>)

|排雷项|旧证据与处理|
|---|---|
|CCASS_T_minus_2|所取 handoff 的 WQ84 图为 close-derived，未见 CCASS 作为图输入|
|A00003_A00004|不适用于所见图签名；完整旧 base 的资金列和上游映射待证|
|wrong_adjustment|WQ84 源仅证明 close-derived，未证全量 raw/adjusted、行动和发行人沿革|
|delisted_halts_SFC|历史 U_D 与下一日目标用途有旧合同，逐日可买、退市、停牌及 SFC 365 未在该 handoff 联证|
|blacklist|未认定和任一禁轴相同。移除未准入的旧模型概率、不可移植的召回/退出目标，禁止新拟合或图分数替身|

无清理后评分。

REJECT 当前排雷版。去掉未认证的冻结模型成分后旧排序无法忠实复现。只保留无执行的候选/标签隔离约束和档案指针。

## 共同规则

收盘 ≥1.00 HKD 和当日成交额 ≥1,000 万 HKD 均取原始认证口径。独立普通股、非停牌、沪深可买并集与 SFC 365 日完整覆盖均须逐票确证。所有排序仅截至 D 冻结时点，使用分数降序、五位证券代码升序，至多 5 票，缺项保留空值，不向池外补位。

同名 JSON 包含字段映射、评分分项及原件哈希。可准入只表示结构可以放入待授权契约，实际自然数据仍须认证。
