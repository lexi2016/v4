"""Two frozen arms, signals only. Evaluate outcomes in a fresh process."""
import sys
import numpy as np
import pandas as pd
from guard import Z,SRC,table,sha,write,csv,datetime,audit
from market import load,PLAN

def time_rank(f,n=120):
    return f.rolling(n).rank(pct=True)

def signals(a,days,codes):
    o,h,l,c,v=[a[k] for k in ['o','h','l','c','vol']]
    bm=a['bm']
    def cs(x):
        s=x.where(bm)
        return s.sub(s.median(axis=1),axis=0).rank(axis=1,pct=True)
    w=c.ewm(span=10,adjust=False).mean().ewm(span=10,adjust=False).mean()
    y=sum(c.rolling(k).mean() for k in (14,28,57,114))/4
    span=h-l
    clv=((c-l)/span).where(span.ne(0),.5)
    body=((c-o)/span).where(span.ne(0),0.)
    absbody=(c-o).abs()/c.shift()
    med_body=absbody.rolling(120).median().shift()
    med_vol=v.rolling(120).median().shift()
    strong=(c>o)&(clv>=.6)
    wide=(absbody>med_body)&(v>med_vol)
    key=(c>o)&(c>c.shift())&wide&(clv>=.5)
    down=(c<o)|(c<c.shift())
    s1=(h>=h.rolling(20).max())&(v>=v.rolling(60).max())&((c<o)|((h-np.maximum(o,c)>(c-o).abs())&(clv<=.5)))
    s1_clear=s1.rolling(10).max().eq(0)
    rs=c/a['index']
    rs_pct=cs(time_rank(rs))
    nh=(rs>=rs.rolling(20).max())|(rs>=rs.rolling(60).max())
    relative=nh.rolling(20).max().eq(1)&(rs>rs.shift(20))
    rs20=(rs/rs.shift(20)-1)*100
    tr=np.maximum(h-l,np.maximum(abs(h-c.shift()),abs(l-c.shift())))
    atr=tr.rolling(14).mean()
    buffer=np.maximum((np.minimum(o,c)-l).rolling(120).median(),a['factor']*.01)
    hist=a['ok'].rolling(140).sum().eq(140)
    el=((c>=c.shift(20)*1.5)|a['limit']).rolling(60).mean().shift(60)
    overnight=np.log(a['open']/a['pre_close'])
    intra=np.log(c/o)
    ov=overnight.rolling(120).sum()/(overnight.abs()+intra.abs()).rolling(120).sum()
    ovq=cs(ov)
    bleed=(ov<0)&(ovq<=.25)
    avgclv=clv.rolling(120).mean()
    avgbody=body.rolling(120).mean()
    support_q=(cs(avgclv)+cs(avgbody))/2
    vr=v/v.rolling(60).mean()
    vrq=cs(time_rank(vr,61))
    clvq=cs(time_rank(clv))
    eq=cs(el)
    base=hist&bm&relative&s1_clear&(w>=y)
    tennis=((l<w)&(c>=w))|((l<y)&(c>=y))|((c.shift()<w.shift())&(c>=w))|((c.shift()<y.shift())&(c>=y))
    strength=strong|tennis
    score=(rs_pct+eq+ovq+support_q+vrq.where(strength,1-vrq)+clvq)/6
    vals=dict(price=c,W=w,Y=y,atr=atr,buffer=buffer,rs_rank=rs_pct,rs20_pct=rs20,
              ov_share=ov,ov_rank=ovq,clv=clv,clv120=avgclv,body_pos120=avgbody,
              elasticity=el,dna_rank=eq,vr60=vr,vr60_rank=vrq,score2=score,cap_rank=a['cap'])
    flags=dict(bleed=bleed,tennis=tennis,strong=strong)
    val={k:x.to_numpy() for k,x in {**vals,**flags}.items()}
    key,neg,op,hi,lo,cl,vol,brave,heated,white,factor=[x.to_numpy() for x in (key,down,o,h,l,c,v,strong,wide,w,a['factor'])]
    rows=[]
    for i,j in zip(*np.where(base.to_numpy())):
        ks=np.flatnonzero(key[i-20:i,j])
        if not len(ks):
            continue
        k=i-20+ks[-1]
        after=slice(k+1,i+1)
        if not ((lo[after,j]<lo[k:i,j])|(cl[after,j]<cl[k:i,j])).any():
            continue
        yin=vol[after,j][neg[after,j]]
        yratio=yin.max()/vol[k,j] if yin.size else 0.
        if yratio>=.75:
            continue
        floor=lo[after,j].min()
        d={key_:x[i,j] for key_,x in val.items()}
        close=cl[i,j]
        parallel=brave[i,j] and heated[i,j] and close>=cl[k,j]
        if parallel or (brave[i,j] and close>=hi[k,j]):
            shape='B2'
        elif close>=white[i,j] and floor>=lo[k,j]:
            shape='B3'
        elif close>=d['Y'] and (d['tennis'] or d['strong']):
            shape='B1'
        else:
            continue
        r1=shape!='B1' and floor>=lo[k,j] and white[i,j]>white[i-1,j]
        level=max((x for x in [floor,d['Y']] if x<close),default=np.nan)
        risk=(close-level)/d['atr']
        d.update(day=days[i],code=codes[j],i=i,t0=days[k],anchor_index=k,pattern=shape,parallel=parallel,
                 r1=r1,low_after=floor,t0_volume=vol[k,j],max_yin_ratio=yratio,anchor_low=lo[k,j],
                 support=level,risk_atr=risk,hfq=factor[i,j],elastic_cut=days[i-60],
                 risk_ok=0<risk<=1,stop=level-d['buffer'])
        rows.append(d)
    f=pd.DataFrame(rows)
    result=[]
    for arm,g in [('R1',f[f.r1]),('R2',f)]:
        for layer,u,col in [(1,g,'rs_rank'),(2,g[g.risk_ok&~g.bleed&g.score2.notna()],'score2')]:
            r=u.sort_values(['day',col,'code'],ascending=[True,False,True]).copy()
            r['rank']=r.groupby('day').cumcount()+1
            r['arm']=arm
            r['layer']=layer
            r['score']=r[col]
            result.append(r)
    return pd.concat(result,ignore_index=True).sort_values(['day','arm','layer','rank']).reset_index(drop=True)

