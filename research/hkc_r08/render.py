from source import *
from collections import Counter
from pathlib import Path
data=doc(Path('evidence/computed.json')); counts=Counter(x['primary'] for x in data)
ev=doc(Path('evidence/events.json'))
base=Path('delivery/HKC_W19_R08_20261214')
assert len(data)==100 and all(x['tier']=='X' and x['QFQ']==x['QGQM_V3']=='UNKNOWN' for x in data)
assert counts=={'数据不足':42,'原价异常量':32,'原价形态警报':13,'14日限售节点':10,'SFC名单':3}
assert sum(len(v) for v in ev['news'].values())==22 and len(ev['news'])==99
assert set(k for k,v in ev['events'].items() if v)=={'02315'}
with base.with_suffix('.csv').open('w',encoding='utf-8-sig',newline='') as f:
    w=csv.DictWriter(f,fieldnames=list(data[0]));w.writeheader();w.writerows(data)
def code(a):return a['code'][3:]+' '+a['name']
def names(test):return '、'.join(code(a) for a in data if test(a)) or '无'
def alert(a):
    out=[]
    if a['sfc_dates']!='名单未见':out.append('SFC '+a['sfc_dates'].split('|')[0])
    if a['lockup_end']!='NA':out.append(a['term']+' '+a['lockup_end'])
    for k in ['vol_veto_raw','shape5_raw']:
        if a[k] not in ['UNKNOWN','未见']:out.append(a[k].replace('|',' / ').replace('2026',''))
    if a['V5_doc']!='NA':out.append('许可协议，方向未核')
    return '；'.join(out) or '前复权与完整形态未核'
text="""# 2026-12-14 港股通 TOP100 盘前研究卡

**HKC-W19-R08　｜　WATCH_ONLY / NO_GO　｜　02:11 HKT 公告截面　｜　PARTIAL**

使用 12 月 14 日新冻池，信号截至 12 月 11 日收盘。保留 100 个原排名、99 家发行人。**正式 A、B、C 各 0，X 共 100。** 全池缺可验签的完整前复权序列，无法认证正式四色、严格 B1 和完整七型 S1。空档代表证据不足，不代表 100 股均命中硬风险。

## 分档结论

|档位|行数|判定|
|:--|--:|:--|
|A 严格 B1 与强催化|0|02315 有原文线索，技术条件未获证实|
|B 严格 B1 暂无强催化|0|白黄线、DIF、J 与偏黄均须由前复权序列确认|
|C 转强与绿区等回调|0|原价观察另列，不作正式晋级|
|X 风险或证据不足|100|每行保留所有已见风险，首因只计一次|

**唯一通过 V5 原文规则的事件**　[02315 百奥赛图-B 与赛诺菲签订多抗体结合分子许可协议](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1211/2026121100356.pdf)，12 月 11 日 16:30 HKT。合同类别命中，授权方向未获 V5 确认，未核确定性收入或兑现时间。原价 J 为 87.31，未呈现低 J 形态。公告不能替代技术门槛。

## X 档首要原因

按下列顺序互斥归类。仅首两项有官方名单或公告依据。其余按原价风险警报或数据不足隔离，不能当作已认证的前复权否决。

|首因|行数|口径|
|:--|--:|:--|
|SFC 名单|3|两家发行人，含临时柜台，不设 365 日截断|
|14 日限售节点|10|12 月 14 日至 27 日，按原公告，不把周年推算当成确证|
|原价异常量|32|前两项优先后余下的量价警报|
|原价形态警报|13|前述风险以外，出现阴包阳或 HK048 高位天量|
|数据不足|42|未取得充分证据，不能标记通过|

### 前 20 名重点复核

全部为 X。下表的短窗色、J、量价均来自 vipdoc 原价，不能视为 QGQM V3 正式状态。连续根数以港股交易日计，量检列为近 10 日中有完整前 20 日量基线的天数。

|排名|柜台与名称|收盘|短窗色|J|连续根|量检|首因|复核点|
|--:|:--|--:|:--|--:|--:|--:|:--|:--|
"""
for i in data[:20]:
    text+=f"|{i['rank']}|{code(i)}|{i['close_raw']:.3f}|{i['HK_P1_raw']}|{i['J_raw']}|{i['continuous']}|{i['volume_days_checked']}/10|{i['primary']}|{alert(i)}|\n"
text+="""
## 官方排雷证据

**限售期节点**　以[港交所披露易](https://www.hkexnews.hk/homelcititlesearch.html)发行人配发结果中的限售承诺为据，列示公告所载的期末或阶段节点。部分是控股股东分阶段限制届满，部分是基石或上市前股东的承诺。未推定所有股份同步流通、实际卖出或下一可交易日。下表不涵盖所有自愿延长、其他再融资批次或未披露变更。

|日期|排名|柜台与公司|节点|官方文件|
|:--|--:|:--|:--|:--|
"""
for i in sorted([i for i in data if i['term']!='NA'],key=lambda x:x['lockup_end']):
    text+=f"|{i['lockup_end']}|{i['rank']}|{code(i)}|{i['term']}|[配发结果]({i['lockup_doc']})|\n"
