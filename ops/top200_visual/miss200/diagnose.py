"""Ex-post R06B screen distances are separate from the frozen models."""
from sources import *
import math
import numpy as np
BUCKETS=['大市值趋势','抱团高开','核心漏网','破黄线反抽','次新或数据不足待核']
def finite(t):return t is not None and math.isfinite(t)
def fmt(t):return f'{t:.5f}' if finite(t) else 'NA'
def clean_num(d):
    return {k:(None if isinstance(v,float) and not finite(v) else v.item() if isinstance(v,np.generic) else v) for k,v in d.items()}
def history(cfg,h,days,d1,codes,p):
    # Verified HTFZ A-share history + official market sessions through the signal close only.
    def piece(name):
        role=name+'_'+d1[:4]+'.parquet'
        m=h['inputs'][role]
        path=safe(m['path'])
        need(path.name==role and path.resolve().is_relative_to(Path(cfg['htfz']).resolve().parent)
             and path.parent.name=='pure_year_data','HT_RECEIPT_ROLE')
        p[name]=checked(m['path'],m)
        return pq.read_table(m['path'],filters=[('ts_code','in',list(codes)),('trade_date','<=',d1)]).to_pandas()
    q=piece('quotes');mv=piece('market_value')
    need(not q.duplicated(['ts_code','trade_date']).any(),'DUPLICATE_HISTORY')
    last=q.trade_date.max()
    adds=[]
    for day in days:
        if last<day<=d1:
            qq=quotes(cfg,day,p)
            for k in codes&qq.keys():
                a=qq[k]
                if a['amount_cny']>0 and a['volume_shares']>0 and a['prev_close']>0:
                    adds.append(dict(ts_code=k,trade_date=day,open=a['open'],close=a['close'],low=a['low'],high=a['high'],
                                     pre_close=a['prev_close'],amount=a['amount_cny'],vol=a['volume_shares']))
    if adds:q=pd.concat([q,pd.DataFrame(adds)],ignore_index=True)
    path=annual_market_values(cfg,d1[:4],p)
    base=pq.read_table(path,columns=['ts_code','trade_date','total_share','float_share'],
            filters=[('ts_code','in',list(codes)),('trade_date','<=',d1)]).to_pandas()
    def latest(a):return a.sort_values('trade_date').drop_duplicates('ts_code',keep='last').set_index('ts_code').to_dict('index')
    cap=latest(base);flt=latest(mv)
    return {k:g.sort_values('trade_date') for k,g in q.groupby('ts_code')},cap,flt

