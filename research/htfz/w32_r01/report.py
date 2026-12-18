from pathlib import Path
import pandas as pd,numpy as np,json
def read(name):return pd.read_csv(name+'.csv',dtype={'term':str,'day':str,'impulse_day':str})
x=pd.read_parquet('06_events_MAIN.parquet')
a=read('02_E0_arms');w=read('02_exit_comparison');b=read('02_gate_bootstrap');d=read('02_differences');h=read('02_TOP200_hit');m=read('04_MAE_MFE_20_40');s=read('03_cap_and_s1_ablation');cards=read('05_cards')
alias={'C_ABOVE_A2':'线上 A2','C_ABOVE_A1':'线上 A1','B_BELOW_SB1':'破底 SB1','B_BELOW_BLIND_A1':'线下盲接'}
def pct(y):return f'{y*100:.2f}%'
def f(y):return f'{y:.2f}'
def ci(r,k):return f'[{r[k+"_lo"]*100:+.2f}, {r[k+"_hi"]*100:+.2f}]'
def group(r):return alias[r.arm]+' '+r.cell
def term(r):return '波段' if r.term=='wave' else 'H'+r.term
lines=[]
def p(t):lines.append(t+'\n')
def table(header,rows):
 p('| '+' | '.join(header.split())+' |\n|'+'---|'*len(header.split())+'\n'+'\n'.join('| '+' | '.join(map(str,r))+' |' for r in rows))
