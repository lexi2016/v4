from QGQM_171_verify import table,T,P
import pandas as pd
from pathlib import Path
def clean(x):
    return x[(x.scope=='CLEAN')&(x.layer=='AllMkt_45M')]
def md(x,fields,nums):
    labels=fields.split()
    def fmt(k,v):
        if k in nums.split():return f'{v*100:+.3f}%'
        if isinstance(v,float):return f'{v:.4f}' if not v.is_integer() else str(int(v))
        return str(v)
    return '\n|'+'|'.join(labels)+'|\n|'+'|'.join(['---']*len(labels))+'|\n'+''.join('|'+'|'.join(fmt(k,r[k]) for k in labels)+'|\n' for r in x.to_dict('records'))+'\n'
a=table('oos_arm_summary')
e=table('effects')
d=clean(table('oos_diagnostics'))
y=clean(table('oos_yearly_regime'))
g=clean(table('G2_diagnostic'))
s="""# QGQM-171-EXEC ｜原生买点与未收缩响应斜率的历史验证

**W27-R01/10 · 研究裁决 NO_GO。** 主要问题是，在已经通过通用条件的事件中，排除 R2_raw 后三分之一能否提高 T+2 费用后收益。剔除名单后的全市场组，逐笔均值由 −0.3145% 到 −0.2986%，相差 +1.59 bp，20 日块 95% 区间 [−4.05,+6.69] bp，同日随机检验 p=.660。按日均值相差 −2.61 bp，区间 [−14.49,+8.49] bp，p=.905。不能确认存在增益。各表百分数均以原始比例乘 100，差值按百分点读，1 个百分点等于 100 bp。

## 先看 T+2

A0 是 V4 原生 B1、B2、B3 并集。A1 叠加共同规则并要求开盘不低开。A2 在 A1 加唯一状态条件。trade 为逐笔等权，day 先求各活跃日均值再等权。按日胜率取每天个股胜率的平均，按日中位数取各日平均收益的中位数。不同臂活跃日不同。

"""+md(a,'scope layer weight arm fills n_day t2win t2 t2median t2_lo t2_hi','t2win t2 t2median t2_lo t2_hi')
s+="""
## T+5、跳空与左尾

按跳空、5日最低价对入场的最大不利幅度、T+5 不高于 −10% 和不低于 +10% 的顺序列示风险。净池全市场逐笔大雷率变化 −0.0861 个百分点，按日反而增加 0.4710 个百分点。A0 到 A1 也没有展示普遍净收益改善。未模拟仓位、资金复用和容量冲击。
"""+md(a,'scope layer weight arm t5win t5 t5median gap mae tail big','t5win t5 t5median gap mae tail big')
s+="""
## 主检验与不确定性

每个层级按 A2−A1 报差值和同时抽取相同市场日块的区间。自首个合格原生事件（含 PBS）至 10 月 30 日共 558 个市场日，分 28 个连续不重叠块，末块 18 日。包含无交易日，999 次有放回。置换检验另问在 A1 成交池内逐日等数不放回保留，能否达到 A2 的水平。无 A2 的日期不进入置换，均值方向取高、大雷率取低，平局计入 b。199 次，p=(1+b)/200，b≤8 才过。种子 171。按日样本构成与日期权重会改变效果，不能把区间与置换 p 当成同一假设的两种写法。全部 24 项最小 p=.085，均未越线。多层展示没有事后挑选，也不对诊断列作独立发现声明。
"""+md(e,'scope layer weight metric delta lo hi b p','delta lo hi')
s+="""
## 分年及市场状态

净池全市场逐笔结果如下。2026 年截至有效末日的 T+5，A1 和 A2 均为负，且 A2 大雷率略高。regime 按截至当日市场等权日均涨跌近20日均值分正负。全口径见 oos_yearly_regime.csv。
"""+md(y[y.weight.eq('trade')],'arm split segment fills t2win t2 t2median t5 tail','t2win t2 t2median t5 tail')
s+="""
## 诊断，以下为净池全市场

**1　收盘能否预告低开。** A1close 与 A2close 均未使用次日开盘筛选。A1close 到 A2close 低开率只下降约 0.34 个百分点。次日分档是结果分层，不能在收盘时预知。开盘价相对参考前收作为 09:25 代理，非原始竞价数据。
"""+md(d[(d.diag==1)&d.bucket.isna()],'arm n valid gap low_gap','gap low_gap')+md(d[(d.diag==1)&d.bucket.notna()],'arm bucket n_signal fills t2win t2 t2median t5','t2win t2 t2median t5')
s+="""
**2　两个 BP 定义应分开。** bp 按 170 的 (C−O)/(H−L+ε) 逐日去中位。G2 采用 166/167 的 (O+C−H−L)/(H−L) 去日均，在同一 171 控制下复核公式，属于附加诊断。两列使用 251 日窗口和至少 120 个形态日，截面残差秩按可靠度折减，只用于诊断。R2 全程不收缩。yy 是20个有效交易日阳量/阴量，阴量为零记缺失。

分层按各臂有效样本全期三分位做事后描述，不回送信号。daily_ic 为每日有效数至少 5 且秩有变化时的日内 Spearman 均值，pooled_ic 是混合事件的相关。组均值和日内 IC 可能反向。逐笔独立假设下的 p 仅保存在 CSV，不作推断。阳阴量低组在 A1 的 T+5 及 MAE 优于高组，但 T+2 低组仍亏损且日内 IC 接近零。BP 未呈现稳定单调增益。
"""+md(pd.concat([d[d.diag==2],g]),'arm feature target n low mid high monotone pooled_ic daily_ic ic_days','low mid high')
s+="""
**3　买点和持有期。** 各原生标签允许交集，以当日排己分位划分 R2。高组 B1 的 T+2 已为正，B2 两期均负，B3 从负转正。三类没有共同的延迟反包规律。不要将此前 22 日的分组收益当作本轮证据。单买点与 PBS 双口径另见 native.csv，诊断日等权见 diagnostics_day.csv。
"""+md(d[(d.diag==3)&d.bucket.isin(['High','Low'])],'native bucket fills t2win t2 t2median t5win t5 mae','t2win t2 t2median t5win t5 mae')
s+="""
**4　截断测试。** 2024-12-31、2025-06-30、2026-09-30 分别截断在内存中的原始周线输入与日线输入，固定证券列地址，截点后无观测值参与。R2、BP 与形态阈值 9/9 一致，另对周数、买点、共同规则、成交额序、排己分位、阳阴量、G2 等 75/75 比对一致，最大误差均 0。只证明该算法在同一面板版本的三个截点一致。

## 可复算边界和偏离

- V4 选择器与源清单 SHA 见 preflight.json。历史 11 月 13 日版本的 5,691 块与现役前缀逐一比对路径、证券、行键和摘要。读取历史排除表，避免使用 12 月新增排除名单。只向研究计算传入沪深 A 股，未读密封题包。输入为 V4 的历史复权数据，HISTORICAL_STRICT_PIT=PARTIAL_QFQ_ASOF_DISCLOSED。价格单位比中位数全史 1.044118，合格代理 1.008795。旧年单年异常见 coverage.csv。
- 六个原生字段均从 1990-12-19 非空，扫描 16,762,330 行。非空不保证历史有效。2024 年前 ST 快照缺失，未知全部排除。首个有合格证券的交易日为 2024-06-26，早期覆盖很薄。PBS 起于 07-11，B123 起于 07-19。2026-10-26 至 10-30 的 ST 快照全缺，最后有效信号为 10-23。没有用今天的身份回填。无法声称完成全史独立盲测。
- 信号硬截止 2026-10-30。11-02 至 11-13 十个交易日仅作释放缓冲。主池实际最晚 T+2 / T+5 为 10-27 / 10-30，含 PBS 的最晚 T+5 为 11-03。无未结及 11-16 起暴露期的结算。11-02 起零信号。历史曾被反复研究，时间隔离不等于样本从未暴露。
- CLEAN 依据 W18-10B 与 V53 的交叉名单、W2 已公开汇总中的 12 个代码排除 54 个标的。封存 V2 名册同一性未独立验明。先排除再按金额排序及计算排己阈值。两池共享市场背景，排除代码仍可影响市场均值、形态阈值和风险控制，不主张特征层完全隔离。
- 周线用本周截至当日价格与历史完整周收盘，233 周不足时按 169 分级。共同规则要求白线上黄线、收盘守 99.5% 黄线、周非空头、J≤55、无蜈蚣或近3日 S1、非跌停，次日不低开。形态与斜率定义见 methods.md。120 日斜率以排己负市场收益解释下一日标准化跳空，同时控制正收益与滞后状态，最晚响应截至信号日。2,183,445 个有限估计中精确零为 0，5,448 个缺值不填零。无 T+2/T+5 策略收益拟合、阈值搜索或生产改动。
- T+1 开盘至 T+2、T+5 收盘，费后比值为卖价×0.997 / (买价×1.003)−1。停牌或一字跌停逐交易日顺延。MAE 用计划五日最低价对入场，ALL 主池 112 笔缺失，未置零。延迟交易数与累计延迟天数、拒买数见 oos_arm_summary.csv。
- **首次计算后的成交修正。** v1 留存原表。原有固定 10/20% 判定让全体原生事件中 T+2 七笔、T+5 六笔约 −5% 的负向一字棒按收盘卖出。复核版加保守一字处理和同尺度涨停判定，重新结算，信号 SHA 不变。修正后上述两项为零。原净池全市场逐笔 T+2 差 +1.57 bp，p=.675。修正前后均不支持晋级。不能把复算计为新一轮独立检验。
- **成交性 CANNOT_CONFIRM。** ALL 主池 99,603 笔中，同尺度估计上限触及仍成交为零。100 笔开盘与上限估计直接比较会产生异尺度冲突，另有 36 笔位于 5% 附近，两类可能重叠。QFQ 和 ST 快照不支持对这些成交作精确确认。日线量价用于可成交性代理，开盘判定和同价买入也未证明实时可执行。未做交易建议、组合晋级或自然运行认证。

**验收结论**　可交付限定历史验证与反例，独立未污染长样本、历史证券状态和真实可成交性仍未证实。保留共同基线与全部负结果，不提升 R2 为默认门槛。
"""
assert len(s.encode())<60000
(T/(P+'CLEAN_OOS_VERIFICATION_REPORT.md')).write_text(s)
