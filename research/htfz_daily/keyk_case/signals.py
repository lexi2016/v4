"""Prefix-only single-stock tape. No outcome or market columns."""
from statistics import mean
from collections import deque


def tape(bars):
    daily, anchors, pairs = [], [], []
    recent = deque(maxlen=20)
    active = []
    for i, b in enumerate(bars):
        d = b['d']
        x = dict(i=i, day=d, stage='资料不足', grade='UNKNOWN', key=None,
                 down_volume=False, why='需连续20日有效同尺度记录', watch='等日线齐备', fail='中断后重计')
        if b['reset'] or not b['v']:
            for a in active:
                if not a.get('status'):
                    a.update(status='GAP')
            active.clear()
            recent.clear()
        if not b['v']:
            x.update(stage='无报价',why='不推定停牌或零成交')
            daily.append(x)
            continue
        if len(recent)==20:
            prev = recent[-1]
            ratio = b['v']/mean(p['v'] for p in recent)
            up = b['c']>b['o'] and b['c']>prev['c'] and ratio>=1.5
            down = b['c']<b['o'] and ratio>=1.5
            x.update(stage='跟踪',grade='C',v20=round(ratio,4),down_volume=down,
                     body=round((b['c']/b['o']-1)*100,3), key_today=up,
                     why='当日成交量与此前20日比较', watch='观察有无放量异动',fail='无有效锚点')
            if down:
                x.update(stage='放量阴线',grade='B',watch='观察低点与实体修复')
            for a in active:
                k = bars[a['i']]
                a['minlow'] = min(a['minlow'],b['l'])
                a['minclose'] = min(a['minclose'],b['c'])
                if b['l']<k['l']:
                    a.setdefault('first_break',d)
                if b['c']<k['l']:
                    a.setdefault('close_break',d)
                if b['c']>k['h']:
                    a.setdefault('first_above',d)
                if not a.get('status') and b['c']<prev['c']:
                    vr=b['v']/k['v']
                    state='BREAK' if a['minlow']<k['l'] else ('HOLD' if vr<1 else 'HEAVY')
                    a.update(status=state,pull=d)
                    pairs.append(dict(i=i,day=d,anchor=k['d'],age=i-a['i'],k_low=k['l'],
                        k_high=k['h'],low=a['minlow'],close=b['c'],vol_ratio=round(vr,6),
                        vs_prev=round(b['v']/prev['v'],6),state=state,
                        close_broken=a['minclose']<k['l'],v20=a['v20']))
                if i-a['i']==10:
                    a.setdefault('status','NO_PULL')
            if up:
                a=dict(i=i,day=d,v20=x['v20'],minlow=b['l'],minclose=b['c'],
                       low=b['l'],high=b['h'],volume=b['v'],body=x['body'])
                anchors.append(a)
                active.append(a)
            if active:
                a=active[-1]
                k=bars[a['i']]
                vr=b['v']/k['v']
                stage,grade='放量异动','B'
                if a.get('first_break'):
                    stage,grade='收盘破低' if a.get('close_break') else '盘中破低','X'
                    if b['c']>=k['l']:
                        stage='破低后收回'
                elif a.get('status')=='HOLD' and b['c']>k['h'] and d!=a['pull']:
                    stage,grade='回调后站上K高','S'
                elif a.get('status')=='HOLD':
                    stage,grade='缩量守低跟踪','A'
                elif a.get('status')=='HEAVY':
                    stage='首次回调未缩量'
                elif not up:
                    stage='等待首次回调'
                x.update(stage=stage,grade=grade,key=k['d'],relative=round(vr,5),
                         why=f"量为参照K的{vr:.0%}，低点{b['l']:.2f}元"+('，放量阴线' if down else ''),
                         watch=f"比较收盘与{k['h']:.2f}元",fail=f"低于{k['l']:.2f}元记破低")
            active=[a for a in active if i-a['i']<10]
        daily.append(x)
        recent.append(b)
    for a in anchors:
        a.setdefault('status','CENSORED')
        a['full10']=a['i']+10<len(bars) and all(p['v'] and not p['reset'] for p in bars[a['i']+1:a['i']+11])
    return daily,anchors,pairs



def one_per_day(pairs):
    return list({x['day']:x for x in pairs}.values())


def lock(rows, period):
    next_free=0
    for x in rows:
        if x['i']>=next_free:
            yield x
            next_free=x['i']+period


def packets(bars,pairs,phase):
    """No dates, symbols, tape judgements or post-D information."""
    out,ids={},{}
    for n,x in enumerate(list(lock(one_per_day(pairs),120))[:3]):
        i=x['i']
        window=bars[i-x['age']-20:i+1]
        c=window[0]['c']
        v=mean(y['v'] for y in window[:20])
        tag=('hjk' if phase=='study' else 'mnp')[n]
        out[tag]=[[*[round(y[k]/c*100,2) for k in 'ohlc'],round(y['v']/v,2)] for y in window]
        ids[tag]=x['day']
    return out,ids
