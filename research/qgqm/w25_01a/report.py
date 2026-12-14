"""Build the readable offline research report and evidence JSON."""
from pathlib import Path
import json,hashlib,sys,platform
from collections import Counter

def read(n):return json.loads(Path('evidence',n+'.json').read_bytes())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
l=read('legacy'); d=read('design'); e=read('export')
tests=json.load(open('W25_01A_LEDGER_PASS.json'))
assert tests['test_count']==11 and tests['all_passed'] and tests['ledger_sha256']==sha(Path(tests['ledger_file']))
assert all(len(c['cuts'])==15 and c['bars']==90 and not c['yellow'] and all(t['max_abs_err']==0 for t in c['cuts']) for c in d['checks'].values())
assert l['metrics']['p1']['bear_yellow']==0 and len(d['events'])==22
assert e['legacy60']['row_groups']==60 and e['extra287']['row_groups']==287
flags=dict(RESEARCH_ONLY=True,orders_sent=False,production_allowed=False,buy_gate_updated=False,stage_B='NOT_RUN',FIT=0,
    KB40_SEALED_bytes=0,W22_00_mixed_bytes=0,FULL_01_2017_2023_bytes=0,VAL12_bytes=0,VAULT_bytes=0,
    any_industry_columns_read=0,PFT_V4_HK_8873_18874='ZERO_CONTACT',extra287_strategy_runs=0,
    extra287_post_seal_reads=0,post_export_kb40_unseen_physical_decode_bytes=0,
    source_mixed_DEV_decode_zero='CANNOT_CONFIRM',source_pit='ANN_DATE_PROXY_ONLY',strict_PIT='CANNOT_CONFIRM',
    proof='export.json signed row-group counts and 0444; post-export sandbox denies annual sources, sealed paths, EXTRA287 and network. Process scoped, no OS-wide byte telemetry.',
    pyc_files=len(list(Path('.').rglob('*.pyc'))))
assert not flags['pyc_files']
audit=read('audit')
check=dict(task='QGQM-W25-01A',decision='RESEARCH_ONLY_HOLD',isolation=flags,export=e,
    legacy60=l,DESIGN_2=d,ledger=tests,other_tests=json.load(open('evidence/test_w25b.log')),
    review=audit,python=platform.python_version(),
    provenance={'W23':'241d470ee6c7115bcf7ed58f9023c07dabcf62f4de99e15c0b06fe327db9ad4e',
                'W24':'e39929efb2f84a49ea25f44df61363528670b1d67e151237bc8f53c8aa35698d',
                'A2':'7ceef1cc11309c0c846efcd17e6972005cb4a9bafafa75682515785d2c146042',
                'V22':'55817d2b591a16e38c729387f2f8ff3cd1bc553a84c403941a00b609ded9974c',
                'design_pit':'05f0b2705a5952cd3b6ba53946d40399c41f1068bc2df72b286076490d11d367'})
Path('w25_01a_dev_verification.json').write_text(json.dumps(check,ensure_ascii=False,indent=1,allow_nan=False))
out=[]
def add(t):out.append(t)
def table(header,rows):
    add('| '+' | '.join(header)+' |\n|'+'---|'*len(header)+'\n'+'\n'.join('| '+' | '.join(map(str,row))+' |' for row in rows))