def live(df,a,days,codes):
    names=table('names',['ts_code','name']).set_index('ts_code').name
    assert names.index.is_unique
    g=df[(df.day==days[-1])&(df.layer==2)&(df['rank']<=10)].copy()
    g['name']=g.code.map(names)
    g['watch_date']='20261216'
    g['top200_1215_rank']=g.code.map(a['top'].loc['20261215'])
    g['in_top200_1215']=g.top200_1215_rank<=200
    g['prior_day_selected']=[((df.day==days[-2])&(df.code==r.code)&(df.layer==2)&(df.arm==r.arm)&(df['rank']<=10)).any() for r in g.itertuples()]
    g['status']='观察，次开复核'
    for col in ['price','W','Y','atr','support','low_after','stop','buffer','anchor_low']:
        g[col]=g[col]/g.hfq
    g['next_open_max']=g.support+g.atr
    assert g.name.notna().all() and g.risk_atr.between(0,1).all()
    return g[['watch_date','day','arm','rank','code','name','pattern','score','rs_rank','rs20_pct','ov_share','ov_rank',
              'bleed','clv','strong','clv120','body_pos120','elastic_cut','elasticity','dna_rank','vr60','vr60_rank',
              't0','t0_volume','max_yin_ratio','parallel','tennis','price','W','Y','low_after','support','atr',
              'risk_atr','next_open_max','buffer','stop','top200_1215_rank','in_top200_1215','prior_day_selected','status']]

def main():
    pilot=sys.argv[1]=='pilot'
    assert not (Z/'seal.json').exists()
    a,days,codes=load('20260807' if pilot else '20261215')
    f=signals(a,days,codes)
    assert f.max_yin_ratio.lt(.75).all() and f.W.ge(f.Y).all()
    assert (f.t0<f.day).all() and (f.elastic_cut<f.day).all()
    print('rows',len(f),f.groupby(['arm','layer']).size().to_dict(),flush=True)
    if pilot:
        csv('prefix',f)
        return
    q=pd.read_csv(Z/'prefix.csv',dtype={'day':str,'code':str,'t0':str,'elastic_cut':str})
    pd.testing.assert_frame_equal(f[f.day<='20260807'],q,check_dtype=False,atol=1e-9,rtol=1e-9)
    picks=f[f['rank']<=10].copy()
    assert not picks.duplicated(['arm','layer','day','code']).any()
    csv('frozen',picks)
    csv('counts',f.groupby(['day','arm','layer']).size().reset_index(name='candidates'))
    watch=live(f,a,days,codes)
    csv('live',watch)
    print('live',watch.groupby('arm').size().to_dict())
    assert not audit['denied']
    write('seal.json',dict(at=datetime.now().astimezone().isoformat(),plan=PLAN,prefix=len(q),
        files={k:sha(Z/k) for k in ['frozen.csv','counts.csv','live.csv']},
        source={k:sha(SRC/k) for k in ['market.py','guard.py','select055.py']},days=days,
        inputs=audit['files']))
    print('seal',sha(Z/'seal.json'))

if __name__=='__main__':
    main()
