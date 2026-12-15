"""Build an offline teaching page from the two locked sets of results only."""
import csv
import json
from pathlib import Path
import sys

ORDER = ('002390', '300053', '600355:09', '600422', '600770', '600355:06', '002664', '000623')
NOTES = (
    '1 月 23 日放量收阴，触发警告。此后价格收回警告日高点，收盘始终高于 1 月 21 日低点。引擎已清除启动记录，无法恢复。',
    '1 月 2 日出现关键阳。1 月 6 日起有抛压，尚未收回最近的压力高点。低点仍在，模型同时给出“有压力”和“缺少有效异动”。',
    '9 月 11 日放量启动，9 月 16 日收盘 9.02，跌破 9.13。这里能看到实际的收盘失守。模型最后的拒绝理由与 002390 相同。',
    '当天放量、收阳且位置通过，近 30 日找不到先前合格的启动阳。关键 K 可直接触发。距离门槛接近边界，个股修正使其落到线外。',
    '4 月 2 日的启动低点仍有效，中间盘中曾跌破，收盘守住。此前五日出现缩量，金砖、关键阳和推进同日命中，按优先级记一次金砖。',
    '同一只股票，6 月与 9 月处于不同阶段。这里能追溯 B1、B2 和 B3。已有仓位，不重复建仓。',
    '7 月 11 日回踩，随后确认并延续。先前 B1 已入场，后续的 B3 只用于识别阶段。',
    '5 月 18 日出现 B1，次日 B2，随后 B3。确认阶段已入场，B3 没有新增仓位。'
)
LABELS = dict(brick_19='金砖', b1_near_yl='近黄线 B1', b2_ignite='B2 确认',
              b3_relay='B3 延续', breakout_keyk='关键 K', trend_push='推进')


def records(root, name):
    with (root / (name + '.csv')).open(encoding='utf-8-sig') as stream:
        yield from csv.DictReader(stream)


def make(root, extra, output):
    cards = json.loads((extra / 'cards.json').read_text())
    index = {c['code'][:6] + (':' + c['date'][5:7] if c['code'][:6] == '600355' else ''): c
             for c in cards}
    if len(index) != len(cards) or set(index) != set(ORDER):
        raise ValueError('unexpected cases')
    wanted = {(c['code'], c['date']) for c in cards}
    def cases(name):
        return {(r['code'], r['date']): r for r in records(root, name)
                if (r['code'], r['date']) in wanted}
    events, outcomes = cases('events'), cases('later')
    ledger = [r for r in records(root, 'trades')
              if r['arm'] == 'All_Unified' and r['horizon'] == 'SWING']
    for name, note in zip(ORDER, NOTES, strict=True):
        c = index[name]
        code, day = c['code'], c['date']
        event, later = events[code, day], outcomes[code, day]
        c.update(note=note, kind=LABELS[event['kind']],
                 common=event['All_Unified'] == 'True', own=event['C_match'] == 'True',
                 path=' → '.join(k.upper() + ' ' + event[k][5:] for k in ('b1','b2','b3') if event[k]),
                 j=round(float(event['kdj_j']), 2), vr=round(float(event['vr20']), 2),
                 anchor=round(float(event['anchor']), 3), net5=float(later['net5']),
                 net20=float(later['net20']))
        matches = [r for r in ledger if r['code'] == code and
                   (r['signal'] == day or r['date'] <= day < r['exit_date'])]
        if len(matches) > 1:
            raise ValueError('multiple positions')
        c['held'] = bool(matches and matches[0]['signal'] < day)
        c['trade'] = '当日无持仓，次日未建仓。'
        if matches:
            r = matches[0]
            c['trade'] = (LABELS[r['kind']] + '　' + r['date'] + ' 至 ' + r['exit_date']
                          + '　' + format(float(r['ret']), '+.2%'))
    data = json.dumps([index[k] for k in ORDER], ensure_ascii=False, allow_nan=False)
    template = Path(__file__).with_name('reader.html').read_text()
    with output.open('x') as file:
        file.write(template.replace('/*DATA*/', data.replace('</', '<\\/')))


if __name__ == '__main__':
    make(*map(Path, sys.argv[1:]))