def main(df):return df[(df.fee_bp==75)&(df.cell=='B1')]
p('# HTFZ-TOP200-R02｜A2 改善相对表现，尚未获得稳定正收益')
p('W32-R01/10 · 2026-12-18 · 仅沪深北 A 股离线研究 · FIT=0 · 不晋级')
p('**结论**　线上 A2 比缩量 A1 更容易捕捉上冲，但扣费后仍然亏损。线下 SB1 提高了部分路径命中率，未改善 H20 均值。波段退出在共同样本上普遍减轻 H60 的亏损，对 H20 的效果依战法而异。')
g=b[(b['sample']=='own')&(b.fee_bp==75)]
assert len(g)==48 and g['mean'].max()<0
p('主带四臂 × 两种共振口径 × 五个固定期限及波段退出共 48 格，按各自可观察事件统计，75bp 下净均值全部为负。未设上线裁决门，不据此选择新阈值。60bp 附表只改变扣费，每笔净收益增加 0.15 个百分点。')
p('## 1　信号如何从日均 209 个降至 38 个')
p('R01 原锚和 R02 全池重找锚分别计数。前者用于检验原事件的存留，后者允许新入选，不能把两条路径直接相减解释为单一过滤效果。')
z=read('01_funnel_dedup').iloc[:14]
lab=['原事件','原锚通过真推进','再过 S1 30日','再过 35 亿','再过防追高','同锚命中新结构（臂次）','原样本内首触发（臂次）','重找真锚，结构及防追高','再过 S1 30日','其中市值缺失','主带去重前','减去同簇重复','减去过早新锚','主带正式首触发']
table('口径 步骤 数量 每评估日',[[r.track,lab[i],r.n,f(r.daily)] for i,r in z.iterrows()])
p('原样本同锚命中 4,977 个不重复股票日，对应 5,169 个臂次。主池共 8,791 个事件、8,653 个股票日。成交 8,765 个，次日一字涨停 2 个、无开盘 2 个、无下一交易日 22 个。开盘触涨停后开板 0 个。B2 为 B1 子集，跨臂同股票日可重复，容量切面也有交叠。')
sb=x[x.arm=='B_BELOW_SB1']
p(f'按派工中的“或回调期内曾发生破底挖坑”，SB1 不强制确认日收在黄线下。{len(sb):,} 个 SB1 中，{sum(sb.c>=sb.Y):,} 个确认时已在黄线上或与之持平，{sum(sb.c<sb.Y):,} 个在黄线下，另有 {sb.Y.isna().sum()} 个黄线缺值，仅凭破底背景入组。盲接只要求黄线下 A1，允许曾破底。两组比较不能单独识别夺回动作的净效应。')
p('## 2　固定持有期与对照')
p('每笔按次开至 T+h 收盘等额，扣往返 75bp。全 A 与每日动态涨幅 Top200 均取 T 日成分，使用相同入场、期限、成本，先做当日等权，再按信号事件计权。超额列单位为百分点。')
table('战法 期限 成熟 净均 中位 PF 全A超额 榜超额',[[group(r),term(r),r.n,pct(r['mean']),pct(r['median']),f(r.PF),f(r.all_excess_pp),f(r.top_excess_pp)] for _,r in main(a).iterrows()])
p('同一资格池内，不同触发形态会选中不同股票和日期。下列差值为两组事件均值之差，不能解释为同一股票的干预效果。周、月按两组信号日并集同时重采样 2,000 次，种子 2101，95% 区间单位为百分点，未作多重检验校正。')
table('差值 共振 期限 均差 周区间 月区间',[[('A2−A1' if r.arm=='C_ABOVE_A2' else 'SB1−盲接'),r.cell,term(r),f(r.mean_diff*100),ci(r,'W'),ci(r,'M')] for _,r in d[(d.fee_bp==75)&(d.comparison!='WAVE_MINUS_FIXED')&d.term.isin(['20','60','wave'])].iterrows()])
p('A2 的 B1 H20 对全 A 超额为 +2.02 个百分点，周区间 [−0.38, +4.19]，月区间 [−0.74, +4.04]，两者都包含零。A2 的 H20 B2 净均值降至 −2.14%，共振子集没有增强绝对表现。H60 的 A2 与 A1 差值也未稳定脱离零。')
p('### H20 右尾与左尾')
table('战法 n 净均 ≥20% Lift20 ≥30% Lift30 ≥50% Lift50 ≤−15%',[[group(r),r.n,pct(r['mean']),pct(r.rate20),f(r.all_lift20),pct(r.rate30),f(r.all_lift30),pct(r.rate50),f(r.all_lift50),pct(r['rate-15'])] for _,r in a[(a.fee_bp==75)&(a.term=='20')].iterrows()])
p('A2 B1 的 H20 左尾占 20.33%，同日全 A 为 16.40%。其净收益中位数为 −4.01%。更高的大涨概率与更重的下行风险同时出现。H60 以 +50% 为大牛阈值，B1 四臂按表序的 Lift 分别为 '+ '、'.join(f(v) for v in main(a).query('term=="60"').all_lift50)+'。')
p('## 3　共同事件的退出对决')
p('每臂只取 H20、H60、完整 MFE20 和波段成交均可见的交集。最晚信号日为 9 月 17 日，H2 仅覆盖下半年前段。PF 去首股按代码汇总净收益，移除贡献最大股票的所有事件。赢家转亏以 20 日毛 MFE ≥15% 为分母。')
table('战法 退出 n 净均 中位 盈亏比 PF 去首股PF H1均 H2均 赢家转亏',[[group(r),term(r),r.n,pct(r['mean']),pct(r['median']),f(r.payoff),f(r.PF),f(r.drop_PF),pct(r.H1_mean),pct(r.H2_mean),pct(r.LossOfWinner)] for _,r in w[w.fee_bp==75].iterrows()])
p('**分母效应**　A2 B1 的 H20 有 369 个成熟事件，其中共同样本 321 个均值 +0.75%，其余 48 个均值 −10.65%，合计 −0.73%。这 48 个事件中，46 个信号晚于 9 月 17 日，另 2 个在此前或当日。共同样本中的波段均值 +0.39%，H1 为 +1.19%，H2 为 −1.98%。去最大贡献股后 PF 仅 1.03。不能把共同样本的盈利外推到全窗。')
table('战法 波段减固定 均差pp 周区间 月区间',[[group(r),term(r),f(r.mean_diff*100),ci(r,'W'),ci(r,'M')] for _,r in main(d).query('comparison=="WAVE_MINUS_FIXED"').iterrows()])
p('A2 B1 波段相对 H60 高 6.61 个百分点，但月区间仍跨零。相对 H20 低 0.37 个百分点，赢家转亏率从 22.40% 升至 34.40%。A1 波段相对 H20 的改善在周、月两种区间都为正，但波段净均仍为负。')
p('主池 8,765 个模拟入场中，8,351 个有最终波段退出价，393 个期末未决，20 个中间路径缺价，1 个次开无价。446 个触发过 S1 减半，其中 435 个可完成结算。波段独立可见样本包含期末前已提前离场的事件，未到期且仍持有者不计，存在删失偏差。共同样本用于主比较。只用到达 T+40 的 A2 B1 信号作缺口核对，348 笔可结算，均值 −0.12%。未以期末估值填缺。')
p('## 4　路径、入榜与容量')
table('战法 MFE20中位 MAE20中位 先15% Lift 先25% Lift 次日入榜 Lift 五日入榜 Lift',[[group(r),pct(r.MFE_med_20),pct(r.MAE_med_20),pct(r.first15),f(r.all_first15_lift),pct(r.first25),f(r.all_first25_lift),pct(r.hit1),f(r.all_hit1_lift),pct(r.hit5),f(r.all_hit5_lift)] for _,r in m.merge(h,on=['arm','cell']).iterrows()])
p('先触要求同日及以前均未触 −6%，日内先后未知按不利情况处理。完整路径缺一日则不计，故 A2 B1 的 20 日路径有 367 条。入榜只看次日至相应窗口，Lift 分母为同日可交易全 A。40 日路径及两种比值见 04 表。')
q=main(s).query('term=="20"').set_index(['arm','variant'])
table('B1战法 主带H20 核心35–300亿 ≥40亿 微盘<35亿 主带S10 S30减S10pp',[[alias[k],*[pct(q.loc[(k,v),'mean']) for v in ['MAIN','CORE','GE40','MICRO','S10']],f((q.loc[(k,'MAIN'),'mean']-q.loc[(k,'S10'),'mean'])*100)] for k in alias])
p('A2 的 30 日排雷优于 10 日，但 A1 略弱。35 亿门槛相对微盘桶也只在 A2 上改善了 H20 净均值。各切面独立首触发，组成会变，不能归因于市值本身。')
p('## 5　五张真实行情核验卡')
p('按预锁定顺序选取，四臂各自最早一例及最后一个不同股票。逐卡回读日包的锚、确认、次开、最终退出、H20、H60，30 个原始行情点均有来源 SHA。')
raw=read('05_raw_checks')
for i,r in cards.iterrows():
 vals=raw[raw.card==i+1].set_index('role')
 p(f'### {i+1}　{r["name"]} {r.code} · {alias[r.arm]}')
 p(f'{r.impulse_day} 锚涨幅 {pct(r.anchor_ret)}，VR20 为 {r.anchor_vr:.2f}，锚低折算至信号日 {r.anchor_low:.2f}。{r.day} 收 {r.c:.2f}，量为锚日 {r.vol_ratio:.2f} 倍，调整期最低 {r.pull_low:.2f}。{vals.loc["entry","day"]} 开盘 {r.open_raw:.2f}，{vals.loc["exit","day"]} 最终退出，原因 {r.reason_exit}。波段净 {pct(r.rwave_75)}，H20 净 {pct(r.r20_75)}，H60 净 {pct(r.r60_75)}。')
