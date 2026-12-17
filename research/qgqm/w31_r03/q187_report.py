"""Generate comparisons only from validated data. No inference from flat cash runs."""
import json
import numpy as np
from q187_cases import direction
from q187_evidence import read
from q187_paths import OUT_DIR
from q187_guard import GOV_CONSTANTS

def fmt(v):
    return '—' if not np.isfinite(v) else f'{v:+.2f}'

def main():
    unit=json.loads((OUT_DIR/'QGQM_187_UNIT_TESTS.json').read_text())
    s=unit['suites']
    data=read('COMPARISON')
    cf=read('CFO_IMPACT')
    chase=read('CHASE_TAX')
    exits=read('EXIT_DETAIL')
    fin=json.loads((OUT_DIR/'QGQM_187_FINANCE.json').read_text())
    vol=json.loads((OUT_DIR/'private/vol_reconcile_186.json').read_text())
    stats=s['stats']
    w=['CLEAN10Y_20170103_20261030','OOS_2024_2026','OOS_2024_2026_1216']
    lines=['# QGQM-187 分钟因果底座验收','',
      'W31-R03/10 · 2026-12-18 · 沪深 A 股 · 离线研究 · 不晋级。独立裁决见同目录 REDTEAM_AUDIT 原件。','',
      f'定向及回归测试 {unit["overall_status"]}。冻结 B0 与 185 A0 逐笔核对 {stats["B0_exact"]} 条。'
      f'按成交价全臂零越界的要求，本次未通过。B0 有 {stats["unique_bad"]} 个独立越界事件，计入重叠窗口共 {stats["reference_outside"]} 条。'
      f'新臂 {stats["new_prints"]} 条入场及最终退出记录中越界 {stats["new_outside"]} 条。保留 B0 原始记账价格。','',
      '## 同窗复算','',
      '每格按 186 → 187 列示。年化和最大回撤用百分数，Δ 年化用百分点。无成交时净值恒为 1，旧引擎把零波动 Sharpe 记作 0，经济含义未定义。零成交不支持收益比较或策略晋级。','',
      '|窗口|臂|年化 %|Δ 年化|Sharpe|最大回撤 %|笔数|','|---|---|---:|---:|---:|---:|---:|']
    for win in w:
        m=data[data.window==win].set_index('arm')
        for arm,r in m.iterrows():
            def pair(k,digits):
                return f'{r[k+"_186"]:.{digits}f} → {r[k+"_187"]:.{digits}f}'
            lines.append(f'|{win}|{arm[:2]}|{pair("ann_ret_pct",2)}|{fmt(r.delta_ann_ret_pct)}|{pair("sharpe",3)}|{pair("max_dd_pct",2)}|{pair("trades",0)}|')
    for win in w:
        m=data[data.window==win].copy()
        m.index=m.arm.str[:2]
        for version in ["186","187"]:
            a,b=m.loc["B2"],m.loc["B1"]
            av,bv=a["ann_ret_pct_"+version],b["ann_ret_pct_"+version]
            verb,diff=direction(av,bv)
            note="，至少一臂没有交易，差值仅反映账户记账" if min(a["trades_"+version],b["trades_"+version])==0 else ""
            lines.extend(['',f'{win} · {version} 的 B2 年化 {av:.2f}% {verb} B1 的 {bv:.2f}%，差额 {fmt(diff)} 个百分点{note}。'])
    lines+=['','## CFO 影响','',
      f'原始 CASHFLOW 有 {fin["missing_independent_cfo"]:,} 行缺独立版本公告日，全部隔离。最新报告缺 CFO 即否决，不回退旧季。独立日期齐备时须严格晚于两表公告日。178E 三季报保留上游双日期最大值，MGJYXJJE_EST 沿用同一 CPD 公告行估计。旧表时钟仅在事后归因使用。全矩阵开关变化 {fin["gate_flips"]:,} 个股票日，含非交易格。','',
      '信号单位为去重的信号日和证券。锁定新版非财务门，比较旧 CFO 与严格 CFO。逐笔是 186 已成交信号中严格门会拒绝的笔数。隔离量不是已证实实际提前披露的笔数，后者无法从缺日期的记录确认。重叠窗口和多臂不可相加。','',
      '|窗口|信号前→后|隔离信号|B1 原逐笔受影响|B2|B3|','|---|---:|---:|---:|---:|---:|']
    for win in w:
        g=cf[cf.window==win].sort_values("arm")
        r=g.iloc[0]
        lines.append(f'|{win}|{r.pre_cfo_signals} → {r.post_signals}|{r.isolated_signals}|'+
                     '|'.join(f'{q.isolated_legacy_trades}/{q.legacy_trades}' for q in g.itertuples())+'|')
    lines+=['','## 追高税与退出次日开盘价差','',
      '单位 bp，按逐笔等权。09:30 取首根分钟开盘，保留 09:30 与 09:31 两种首根时间戳。09:46 使用该分钟 VWAP。第一段为 VWAP / 开盘 − 1，第二段为（实际模拟成交价 − VWAP）/ 开盘，合计为成交价 / 开盘 − 1。CSV 同列第二段按 VWAP 作分母的收益率。未计手续费，不能据此推断真实排队滑点。','',
      '退出以最终卖出为准，次日严格取窗口内下一市场交易日原价开盘，退出价经次日除权变换至同尺度。差额为调整后的退出价 / 次日开盘 − 1，正值代表卖出价较高。186 与 B0 用冻结逐笔的三位小数退出价，187 新臂用完整精度。期末估值、越窗和缺开盘均留空。原因明细见 EXIT_ATTRIBUTION，逐笔见 EXIT_DETAIL。','',
      '|窗口|版本|臂|入场数|开盘→09:46|09:46→成交|合计|退出有效数|退出−次开|','|---|---:|---|---:|---:|---:|---:|---:|---:|']
    for win in w:
        for version in (186,187):
            for arm in data.arm.unique():
                def sub(df):
                    return df[(df.window==win)&(df.version==version)&(df.arm==arm)]
                q=sub(chase)
                x=sub(exits).exit_minus_next_open_bp
                lines.append(f'|{win}|{version}|{arm[:2]}|{len(q)}|{fmt(q.open_to_0946_bp.mean())}|{fmt(q.after_0946_open_basis_bp.mean())}|{fmt(q.total_bp.mean())}|{x.count()}|{fmt(x.mean())}|')
    cut=s['cutoffs']
    live=s['6_eligibility']
    lines+=['','## 七项反例与适用范围','',
      '1. 对账本还原的当日原价计算五日相邻 IoU，无固定分母偏移。旧反例跨过 0.65，新值详见 1_overlap。',
      '2. 4 月 1 日利润表与 5 月 1 日现金流分别生效，5 月 1 日当天仍不可用。缺公告日的记录隔离。',
      '3. 全市场七项累计直接从 U_mkt 的逐项有效样本汇总。缺 amt20 不影响总回退。流动性分桶不变。',
      '4. 账本在建索引前对来源截止日和面板截止日取较早值。002222.SZ 的跨日反例与持仓、拆分、系数均测试。源头 historical_PIT=false，不能认证历史供应商在当时的覆盖与版本。',
      '5. 未成交半仓指令与窗口末日仍接受 14:55 检查。14:56 无法卖出则等待后续首个可卖开盘，窗口内未卖出时保留待卖标记并按市值计价。',
      f'6. 观察路径从 2008 周线、2014 日线起算，比较 {live["universe"]} 股、{live["stock_days"]:,} 格，资格差异 {live["eligibility_mismatches"]}。非空日期 {live["nonempty_days"]} 天，{live["strict_candidates"]} 条候选复算分钟与路由。12 月 17 日观察为离线重放。',
      f'7. 已对账 {stats["paths"]} 条组合路径、{stats["nav_days"]:,} 行逐日净值、{stats["chase"]:,} 行追高记录。SIGNAL_LABELS 为各窗 Layer 1 有效标签，CF_LABELS 为反事实，EXTENDED_LABELS 为 12 月 16 日截止的两档参考价，非实际订单。','',
      f'成交量核对 {vol["total_rows_checked"]:,} 行，整体 P95 {vol["overall_vol_err_adj_p95"]:.8f}。含原审计键，仅用于成交量，2017、2018 分年 P95 为 {vol["by_year"]["2017"]["vol_err_adj_p95"]}、{vol["by_year"]["2018"]["vol_err_adj_p95"]}。联合请求未返回 {vol["missing_union"]} 键，正式新臂未返回 {vol["missing_exec"]} 键。','',
      f'全市场截断最大误差 {cut["max_abs_err"]}，原型翻转 {cut["prototype_mismatches"]}。下表将严格池与单独使用既有 relax_pit_only 反例的末 90 日测试区分。后者仅检查重建和撮合一致性，未纳入业绩。严格池为空时，旧版非空样本数量与置换多样性断言对正式结果不适用，另对账零分母并用技术夹具验证置换。199 次置换与自助区间不能替代交易样本。','',
      '|截点|全市场股票|严格信号|严格分钟|测试分钟|测试逐笔 B1/B2/B3|','|---|---:|---:|---:|---:|---|']
    for dt,r in cut['details'].items():
        lines.append(f'|{dt}|{r["universe"]}|{r["strict_signals"]}|{r["strict_rows"]}|{r["matched_minute_rows"]}|{r["trade_comparisons"]}|')
    if 'delta' in s:
        fix=s['delta']
        n=sum(v['shifted_route_checks'] for v in cut['details'].values())
        lines+=['','## 两次定向返工与复验','',
          '初审裁决 FALSIFIED，完整 JSON 留在代码包 evidence/audit0/result.json。首次返工按原价八位精度统一，白线半位舍入和同季财报修订未通过第一次复审，见 evidence/audit1/result.json。最终白线路由按 100×(价格−B) 与 99 或 98×(白线−B) 直接比较，正比例系数抵消。仅对浮点表示及运算误差范围内的差值按相等处理。无法从已丢失精度的极端变换恢复原始信息。'
          f'边界反例共 {s["route_affine"]["route_comparisons"]} 次比较。四个截点另核对被财务门拒绝的技术样本，合计 {n:,} 次正仿射变换前后路由比较，含重叠历史。','',
          f'利润与 CFO 独立按证券、报告期和各自公告日期选最新可得版本。同一披露日有矛盾值则隔离，较早季度的迟到公告不得恢复资格。重算全矩阵相较初审候选变化 {fix["finance_flips"]} 格。'
          f'新臂重放 {fix["replayed_paths"]} 条组合路径和 {fix["exact_trades"]} 条交易，逐日回报差异 {fix["full_daily_return_mismatches"]} 行。严格池为空的窗口保留现金记录。','',
          '初审后复跑发现原路径缺少 features_179.npz，未重建或改写上游。B0、首轮分钟摘要和无信号窗口的置换结果复用首审已复算的底账。B0 逐笔再次与 185 核对。'
          '返工复跑使用原 186 日线缓存和首轮 187 分钟缓存，复核所有技术信号键、严格资格、分钟映射与输入哈希。旧 engine 摘要保留原始身份，返工代码身份见 UNIT_TESTS 的 delta。']
    lines+=['','## 验收限制','',
      '冻结参照只作复现，其旧财务时钟与旧撮合不获 PIT 认证。全臂零越界与逐笔零漂移存在冲突，逐事件见 FILL_CHECK 的 outside 列。分钟 OHLCV 不能确认排队与冲击，缺历史 ST 快照继续采用冻结代理。转向 188 前需补有版本时间的 CFO 历史，重新验收非空窗口，并由主控裁决 B0 参照例外。','',
      '研究边界沿用 186，FIT_ON_RETURNS=0，未改现役服务、门禁或交易。独审结果以签发的 JSON 为准。','',json.dumps(GOV_CONSTANTS,ensure_ascii=False)]
    (OUT_DIR/'QGQM_187_MAIN_REPORT.md').write_text('\n'.join(lines)+'\n')
if __name__=='__main__':
    main()
