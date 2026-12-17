# QGQM-187 | W31-R03

这是离线研究候选。先读 QGQM_187_MAIN_REPORT.md、红队原件及 inputs/SCOPE.md。2026-10-30 前新臂没有 CFO 过门信号。禁止拿全现金路径作有效策略比较。B0 冻结，保留越界反例。

## 环境与重放

使用现有 PANEL_PYTHON，依赖与 186 同环境。将代码包置于独立空目录，保留 inputs，创建 private。Q186_ROOT 指向冻结的 186 原目录。q187_paths.py 从其同级定位 178、179、180、183、184、185 只读依赖。需要原机的受管逻辑面板、原除权账本、本地只读分钟备份和 179/180/183/186 冻结缓存。缺证时停止。代码包不含原始行情或凭证。所有重放必须在隔离输出目录运行，勿在归档原件上覆写结果。

```sh
export PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
mkdir -p private
for stage in guard distill engine cut parity tests report
do
  "$PANEL_PYTHON" -B -u "q187_${stage}.py" >"private/${stage}.log" 2>&1 || exit 1
done
```

原函数内部的 186 后缀保留冻结接口与种子。187 输出以目录与 QGQM_187 前缀区分。q187_cut.py 对四个日期重建，q187_stress.py 只对既有单门拒绝样本验证工程行为。正式收益只取 engine 的严格路径。q187_parity.py 独立装配完整 selector，核对历史缓存与观察路径。q187_tests.py 引用当次生成的截断和逐股回执，勿使用过期回执。q187_evidence.py 中的精确价检查以首笔开盘或对应分钟成交为准，未分拆已结算交易内部的半仓卖出腿。q187_review.py 为指定独审入口，须按实际授权及两轮返工上限单独执行。

## 对账

DAILY_NAV 每个窗口独立以 1 起算。年化为末值的 252/N 次方减 1，Sharpe 使用样本标准差，峰值含初始 1。逐笔估值与现金收益分开。CFO_SIGNALS 记录当前技术门下的股票日，CFO_TRADES 标出 186 原逐笔的门槛变化。SIGNAL_LABELS 与 CF_LABELS 使用各自窗口及成熟度，空标签不填零。CHASE_TAX、EXIT_DETAIL 和 EXIT_ATTRIBUTION 同时提供两个版本，按 version、window、arm 过滤，不能合计交叉窗口。退出价差按当日收盘后下一市场交易日衡量，禁入信号。

## 边界

入口均为手动研究批处理，不注册计划、不接入交易、不改生产。临时缓存上限 1 GiB，成功缓存三天后仅由 owner 复核，失败与审计证据保留。回退只需停止使用本候选。基准、冻结文件与现役入口保持原状。

## 返工 1 的实际复现边界

初审后原位置缺失 179 的 features_179.npz。上面的完整复现需要该原件，现阶段不能从空目录重建 B0。原件没有在 187 内复制或回写。初审报告和绑定清单位于代码包 evidence/audit0，完整原版候选留在本机 private/audit0/candidate.zip。

在冻结 187 目录的独立复现工作区，保留 private/cache 的三张分钟摘要及元数据、private 中的原 engine 摘要和成交量核对、private/audit0/binding.json、首轮 CSV 与 JSON，然后按 cut、parity、tests、report 顺序运行。测试独立重装日线，逐格核对最新财务门，复核技术信号和已用分钟键，回放 B1、B2、B3 每臂五窗，逐笔与逐日比对，核对未改的 185 A0。缓存不对外上传。源表路径或 SHA 不匹配时停止，不将空缓存当作零信号。

初审与第一次返工使用独立的 CLI 会话。按轮次保存原始 JSON、运行时间、模型及输入 SHA。原始审查日志只留本机。md 正文来自审计 JSON 的 audit_markdown。B0 价格冲突由主控保留裁决。

## 最终返工 2

最终版按 q187_pit.py 的两条独立公告序列生效。同日同字段冲突作未知，旧季不能越过新季。白线比较抵消正尺度，避免先把边界白线舍入。第 2 次复审与前两次原文均在 evidence 目录。若从代码包重放，须将相应 evidence 文件放回独立复现目录的 private 相对位置，特别是 audit0/binding.json。当前完整 B0 从零重跑依赖 179 缺失的冻结特征。实际执行及重用范围以主报告为准。
