"""Single ticker implementation of HTFZ-038. No ranking re-fit or cross sectional reconstruction."""
import os
import numpy as np
import pandas as pd
from pathlib import Path
from source import inputs,adjust,checked,CODE
anchors=['20190103','20190704','20191216','20200701','20251022','20251104','20251114','20251128']
def features(x):
    x=x.copy()
    p,o,h,l,c,v,m=[x[n] for n in 'prev o h l c v m'.split()]
    x['ret']=100*(c/p-1)
    x['amp']=100*(h-l)/p
    x['clv']=(c-l)/(h-l)
    x['body']=100*(c-o).abs()/p
    x['vr']=v/v.rolling(20).mean()
    x['vr5']=v/v.rolling(5).mean()
    x['key']=(c>o)&(x.ret>=4-1e-8)&(x.vr>=1.5)&(2*c>=h+l-1e-8)&(h>l)
    x['s1']=(h>=.95*h.rolling(20).max())&(x.vr>=2)&((x.ret<=-4+1.e-8)|((h>l)&((h-np.maximum(o,c))>=.35*(h-l)-1e-10)&(x.clv<=.5)))
    x['ladder']=((c<o)&(c.shift()<o.shift())&(c<l.shift())&(v>v.shift()))|((c.diff()<0).rolling(3).sum().eq(3)&(v.diff()>0).rolling(2).sum().eq(2))
    x['limit']=np.rint(c*100)>=np.floor(p*110+.50000001)
    x['m20']=m.rolling(20).mean()
    x['dy']=100*(c/x.y-1)
    # nearest qualifying prior K, never replace a failed recent anchor with an older one
    t=pd.Series(x.index,dtype=float).where(x.key).shift().ffill()
    age=x.index.to_numpy()-t
    x['T']=t.where(age<=5,-1).astype(int)
    prior_lows=l.to_numpy()[x['T'].clip(lower=0)]
    x['gap']=x.i.diff(29).ne(29)|x.action.rolling(29).sum().gt(0)
    # compare each close to the running maximum of earlier highs inside exactly this ten-day window
    plunge=np.zeros(len(x),dtype=bool)
    for j in range(9):
        plunge |= (c.shift(j)<=.85*h.shift(j+1).rolling(9-j).max()).to_numpy()
    bad=pd.DataFrame({
        '预热不足':x.y.isna()|x.r60.isna(),'停牌缺口或除权':x.gap,'ST':x.st.eq('ST'),
        '均额不足':x.m20<5e7,'黄线下':c<x.y,'60日≥50%':x.r60>=50,
        '无启动K':x['T']<0,'量未缩':(x.vr5>.85)&(x.vr>.75),
        '振幅>6%':x.amp>6,'实体>2.5%':x.body>2.5,
        'S1':x.s1.rolling(10).max().eq(1),'放量下台阶':x.ladder.rolling(10).max().eq(1),
        'A杀':plunge,'连板':x.limit.rolling(2).sum().rolling(9).max().eq(2),
    })
    for name in ('未回落','收破T0低点','支撑失守'):bad[name]=False
    for n in range(1,6):
        same=age.eq(n)
        bad.loc[same,'未回落']=c.ge(c.rolling(n+1).max())[same]
        bad.loc[same,'收破T0低点']=c.rolling(n+1).min().lt(prior_lows)[same]
        bad.loc[same,'支撑失守']=((c<x.y)&(c<(o+c).shift(n)/2))[same]
    x['hit']=~bad.any(axis=1)
    x['why']=['、'.join(bad.columns[a]) for a in bad.to_numpy()]
    x['keywhy']=['、'.join(k for k,b in [('非阳',r.c<=r.o),('涨<4%',r.ret<4-1e-8),('量<1.5',r.vr<1.5),('下半区',2*r.c<r.h+r.l-1e-8),('无振幅',r.h<=r.l)] if b) for r in x.itertuples()]
    return x

def ledger(x,days):
    loc={v:i for i,v in enumerate(x.i)}
    ans=[]
    for k in x.index[x.hit]:
        t=int(x.at[k,'T']);r=x.iloc[k];s=x.iloc[t]
        e=loc.get(r.i+1)
        state='正常参考'
        if e is None:state='次日停牌或缺报' if r.i+1<len(days) else '次日未到'
        elif x.at[e,'o']==x.at[e,'l']==x.at[e,'h']:state='一字板，成交未证'
        elif x.at[e,'limit'] and x.at[e,'o']==x.at[e,'h']:state='开盘涨停，成交未证'
        row={'代码':CODE,'日期':r.day,'路线':'B','前复权收盘':r.qc,'原收盘':r.c,'白线':r.W,'黄线':r.Y,'VR5':r.vr5,'VR20':r.vr,'振幅%':r.amp,'实体%':r.body,'距黄线%':r.dy,'60日涨幅%':r.r60,'20日均额万元':r.m20/1e4,
             '异动K':s.day,'异动涨幅%':s.ret,'异动VR20':s.vr,'间隔':k-t,'次日':str(days[r.i+1]) if r.i+1<len(days) else None,'次开原价':x.at[e,'o'] if e is not None else None,'次开前复权':x.at[e,'qo'] if e is not None else None,'开盘状态':state,'ST状态':r.st,'A2及原双锁':'无截面记录/未计算'}
        for n in (20,40,60):
            j=loc.get(r.i+n); ss=x.loc[(x.i>r.i)&(x.i<=r.i+n)]
            full=e is not None and j is not None
            status='完整' if len(ss)==n else '中间缺报，峰值仅已报价' if full else '未到期' if r.i+n>=len(days) else '缺开盘或期末'
            row.update({f'H{n}期末':str(days[r.i+n]) if r.i+n<len(days) else None,
                f'H{n}最高%':100*(ss.qh.max()/x.at[e,'qo']-1) if full else None,
                f'H{n}收盘净%':100*(x.at[j,'qc']*9970/(x.at[e,'qo']*10045)-1) if full else None,
                f'H{n}状态':status})
        ans.append(row)
    return pd.DataFrame(ans)

if __name__=='__main__':
    raw,events,days,audit=inputs()
    x=features(adjust(raw,events))
    y=ledger(x,days)
    print(len(y),audit)
    print(y[['日期','异动K','次开原价','H20最高%','H20收盘净%','H40最高%','H40收盘净%','H60最高%','H60收盘净%','H60状态','ST状态']].round(2).to_string(index=False))
    for d in anchors:
        z=x[x.day<d].tail(10)
        print(d,'hits',list(z[z.hit].day),'T0',list(z[z.key].day))