p('永太科技在 H20 之后有 5 个中间日无有效行情，保留端点复权收益，40 日路径缺失。当虹科技展示了提前退出错过反弹的反例。WHITE2 为连续两日破白线，TIME4 为时间防守，CAP40 为封顶。')
p('## 6　边界和复核')
p('359/359 日包与 R01 回执绑定的 05_daily.csv 全部匹配，另核对 5/5 辅助文件。126 日仅预热，233 日评估。无 2025 信号或评估，预热可提供 T0。全 A 以当日有效、非风险名、上市满 25 交易日为准，包含北交所。申万一级仅从 11 月 2 日启用，因此共同样本的 B2 全部来自密度分支。')
p('历史上市日缺项以窗口内首次有效交易保守替代。市值沿用 R01 对 12 月 11 日后及缺项的估算标记，主池 153 个事件有此标记。行业快照、名称风险代理、历史版本可见性只支持 PARTIAL_PIT。日线有价按规则模拟，不验证排队、跌停可卖性和冲击。初始底线为两价较低者，亏损可能超过 6%。事件存在重叠，不代表可执行组合业绩。')
p('02_E0_arms 为各期自身成熟样本，02_exit_comparison 为共同样本，02_gate_bootstrap 的 own/joint 对应两者。均值、超额区间与收益按小数记，带 _pp 后缀为百分点，分母为零留空。01_triggers 两片保留全部结构达标和主池剔除原因，06_events 五表保留逐事件及分仓、日期偏移和双费率。05_daily_benchmark 按 T 日列出有次日的 232 个截面。独立审计结论与文件校验见回执。')
p('READ_ONLY=true | RESEARCH_ONLY=true | FIT=0 | FIT_ON_RETURNS=0 | NO_GRID_TUNING=true | orders_sent=false | production_allowed=false | buy_gate_updated=false | NO_CUTOVER_POLICY=ACTIVE | ports_8873_18874=0 | VAL12_VAULT=0 | HKC_files_accessed=0 | PYTHONDONTWRITEBYTECODE=1')
Path('HTFZ_TOP200_R02_MAIN_REPORT.md').write_text('\n'.join(lines))