def wave(k,g,dates,st,cutoff):
    td=g.trade_date.tolist()
    o,h,l,c,prev,v,a=[g[f].astype(float).to_numpy() for f in 'open high low close pre_close vol amount'.split()]
    n=len(c);hc=g.hfq_factor.to_numpy(copy=True,dtype=float)
    for i in range(n):
        if not finite(hc[i]):hc[i]=hc[i-1]*(c[i-1]/prev[i] if abs(prev[i]/c[i-1]-1)>1e-5 else 1) if i else 1
    adj=c*hc
    w=pd.Series(adj).ewm(span=10,adjust=False).mean().ewm(span=10,adjust=False).mean().iloc[-1]/hc[-1]
    y=sum(adj[-i:].mean() for i in [14,28,57,114])/4/hc[-1] if n>=114 else np.nan
    r=(c/prev-1)*100;amp=(h[-1]-l[-1])/prev[-1]*100;body=(c[-1]-o[-1])/prev[-1]*100
    vr=v/pd.Series(v).rolling(20).mean().to_numpy();v5=v[-1]/v[-5:].mean() if n>=5 else np.nan
    daily=lambda t:100*(adj[-1]/adj[-1-t]-1) if n>t else np.nan
    flags=[];gate=[]
    wide=k.startswith(('30','68'))
    lim=np.rint(c*100)>=np.floor(prev*(120 if wide else 110)+.50000001)
    if k.endswith('.BJ'):flags.append('北交所')
    if st:flags.append('ST')
    if n<61 or td[-30:]!=dates[-30:] or n<30:flags.append('历史/连续性不足')
    if n>=30 and np.any(abs(prev[-29:]/c[-30:-1]-1)>1e-5):flags.append('除权断点')
    if not finite(y) or not finite(w):flags.append('双线未成熟')
    cash=a[-20:].mean()/1e8
    def test(name,delta):
        if finite(delta) and delta>0:gate.append((name,float(delta)))
    test('20日均额<0.5亿',1-cash/.5)
    test('收盘低于黄线',1-c[-1]/y)
    if daily(60)>=50:gate.append(('60日涨幅≥50%',max(.000001,daily(60)/50-1)))
    test('VR5>0.85且VR20>0.75',min(v5/.85,vr[-1]/.75)-1)
    test('振幅超'+('8%' if wide else '6%'),amp/(8 if wide else 6)-1)
    test('实体绝对值>2.5%',abs(body)/2.5-1)
    zs=False
    for i in range(max(n-10,0),n):
        span=h[i]-l[i]
        if i>=20:
            zs|=bool(h[i]*hc[i]>=.95*max(h[i-20:i]*hc[i-20:i]) and h[i]*hc[i]>=1.15*min(l[i-20:i]*hc[i-20:i]) and
                     v[i]>=1.5*v[i-5:i].mean() and o[i]*hc[i]>adj[i-1] and c[i]<=.96*o[i])
        if i>=19 and h[i]>=.95*h[i-19:i+1].max() and vr[i]>=2 and (r[i]<=-4+1e-6 or
            (span>1e-12 and h[i]-max(o[i],c[i])>=.35*span-1e-10 and c[i]-l[i]<=.5*span)):flags.append('10日S1')
        if i>=1 and ((c[i]<o[i] and c[i-1]<o[i-1] and c[i]<l[i-1] and v[i]>v[i-1]) or
            (i>=3 and adj[i]<adj[i-1]<adj[i-2]<adj[i-3] and v[i]>v[i-1]>v[i-2])):flags.append('放量阶梯跌')
        if i>max(n-10,0):
            if c[i]<=max(h[max(n-10,0):i])*.85:flags.append('10日回撤≥15%')
            if lim[i] and lim[i-1]:flags.append('10日连板')
    keys=[i for i in range(max(0,n-6),n-1) if c[i]>o[i] and r[i]>=4-1e-6 and vr[i]>=1.5 and 2*c[i]>=h[i]+l[i]-1e-8 and h[i]>l[i]]
    t=keys[-1] if keys else None
    depth=score=None;bad=[]
    if t is not None:
        depth=100*(1-c[-1]/max(c[t:]))
        if depth<=0:bad.append('未回调')
        if min(c[t:])<l[t]:bad.append('收盘破T0低点')
        if c[-1]<y and c[-1]<(o[t]+c[t])/2:bad.append('破支撑')
        if finite(y) and v5*vr[-1]>0:
            score=r[t]*vr[t]*(c[t]-l[t])/(h[t]-l[t])*(1-amp/(16 if wide else 12))/math.sqrt(v5*vr[-1])/(1+min(abs(c[-1]/w-1),abs(c[-1]/y-1))*100)
    reason='无前期强势异动波' if t is None else '回调结构不符' if bad else '其他门禁'
    if t is not None and not (bad or flags or gate):
        reason='其他门禁'
        flags.append('通过结构但分数低于第10名' if finite(cutoff) and finite(score) and score<cutoff else '排名/口径待核')
    near=t is not None and not bad and not flags and len(gate)==1 and gate[0][1]<=.1
    reason_text='、'.join(dict.fromkeys(bad+flags+[z[0] for z in gate]))
    return clean_num(dict(history_bars=n,ht_prev_session=dates[-2],two_limit=int(n>=2 and lim[-1] and lim[-2]),ret5_pct=daily(5),ret20_pct=daily(20),ret60_pct=daily(60),S1_10d=int(zs),
            avg_amount20_yi=cash,body_pct=body,HT_white=w,HT_yellow=y,HT_VR5=v5,HT_VR20=vr[-1],
            T0=td[t] if t is not None else None,T0_ret_pct=r[t] if t is not None else None,T0_VR20=vr[t] if t is not None else None,
            T0_low=l[t] if t is not None else None,pullback_days=n-1-t if t is not None else None,pullback_pct=depth,
            HT_struct_score=score,HT_cutoff=cutoff,HT_reason=reason,HT_gates=reason_text,HT_edge=gate[0][1] if near else None))

