"""Only called after tape sealing. H60 geometry carries no tradability assertion."""
from collections import Counter
from .signals import lock, one_per_day


def runs(rows, rise, fall):
    # Integer cents and inclusive percentage boundaries.
    out=[]
    low=peak=None
    def finish(end,reason):
        if peak is not None:
            out.append(dict(start=low['d'],confirmed=confirmed,peak=peak['d'],end=end,
                     rise=round((peak['c']/low['c']-1)*100,2),stop=reason))
    for x in rows:
        if x['reset'] or not x['v']:
            if low:
                finish(prev['d'],'GAP')
            low=peak=None
        if not x['v']:
            continue
        if peak is None:
            if low is None or x['c']<low['c']:
                low=x
            if round(100*x['c'])*100>=round(100*low['c'])*(100+rise):
                peak=x
                confirmed=x['d']
        elif x['c']>peak['c']:
            peak=x
        elif round(100*x['c'])*100<=round(100*peak['c'])*(100-fall):
            finish(x['d'],'DRAWDOWN')
            peak=None
            low=x
        prev=x
    if low:
        finish(prev['d'],'END')
    return out


def forward(bars,i):
    if i+60>=len(bars):
        return None,'END'
    span=bars[i+1:i+61]
    if not bars[i]['v'] or any(not x['v'] or x['reset'] for x in span):
        return None,'GAP_OR_ACTION'
    high=max(round(x['h']*100) for x in span)
    entry=round(span[0]['o']*100)
    return round((high/entry-1)*100,3),'YES' if 2*high>=3*entry else 'NO'


def mapping(bars,anchors,pairs):
    grouped=one_per_day(pairs)
    hold=[x for x in grouped if x['state']=='HOLD']
    marks=list(lock(grouped,60))
    outcomes=[forward(bars,i) for i in range(len(bars))]
    winners=[dict(i=i,day=bars[i]['d'],peak_pct=p,end=bars[i+60]['d'])
             for i,(p,ok) in enumerate(outcomes) if ok=='YES']
    waves=list(lock(winners,60))
    main=runs(bars,50,20)
    sub=runs(bars,20,10)
    def links(items,a,b):
        return '|'.join(y['start'] for y in items if y['start']<=b and y['end']>=a)
    for y in sub:
        y['main_overlap']=links(main,y['start'],y['end'])
    for w in waves:
        i=w['i']
        w['main_overlap']=links(main,w['day'],w['end'])
        w['sub_overlap']=links(sub,w['day'],w['end'])
        for key,events in [('K',anchors),('HOLD',hold)]:
            for name,start,end in [('before',-20,-1),('exact',0,0),('after',1,20)]:
                w[key+'_'+name]='|'.join(x['day'] for x in events if start<=x['i']-i<=end)
        w['prior20_complete']=i>=20 and all(x['v'] and not x['reset'] for x in bars[i-20:i+1])
    for a in main:
        seq=[x for x in bars if x['d']<=a['start']]
        i=len(seq)-1
        a['K_to_confirmation']='|'.join(x['day'] for x in anchors if a['start']<=x['day']<=a['confirmed'])
        a['hold_to_confirmation']='|'.join(x['day'] for x in hold if a['start']<=x['day']<=a['confirmed'])
        a['hold_before_low']='|'.join(x['day'] for x in hold if i-20<=x['i']<i)
    samples=[]
    for x in grouped:
        peak,result=outcomes[x['i']]
        samples.append(dict(**x,peak_pct=peak,result=result,independent=x in marks))
    return samples,waves,main,sub,dict(Counter(ok for _,ok in outcomes))


def market_compare(bars,index,anchors,pairs):
    if [x['d'] for x in bars]!=[x['d'] for x in index]:
        raise ValueError('unaligned sessions')
    result=runs(index,20,20)
    pos={x['d']:i for i,x in enumerate(bars)}
    for a in result:
        lo,hi=pos[a['start']],pos[a['confirmed']]
        rel=[k for k in anchors if abs(k['i']-lo)<=20]
        near=min(rel,key=lambda x:abs(x['i']-lo),default=None)
        clean=all(x['v'] and not x['reset'] for x in bars[lo:hi+1])
        def first(events):
            return next((k['day'] for k in events if lo<=k['i']<=hi),'')
        a.update(closest_K=near['day'] if near else '',lag=near['i']-lo if near else None,
                 first_K=first(anchors),first_hold=first([x for x in one_per_day(pairs) if x['state']=='HOLD']),
                 observable=clean,
                 stock_return=round((bars[hi]['c']/bars[lo]['c']-1)*100,2) if clean else None,
                 index_return=round((index[hi]['c']/index[lo]['c']-1)*100,2))
    return result
