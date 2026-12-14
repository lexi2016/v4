from quotes import *
import csv,collections
import pandas as pd
sys.path[:0]=[os.environ['Q'],os.environ['CLOCK']]
import card_rules,clocks
rules=card_rules.bind(Path(os.environ['Z'])/'rules.py')
event=json.loads(Path('evidence/events.json').read_bytes())
registry={x['code']:x for x in csv.DictReader((Path(os.environ['A'])/'card/top100.csv').open(encoding='utf-8-sig'))}
cal=[d for d in json.loads((Path(os.environ['H'])/'app/hkex_sessions_2026_2027.json').read_bytes())['session_dates'] if '2026-01-01'<=d<='2026-12-11']

def vetoes(o,h,l,c,v):
    w,y,ma20,v5,*_=rules.indicators(h,l,c,v)
    key=rules.key_signals(o,h,l,c,v,w,y,ma20,v5)
    hits=[]
    for i in range(len(c)-10,len(c)):
        vr=v[i]/np.mean(v[i-20:i])
        g=c[i]/c[i-1]-1
        body=abs(o[i]-c[i])
        upper=h[i]-max(o[i],c[i])
        red=c[i]<o[i]
        if vr>=2 and (red or upper>1.5*body or g<.01):hits.append((i,'异常倍量'))
        if i<len(c)-5:continue
        high=c[i]>=1.20*min(l[i-19:i+1]) and c[i]>=.90*max(h[i-19:i+1])
        loud=v[i]>=1.5*np.mean(v[i-5:i])
        span=h[i]-l[i]
        tests={'A杀大跌':g<=-.06 and red,
               '顶部大风车':high and loud and upper>=.4*span and min(o[i],c[i])-l[i]>=.25*span,
               '高位放量大阴':high and loud and red and body>=.55*span,
               '顶部放量滞涨':key[6][i] or (high and loud and g<=.02),
               '阴包阳':red and c[i-1]>o[i-1] and o[i]>=c[i-1] and c[i]<=o[i-1],
               '四分之三阴量假突破':key[5][i],
               '阶梯放量下跌':c[i]<c[i-1]<c[i-2] and v[i]>v[i-1]>v[i-2] and red}
        hits.extend((i,k) for k,val in tests.items() if val)
    return hits

def run(r):
    code=r['code'];reg=registry[code];k=reg['issuer'][3:]
    news=event['events'].get(k,[])
    official=reg['status'] if reg['status'].startswith('X') else ''
    out=dict(rank=r['rank'],code=code,name=r['name'],issuer=reg['issuer'],official=official,
             lock_or_notice=reg['notice_or_lock_end'],links=reg['official_links'],
             event='|'.join(x['signal'] for x in news),event_urls='|'.join(x['primary']['url'] for x in news),
             tier='X',reason=official or '数据不足',QFQ='UNKNOWN',clock='UNKNOWN')
    try:
        if code=='HK.02963':return out
        bars,key,digest,url=get(r,'qfq')
        raw,rkey,rdigest,_=get(r,'')
        dates=[a[0] for a in bars]
        assert [a[0] for a in raw]==dates and dates[-1]==cal[-1]
        assert rkey=='day'
        q=np.array([b[1:] for b in bars],float)
        a=np.array([b[1:] for b in raw],float)
        n=len(dates)
        out.update(bars=n,first=dates[0],last=dates[-1],source=url,sha256=digest,raw_sha256=rdigest,
                   adjustment_key=key,changed=int(np.any(q[:,:4]!=a[:,:4],axis=1).sum()))
        assert abs(q[-1,1]-float(r['d1_close_hkd']))<.00051 and np.allclose(a[-1,:4],q[-1,:4],atol=.0005)
        assert np.isfinite(q).all() and np.all(q>0) and np.array_equal(q[:,4],a[:,4])
        assert key=='qfqday' or (key=='day' and np.array_equal(q,a))
        if key=='day':
            back,hkey,hdigest,_=get(r,'hfq')
            out['hfq_sha256']=hdigest
            assert hkey=='day' and [x[0] for x in back]==dates and np.array_equal(q,np.array([x[1:] for x in back],float))
        o,c,h,l,v=q.T
        assert np.all((h>=np.maximum(o,c))&(l<=np.minimum(o,c)))
        complete=dates==[d for d in cal if d>=reg['listing_date']]
        missing=set(cal[cal.index(dates[0]):])-set(dates)
        out.update(QFQ='EXPLICIT' if key=='qfqday' else 'DAY_IDENTITY',missing=len(missing),
                   listing_complete=complete,close=c[-1],change=round((c[-1]/c[-2]-1)*100,3))
        if n<60 or n<180 and not complete or missing:return out
        path=np.full((len(c),1),True)
        path[1:,0]=(abs(c[1:]/c[:-1]-1)<.3)&(abs(o[1:]/c[:-1]-1)<.3)
        with np.errstate(all='ignore'):
            slow,fast=(clocks.sortino(c[:,None],path,t) for t in (60,15))
            color=clocks.masks(slow,fast)[1][:,0]
            tags=['黄绿橙红'[t] if t>=0 else '未知' for t in color]
            diag=card_rules.features(rules,[o,h,l,c,v],verified_qfq=True,complete_since_listing=complete,veto=False)
            hits=vetoes(o,h,l,c,v)
        out.update(diag,clock=tags[-1],s1='|'.join(dates[i]+k for i,k in hits),
                   turns='|'.join(dates[i]+tags[i-1]+'→'+tags[i] for i in range(n-5,n)
                                  if (tags[i-1],tags[i]) in [('红','黄'),('黄','绿')]),
                   shrink_low_J=bool(v[-1]<=.82*v[-2] and diag['J']<=25))
        reason=official or ('SWEEP' if any(x['risk'] for x in news) else
                '公告未核' if k in event['unknown'] else
                '双钟'+tags[-1] if tags[-1] not in ('绿','黄') else
                hits[0][1] if hits else '')
        if reason:out['reason']=reason
        else:
            tier=('A' if any('UNVERIFIED' not in x['signal'] for x in news) else 'B') if out['B1'] else (
                  '超B1' if out['super_B1'] else 'B3' if out['B3'] else
                  'C转强' if out['turns'] else 'C等回调' if tags[-1]=='绿' and out['J']>25 else '观察')
            out.update(tier=tier,reason='')
    except (ValueError,KeyError,IndexError,TypeError,AssertionError,RuntimeError,requests.RequestException) as exc:
        import traceback
        out.update(error=type(exc).__name__+'@'+str(traceback.extract_tb(exc.__traceback__)[-1].lineno))
    return out

if __name__=='__main__':
    rows=pool()
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        records=list(ex.map(run,rows[:3] if sys.argv[1]=='test' else rows))
    df=pd.DataFrame(records)
    df.to_csv(sys.argv[1]+'.csv',index=False,encoding='utf-8-sig')
    print(collections.Counter(r['tier'] for r in records),collections.Counter(r.get('error') for r in records))
    print(df[['rank','code','tier','reason','QFQ']].head())
