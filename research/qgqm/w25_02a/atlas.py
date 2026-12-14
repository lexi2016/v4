"""Offline reader of event-level results with bounded, hand-selected candlestick extracts."""
import json
import sys
from pathlib import Path
import pandas as pd
from frozen import bind, require, sha, HERE

CASES=[
('002390.SZ','2015-02-04','漏掉翻倍交易','只有资金代理未通过。三根阳线的 20 日量比合计 6.75，高于 5.8。迟滞把 1 月 20 日排除在外，合计降至 4.77。'),
('600355.SH','2014-09-29','同规则避免亏损','同为金砖 19，也仅被 20 日量比合计挡住。这里合计 6.62，旧版亏了 10.67%。不能把量比上限调到正好放行赢家。'),
('600770.SH','2015-04-30','五项同时不合格','金砖 19 同时被资金代理、区间振幅、距黄线、J 值和结构止损距离否决。只松动 80% 一项仍无法恢复。'),
('600422.SH','2014-10-08','稳定阶段也会失手','信号前连续十个收盘均为绿区，两道压力检查也都通过。迟滞没有避开这笔破锚。'),
('600422.SH','2015-12-18','关键 K 的风险','次日实际开仓到缓冲后止损线相隔约 11.7%。12 月 23 日 S1 触发全清的影子实验减少了损失，这一笔没有半仓动作。'),
('600422.SH','2016-07-29','同一只股的第三次失败','旧版更早入场，新版改在 7 月 29 日产生信号。按真实开仓日配对，它属于新增交易。'),
('000623.SZ','2014-09-24','半仓留住盈利','同一入场，原生退出 +8.70%，高分 S1 减半后跟白线 +40.28%。'),
('600580.SH','2014-12-02','过早减半的代价','原生 +74.87%，第四砖直接减半并跟白线 −3.54%，第四砖同时出现中长阳 +85.89%。'),
('300241.SZ','2016-06-23','S1 过早退出','原生盈利，RUNNER 亏损。此笔实际走 S1 全清，不能把它记为半仓失败。')]


def make_cases(m, events):
    cards=[]
    for code,signal,title,note in CASES:
        row=events[(events.code==code)&(events.signal==signal)].iloc[0]
        seg=next(z for z in m.op.split_suspension_segments(m.hf[code])[0] if signal in z['dates'])
        p=m.op.compute_base_primitives(seg)
        i=seg['dates'].tolist().index(signal)
        require(abs(p['ca'][i]-row.close)<1e-6,'case price alignment')
        # Only plot event windows. No additional panel or downloadable price table.
        start=max(i-58,0)
        dates=seg['dates'][start:i+111].tolist()
        values=pd.DataFrame({k:p[k][start:i+111] for k in ('oa','ha','la','ca','va','wl','yl')})
        cards.append(dict(code=code,signal=signal,title=title,note=note,dates=dates,
                          focus=i-start,bars=json.loads(values.round(5).to_json(orient='values'))))
    return cards


def render(config,source,dest):
    m=bind(config)
    receipt=json.loads((source/'receipt.json').read_text())
    require(receipt['fixed'] and receipt['pins']==sha(HERE/'pins.json'),'fixed source')
    data={}
    for k in ('attribution','same_entry'):
        df=pd.read_csv(source/(k+'.csv'))
        if k=='attribution':
            data['cases']=make_cases(m,df)
            fields='code signal entry group delta_pp A_kind D_kind A_ret D_ret A_other_blocks D_other_blocks D_status A_status P1_status wave25_blocks wave25_sum20 wave25_sum60 wave25_sum250 wave25_first3 p1_first3 p1_sum20 A_exit_date D_exit_date A_reason D_reason close yellow white volume_ratio r60 j prev_j dy A_anchor D_anchor'
        else:
            fields='code entry source variant ret delta_bp trim exit reason'
        data[k]=json.loads(df[fields.split()].round(7).to_json(orient='values',double_precision=8))
        data[k+'_cols']=fields.split()
    data['matrix']=json.loads((source/'matrix.json').read_text())
    raw=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False).replace('</','<\\/')
    dest.write_text((HERE/'reader.html').read_text().replace('/*PAYLOAD*/',raw))


if __name__=='__main__':
    render(*(Path(p) for p in sys.argv[1:]))
