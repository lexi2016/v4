"""Target membership takes priority. C requires dated evidence and a verified absence."""
from fuyao import stamp_ms
from sources import *
CATS=['A_NO_NOTICE_TECH_OR_THEME','B_INTRADAY_OR_POSTCLOSE_ONLY','C_PREMARKET_MISSED_BY_DOT','D_OUT_OF_34_TARGET_SCOPE']
HIGH={'FULFILLED_NO_PENDING_CONDITION','PARTIAL_FULFILLMENT_WITH_PENDING_CONDITION'}
def timing(value):
    try:
        x=dt.datetime.fromisoformat(value)
        return x.astimezone(TZ) if x.tzinfo else None
    except (TypeError,ValueError):return None
def textkey(t):return re.sub(r'[\W_]|关于','',t.split('：')[-1].split(':')[-1])
def classify(k,day,d1,union,src,fly,news):
    scope,ann,even=src
    cut=dt.datetime.combine(dt.date.fromisoformat(day),dt.time(8,30),TZ)
    start=dt.datetime.combine(dt.date.fromisoformat(d1),dt.time(15),TZ)
    end=cut.replace(hour=23,minute=59,second=59)
    morning=[(a['display_at'],a['title']) for a in ann['rows'] if k[:6] in a['codes'] and a['available_0830']]
    eve=[a for a in even['notices_rows'] if a['code']==k[:6]]
    hits=morning+[(i.get('publish_time',''),i.get('title','')) for a in eve for i in a['events']+a['prior_notices']]
    seen=[textkey(t) for _,t in hits if t]
    def missed(title):
        title=textkey(title)
        return len(title)>=5 and not any(s and (s in title or title in s) for s in seen)
    pre=[];post=[]
    fl=fly['events'].get(k,[])
    for f in fl:
        at=timing(f['published_at']);title=f.get('source_title','')
        if not at or not start<at<=end or not title or f['fact_status_enum'] not in HIGH:continue
        if at<=cut and missed(title):pre.append((at,title,'隔离飞轮，发布时刻可见性待核'))
        elif at>cut:post.append((at,title,'飞轮'))
    notices,items=news.get(k,([],[]))
    pre_count=len(pre)
    for t in items:
        at=stamp_ms(t['publish_time_ms']);title=t['title']
        if not start<at<=end:continue
        if re.search('股东会|股东大会|融资买入|融券|重仓股|大宗交易|龙虎榜|涨幅|涨停|板块|多点异动|ETF|指数|主力资金',title):continue
        if at>cut:post.append((at,title,'同花顺分时资讯关联，因果未证'))
    for a in notices:
        # Notice list dates are not precise dissemination times. Do not infer premarket availability.
        if not iso(d1)<=a['date']<=iso(day) or not missed(a['title']):continue
        pre_count=len(pre)
    for t in items:
            if textkey(t['title'])!=textkey(a['title']):continue
            at=stamp_ms(t['publish_time_ms'])
            if start<at<=cut:pre.append((at,a['title'],'同花顺公告与分时同题'))
    event=None
    if k not in union and k not in scope:idx=3;note='三池并集外'
    elif k not in scope:idx=3;note='并集内但原目标漏合'
    elif pre:idx=2;event=sorted(pre)[0];note=event[2]
    elif post:idx=1;event=sorted(post)[0];note=event[2]
    else:idx=0;note='未核到盘前硬催化，技术或题材为推断'
    return dict(dot_class=CATS[idx],dot_reason=note,dot_target=int(k in scope),evening_covered=int(bool(eve)),
        morning_seen=int(bool(morning)),morning_title=' | '.join(dict.fromkeys(title for _,title in morning)),
        morning_display_at=' | '.join(str(at) for at,_ in morning),flywheel_count=fly['counts'].get(k,0),flywheel_high_in_window=pre_count,
        evidence_title=event[1] if event else '',evidence_time=event[0].isoformat() if event else '')