def pct(x):return f'{x:+.2%}'
add('''# W25-01A  /  减少闪回后，哪些低点没能及时认出？

**结论为 HOLD，只供 W25-02 研究拼装。** 迟滞减少了 916 次换色和 262 次单日折返，也让 40 个额外的事后低点在十日内等不到黄绿。白线余仓相对统一全清只多 2.04 个基点，且最大回撤略有扩大。5 笔实际减仓不足以证明稳定优势。没有启用阶段 B，没有独立样本外裁决。

## 1　先隔离，再算价格

W23 的 300 股名单扣去重合 12 股，再按已冻结的资格记录剔除 000796.SZ，得到 287 股。切片保留 2010 至 2016 全部白名单记录，最晚 2016-12-30。两个输出每股独占一个行组，逐组检查代码最小值、最大值、空值与日期边界。交集和混股组均为零。''')
table(['切片','行 × 列','行组','字节','SHA-256'],[[k,f"{e[k]['rows']:,} × 12",e[k]['row_groups'],e[k]['bytes'],e[k]['sha256']] for k in ('legacy60','extra287')])
add('''七个年度 DEV 源文件含混合行组。导出按白名单和列名过滤，无法证明底层完全没有解码同组的其他代码。两份新切片可证明名单纯净，后续计算拒绝全部年度分区与 extra287。该隔离只覆盖本轮，不消除 W23、W24 已有的历史接触。源年度 SHA 沿用 W23 绑定的 OUTPUT_MANIFEST，未为校验整表另读未授权列。

W23 两处位置解包把成交额和股数对调。新加载器用字段名，成交额除以股数必须落在当日高低价间，容许一分钱误差。手数须显式指定每手 100 股。91,271 行通过，交换量额的反例被拦截。停牌不生成虚拟成交，缺少关键前收时拒绝无依据衔接。''')
table(['对照项','原始名义价格','按当日参考前收衔接'],[['跌幅至少 25% 的日数',l['bridge']['raw25'],l['bridge']['clean25']],['跌幅至少 50% 的日数',l['bridge']['raw50'],l['bridge']['clean50']],['000509.SZ 2014-01-14 单日收益','-72.45%','-3.57%'],['同日 TR / 前收','73.73%','19.99%']])
add('''每个交易日只把昨日原收盘与今日参考前收之比累乘进今日的比例。OHLC 同比例换算，分析量按比例反向换算，原始量额保留。收益、TR、ATR、白黄线和 DNA 都使用连续价格。297 处参考价差异没有逐笔认证为公司行动，调整量也不代表实际股本。旧 C3.1 已使用 proxy_gain，不能把全部名义断点算作本次相对它的收益。W24 报告所举名单外断点未重开。合成 1 拆 2 保持收益零、TR 与 ATR 均 0.40、双线均 20，原始开盘仍为 10。

## 2　账本把等了多久与损失多少分开

默认 NATIVE 保留 V2.2 行为。SWING 收盘发出指令，最早下一交易日开盘成交。每笔全清用实际成交序号减原定序号，正数计递延。所有受阻卖单另记，含减仓、被更高优先级替代和期末未成交者，不能直接当作已平仓的延迟。''')
table(['跨月合成','V2.2','V2.3'],[['受阻日 / 递延全清笔数','4 / 0','4 / 1'],['成交时点','2 月 5 日','2 月 5 日'],['递延全清日数','未单列','4'],['信号收盘至成交','未单列','10 → 7.8，-22%'],['按实际股数计算不利差额','未单列','21,934.20 元']])
add('''1 月 29 日收盘发出清仓，2 月 1、2 日停牌，随后连续两日开盘跌停，2 月 5 日成交。原定日没有开盘价，开盘差额为缺失。信号收盘到成交的差额包含正常隔夜变化，无法单独归因给锁死。初始 10 万，双边各 30 bp，终值 77,533.40 元。合成 11/11 通过，含原 10 项、199 次完整对称群置换、自然不动点及 Vol×Size 分层，种子 23031。另测拆股、迟滞、半仓、优先级和异常输入。真实中性样本未出现递延全清，600886.SH 仅用于说明机理。

## 3　快撤慢进的实际代价

C3.1 的顺序成本仍提供候选颜色。出现空头锁、原风险否决或下行冲击时可当日转红。冲击量按前一日 ATR 标准化，每日扣半个 ATR 的噪声容忍度，向下累计到一个 ATR 且收盘失白即触发。橙红恢复需连续两日候选转好、收盘站在双线上，白线上行、黄线不降，且其中一天上涨、量比至少 1。其余候选变化通常等两日，实破双线优先。没有按股票、日期或未来跌幅编写规则。

2010 年起预热，跨 30 个自然日长缺口重启特征。只计 2014 至 2016 的 30,585 个共同有效日。原始列错位只用于历史诊断，主比较固定正确量纲。''')
table(['版本','换色','隔日回原色','仅站白一天且颜色折返','站白翻好后十日深跌','空头锁内黄','黄绿日'],[[label,r['switches'],r['flip'],r['joint'],f"{r['failed']}/{r['reopen']} ({r['failed_rate']:.2%})",r['bear_yellow'],r['positive']] for label,r in zip(['原始 C3.1','列校正 C3.1','P1'],l['metrics'].values())])
add('''十日深跌从橙红转黄绿且站白之日收盘起算，未来十个有效日最低收盘跌幅至少 10%，排除不成熟窗。新旧触发日和分母不同。55 股换色减少，53 股折返减少。单日站白同步闪回归零，仍有其他类型的单日闪回。

事后低点定义为二十日最低收盘，随后十日无更低收盘，且第十日涨幅至少 10%。十日内同簇仅保留首个。下表从低点当天起计首次黄绿，未恢复的单列，不能当作第十一天恢复。''')
table(['版本','当日','1–3 日','4–6 日','7–10 日','十日未恢复','已恢复者 P25 / P50 / P75'],[[label,r['lag0'],*[sum(r['lag'+str(i)] for i in ix) for ix in (range(1,4),range(4,7),range(7,11))],r['lag11'],' / '.join(map(str,r['lag_p25_median_p75_p90'][:3]))] for label,r in zip(['原始','校正','P1'],l['metrics'].values())])
add('''覆盖全部 230 个低点，校正版中位为 8 日，新版中位超过 10 日。只看已恢复样本会低估代价。''')
notes=['高位失白后转弱，末段收白但仍低于黄线','五月低位后上行，六月长阴未破双线','六月冲高后急跌，大阴跌破双线','六月上涨后放量破双线，年末重新站回','十二月高位转弱，次年二月后逐步修复']
table(['原始换色前五','原始','校正 → P1','闪回校正 → P1','150 日图示背景'],[[k,l['per'][k]['historical']['switches'],*[str(l['per'][k]['old'][j])+' → '+str(l['per'][k]['p1'][j]) for j in ['switches','flip']],note] for k,note in zip(l['top'],notes)])
add('''任务单举例 600422.SH 的 82 次在当前口径未复现。按连续段和 ready 掩码有 528 个有效日，历史重放 70 次、列校正 70 次、P1 为 43 次。不能用举例数取代实际排序。

双股各自独立序列化并重读 15 个行情及公告代理前缀，覆盖 168/169 和长停复牌边界，逐列逐行比较本轮输出。日历窗为 2026-05-26 至 2026-09-30。''')
table(['标的','原始黄 / 90','P1 黄 / 90','P1 绿 / 90','前缀','最大误差'],[[k,r['old_yellow'],r['yellow'],r['crash_hist'].get('1',0),f"{len(r['cuts'])}/15",'0.0'] for k,r in d['checks'].items()])
add('''002865.SZ 仍有 1 个绿日。前缀通过的范围是本次新模块输出，未复验 W23 所有旧列，也无法证明供应商当时就已发布这些字段。双股 PIT 文件的来源时钟仅为 ANN_DATE_PROXY_ONLY。

## 4　首次减半后，白线能留下多少

首次 S1 沿用 A2 防卖飞 0–5 分。上涨、收盘不低于 BBI、未出现 1.2 倍前量阴线、白线不降、J 未同时低于 K 与 D 各一分。至少 4 分，白线在黄线上且不降，收盘守住白线和前低，排除阶梯阴、滴滴和破位，才允许减半。其他 S1 全清。账本只在真实减仓成交后切换，单笔最多一次，不回补。白线失守当天收盘发清仓指令，最早下一可交易开盘执行。原账本硬止损和明确的小盘硬清标志优先。

**组合消融。** 固定中性 DNA、同一批 87 个候选买点、733 个队列交易日、每股初始 10 万元独立资金。比较原生、统一全清、减半后继续响应风险、减半后贴白。原生保留原路由。后两者仅改变减仓后的退出条件。买点沿用 C3.1 中性算子，不把 P1 的参与度变化混进卖点消融。''')
table(['规则','单边成本','平仓 / 未平','总净收益','最大回撤','平均仓位','高分减半'],[[k.split('_')[0],k.split('_')[1]+' bp',f"{r['completed_trade_count']} / {r['open_position_count']}",f"{r['total_nav_ret']:.4%}",f"{r['max_drawdown']:.4%}",f"{r['mean_daily_gross_exposure']:.3%}",r['reasons'].get('S1_RUNNER',0)] for k,r in l['ledgers'].items()])
add('''RUNNER 的 5 笔中 3 笔因破白清仓，另 2 笔先触发保本。相对全清，总净收益增 2.04 bp，最大回撤加深约 0.51 bp。平均仓位不到 2%，没有足够独立证据支持晋级。DEV 使用 10% 常规涨跌幅代理和队列日期并集，缺少逐日 ST、精确涨跌停名单、队列外交易日、盘口深度及真实成交证明。成交使用原始开盘、当日参考前收与限幅做门禁，连续价用于记账。无现金分红逐笔复原和冲击成本模型。

**双股 22 个固定事件。** 复现 W24 日期、分数、T20 和最大回撤。历史指令为 18 全清、4 减半。旧指令只表示当天意图，另设统一全清作为可比较基准。没有实际入场与持仓信息。观察信号日后 20 个有效日，按信号日收盘归一，未扣费用。已经卖出的部分按其首次允许成交的开盘计价，未卖出的一半按第 20 日收盘计价。日期可重叠，禁止复利串接。

19 次减半、3 次全清，8 次期末仍有半仓。相对统一全清 9 次较好、10 次较差、3 次持平。首版 DEFENSIVE 在 2025-11-26 提前再判风险，次日退出，合计 -4.11%。保留该反例后另列任务指定的白线跟踪分支。分支实现先后已知，未按双股调阈值或作晋级决定。''')
table(['代码 / S1 日','分','旧指令','新指令','首次可卖','余仓指令 → 成交','全清','白线合计','全持有 T20'],[[r['code'][:6]+' '+r['date'],r['score'],'清' if r['actual_old_intent']=='FULL_EXIT' else '半','半' if r['new_action']=='HALF' else '清',r['old_full_open'],'无余仓' if r['new_action']=='FULL' else ((r['exit_signal']+' 待成交' if r['exit_signal'] else '期末持有') if r['tail_open'] else r['exit_signal']+' → '+r['last_fill']),pct(r['first_return']),pct(r['new_gross']),pct(r['T20'])] for r in sorted(d['events'],key=lambda a:a['date'])])
add('''000547.SZ 在 2015-06-05 后的 -55.25% 是从窗口内高点算的最大回撤。自信号日收盘持有至 T20 为 -44.55%。6 月 25 日收盘破白，26 日开盘卖余仓，组合为 -1.03%，仍差于直接全清的 +2.94%。2025-11-21 与 002865.SZ 的 2022-02-24 两例余仓截至 T20 均未破白，整笔分别为 +38.23%、+15.53%，尚有一半未实现。

## 5　隔离与复现

| 检查 | 结果 |
|---|---|
| KB40 封存分片、W22-00 混合表、FULL_01 2017–2023、VAL12、VAULT | 各 0 B，基于本批路径与沙箱范围 |
| 行业数据列、额外行情获取、PFT/V4、HK、8873、18874 | 0 |
| extra287 | 一次性导出后只读，不再打开，策略 0 次，分布分析 0 次 |
| 源年度混合行组中名单外物理解码为零 | CANNOT_CONFIRM，仅两份新切片及后续消费可证物理隔离 |
| 拟合、阶段 B、下单、生产、买入门禁更新、部署 | 0 / NOT_RUN / false / false / false / NOT_RUN |

本地运行用 PANEL_PYTHON -B，Arrow 两线程，禁止网络与字节码。完整轨迹、输入哈希、逐段统计、逐股分母、费用压力、前缀截点与独审在 verification.json 和本机 evidence。导出后禁止重跑导出器。W25-02 只需载入冻结 A2、静态 W23 参考函数、清洗模块和 V2.3，按 README 声明的列传参。未设定下一轮收益门槛。

### 方法依据

本地知识库《十张死亡K线图》L24–42、《逃顶艺术》L17–39、《S1信号》L16–33、trading-core.md L45–47、sell-discipline.md L158–179、choppy-market-sop.md L52–62。资料中既有硬清也有半仓方案，本次把分歧作为可检验的研究变量，不推断主力身份。

[Hamilton 1989](https://doi.org/10.2307/1912559) 提供状态持续性的思路。[Page 1954](https://doi.org/10.1093/biomet/41.1-2.100) 提供单侧累计偏差的思路。[Bodenham 与 Adams 2017](https://doi.org/10.1007/s11222-016-9684-8) 对比了在线变点与适应性遗忘的取舍。原双钟使用 [ATR 跟踪结构](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/chandelier-exit)，本次用前日波幅归一冲击。没有拟合隐马尔可夫模型，也未声称复现文献的检验显著性。''')
add('**独立复核**　'+audit['summary'])
Path('W25_01A_BASE_HYSTERESIS_S1RUNNER_REPORT.md').write_text('\n\n'.join(out)+'\n')