text+="""
[02272 科拓股份配发结果](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0625/2026062501916.pdf)中可见 2027 年 6 月 25 日的限制期末。没有据此确认本次窗口内的 6M 解禁，单凭上市满六个月不作硬否决。

**SFC 股权高度集中**　按[证监会公开公告表](https://www.sfc.hk/en/News-and-announcements/High-shareholding-concentration-announcements)全部在列记录匹配。历史公告证明曾被点名，不能证明目前股权比例仍然相同。此次依名单硬排除。

"""
for i in data:
    if i['primary']=='SFC名单':
        links='、'.join(f'[{d}]({u})' for d,u in zip(i['sfc_dates'].split('|'),i['sfc_docs'].split('|')))
        text+=f"- {code(i)}，{links}。"+(f"按[交易所并行交易通知]({i['alias_doc']})映射 01440，保留原柜台行情。" if i['alias_doc']!='NA' else '')+'\n'
text+="""
## 原价观察附表，全部留在 X

这里只记录现有短窗的信号，**正式转强日期、绿区回调与缩量低 J 均为 UNKNOWN**。非复权、缺档、拆股和短历史都可能改变状态。低 J 或转强不能抵消风险。时间列只看最近五个港股交易日。

|排名|柜台与名称|原价转强日期|最新短窗色|原价 J|首因|
|--:|:--|:--|:--|--:|:--|
"""
for i in data:
    if '→' in i['turn5_raw']:text+=f"|{i['rank']}|{code(i)}|{i['turn5_raw'].replace('|',' / ')}|{i['HK_P1_raw']}|{i['J_raw']}|{i['primary']}|\n"
for title,key in [('缩量低 J','shrink_low_J_raw'),('短窗绿且 J > 25','green_wait_raw')]:
    text+='\n**'+title+'**　'+names(lambda i:i[key]=='是')+'。\n'
text+="""
## 数据边界与算法

- 池为 V4 既有 hkconnect_d1_top100，状态 STRICT_0_2_READY。源批次 20261214-hk-connect-d1-top100-0-2-3ab44c10bea9，原始文件、清单、回执、代码及排名已对齐。未按发行人删行，未补池。01440 与 02963 只在公告层合并。
- 每只只读当期市场 71 独立日线文件。100/100 文件 SHA 及期末收盘与冻结源相符。每只 5–81 根，最近连续最多 46 根。现役大面板单一混年行组只核页脚，未读数据页。无可证实前复权的完整替代输入，未调用富途历史接口，未将其他供应商或 A 股数据、参数接入。
- 冻结港股 HK-066 P1 原价诊断采用 60/15 半衰期的双 Sortino、扩展 IQR 归一及单向路径解码。时钟由本股可见序列启动，缺档、异常等按港股实现处理，半衰期不充当最低样本长度。末五日逐日截断复算；仅作对照，未将 P1 等同于指定 QGQM V3。原价白线采用 HK048 双 EMA10，黄线需 MA14/28/57/114 齐备。DIF 为 EMA12 减 EMA26，KDJ 为 9/3/3。原价缩量观察沿用 HK048 的当日量 ≤ 昨量 82%，且 J ≤ 25。
- 正式严格 B1 必须先排雷、绿黄、白 ≥ 黄、DIF > 0、J ≤ 25、涨幅在 ±3% 内、收盘相对黄线偏离 ≤ 15%。强线索另核原文。红、橙、次新不足和未证实均不入围。未套用其他市场的金额线。
- 量比以当日成交股数除以前 20 个连续港股日均量，不含当日。近 10 日逐日检查 ≥ 2 倍且收阴、上影 > 1.5 倍实体、涨幅 < 1% 任一项。60 行核齐 10 日，1 行核 2 日，39 行无完整比较日。重叠计有 35 行出现警报。未检齐时未命中仍标 UNKNOWN。
- 近 5 日原价只复核真阴实体全包昨日阳实体，以及 HK048 高位天量组合。A杀大跌、顶部大风车、高位放量大阴、顶部放量滞涨、阴包阳、四分之三阴量假突破、阶梯放量下跌的完整港股七型冻结定义未核齐。原价警报单列，未将其他六类填为阴性。
- 公告按 12 月 11 日 16:00 后至 12 月 14 日 02:11 前的 HKT 时间逐发行人核对。99 家使用港交所中英文标题检索，共 198 份查询、22 组去重记录。复用 V5 港股规则查候选原文，未运行发布器。此为早段截面，不覆盖随后至 08:30 的公告。08:39 尚未到，HK-065 六门自然首验 NOT_DUE，未触发或补签。
- CSV 按 rank 复核。primary 是唯一首因，all_flags 保留重叠。带 raw 的列和 continuous、valid_clock_streak、vol_prev 仅为原价诊断，raw_path6 按时间从旧到新。UNKNOWN 为未核，NA 表示对应证据不适用。未做训练、交易、排程或生产改动。
"""
base.with_suffix('.md').write_text(text)