def diagnostic(k,t,prior,signal,cap,mv,model,scope,wa):
    vs,bs,hs,scores,common,h=model
    c=signal.get('close');w=signal.get('zge_white_line');y=signal.get('zge_yellow_line');j=signal.get('J')
    def ratio(n):
        d=signal.get('vol_ma'+str(n))
        return signal['vol']/d if finite(d) and d>0 else None
    v5,v20=ratio(5),ratio(20)
    capval=cap.get('total_share');total=capval*c/1e4 if finite(capval) and finite(c) else None
    floating=mv.get('circ_mv')
    flt=floating/1e4*prior['close']/prior['prev_close'] if finite(floating) and prior and mv['trade_date']==wa['ht_prev_session'] else None
    if finite(floating) and mv['trade_date']==signal.get('trade_date'):flt=floating/1e4
    entry=[f for f in ENTRY if str(signal.get(f)).lower() in ('1','true','1.0','y','yes','t')]
    vr='已命中' if k in vs else '无D-1记录' if not signal else '7项入口信号均未触发' if not entry else '有入口，未获B2/B3候选角色，分项分数未发布'
    row=scores.get(k,{})
    def val(n):return float(row[n]) if row.get(n) else None
    rank=val('rank');edge=val('edge20_percentile')
    if k in bs:br='已命中'
    elif k not in common:
        br='不在D-1签名公共池'
        if k.startswith(('68','92')):br+='，非主板/创业板'
        elif 'ST' in prior['name'].upper():br+='，ST'
    elif not row and wa['avg_amount20_yi']<.5:br='20日均额低于0.5亿元'
    elif not row and wa['avg_amount20_yi']>=1.5:br='20日均额≥1.5亿元'
    elif not row:br='公共池有记录，未进入Light评分集，细因未发布'
    elif row['edge20_pass']!='True':br='EDGE20分位'+fmt(edge)+'>0.80' if finite(edge) else 'EDGE20缺失'
    elif finite(rank):br=f'过EDGE，排名{int(rank)}>{len(bs)}'
    else:br='无有效排名'
    gap=(t['open']/t['prev_close']-1)*100
    blocked=[];dist=[]
    short=wa['history_bars']<25 or not all(map(finite,[j,v5,v20,c,w,y,total,wa['ret20_pct']]))
    if wa['two_limit']:blocked.append('连板防追高')
    if short:blocked.append('次新/指标不全')
    if k.endswith('.BJ'):blocked.append('北交所')
    if 'ST' in prior['name'].upper() or '退' in prior['name']:blocked.append('ST/退')
    if wa['S1_10d']:blocked.append('10日S1')
    def check(label,num,threshold,lower=False):
        if not finite(num):return
        loss=(threshold-num if lower else num-threshold)/abs(threshold)
        if loss>0:
            dist.append((label+'='+fmt(num)+('<' if lower else '>')+fmt(threshold),loss))
    check('J',j,13);check('VR5',v5,.85);check('VR20',v20,.85)
    check('总市值亿',total,30,True);check('总市值亿',total,300)
    if finite(y) and y>0:
        check('收盘对黄线',c,y,True);check('白线对黄线',w,y,True)
    if finite(wa['ret20_pct']) and wa['ret20_pct']>=20:blocked.append('前20日涨幅≥20%防追高')
    be=None
    if k in common and k not in bs:
        if not row and br.startswith('20日'):
            avg=wa['avg_amount20_yi']
            be=1-avg/.5 if avg<.5 else avg/1.5-1
        elif finite(edge) and edge>.8:be=edge/.8-1
        elif finite(rank) and bs:be=rank/len(bs)-1
    hit=k in vs|bs|hs
    near=not blocked and len(dist)==1 and dist[0][1]<=.1
    verdict='双核已有命中' if k in vs|bs else '待核' if short else '阈值边缘待复核' if near else '规则合理拦截' if blocked or dist else '诊断通过但池外'
    if k in hs:wa.update(HT_reason='已在HTFZ 10股中但早间命名漏合' if k not in scope else '已命中',HT_gates='',HT_edge=None)
    if short:bucket=4
    elif total>300:bucket=0
    elif gap>=3-1e-8 or wa['two_limit']:bucket=1
    elif c<y or w<y:bucket=3
    else:bucket=2
    return clean_num(dict(V4_PREMARKET=int(k in vs),B1_60=int(k in bs),HTFZ=int(k in hs),union_hit=int(hit),
        five_bucket=BUCKETS[bucket],gap_pct=gap,close_D1=c,J=j,VR5=v5,VR20=v20,amp_pct=signal.get('amplitude_pct'),
        white=w,yellow=y,C_ge_Y=int(c>=y) if finite(y) else None,W_ge_Y=int(w>=y) if finite(y) and finite(w) else None,
        total_mv_yi_est=total,total_anchor=cap.get('trade_date'),float_mv_yi_est=flt,float_anchor=mv.get('trade_date'),
        V4_entry='|'.join(entry),V4_reason=vr,B1_reason=br,B1_common=int(k in common),B1_gate_distance=be,B1_edge_pct=edge,
        B1_rank=rank,B1_score=val('final_score'),B1_cutoff=min((float(scores[i]['final_score']) for i in bs),default=None),
        review_text='、'.join(blocked+[a for a,b in dist]) or '未见诊断阻断',review_verdict=verdict,
        review_blocks=len(blocked)+len(dist),V4_review_edge=dist[0][1] if near and k not in vs|bs else None,**wa))
