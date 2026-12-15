"""Single label pass after frozen 055 signal checks."""
import json
import numpy as np
import pandas as pd
from ledger import pair,benchmarks,bootstrap,holm,rematch
from market import load
from guard import Z,SRC,CORE,sha,verified,audit,csv,write

SEAL='cd029a14d24c1a8c11fe30edb6fb81fe7cb02f8dcc5a27636e3560c953619185'

def recall(t,a,days,codes):
    labels=pd.read_csv(verified(CORE),usecols=['信号日','榜日T','代码'],dtype=str)
    labels.columns=['day','board_day','code']
    assert len(labels)==198 and not labels.duplicated(['day','code']).any()
    assert all(days.index(k)==days.index(d)+1 for d,k in zip(labels.day,labels.board_day))
    period=days[-21:]
    board=a['top'].loc[period]
    r,j=np.where(board.le(200))
    full=pd.DataFrame(dict(day=[days[len(days)-22+i] for i in r],board_day=[period[i] for i in r],
                           code=[codes[i] for i in j],board_rank=board.values[r,j]))
    assert len(full)==4200
    out={}
    for arm,g in t[t.layer.eq(2)].groupby('arm'):
        k=set(zip(g.day,g.code))
        for f in [full,labels]:
            f[arm]=[x in k for x in zip(f.day,f.code)]
        out[arm]=dict(core_hits=int(labels[arm].sum()),core_n=len(labels),core_pct=100*labels[arm].mean(),
                      top21_hits=int(full[arm].sum()),top21_n=len(full),top21_pct=full[arm].mean()*100,
                      dec15_hits=int(full.loc[full.board_day=='20261215',arm].sum()))
    for f in [labels,full]:
        f['union']=f.R1|f.R2
    return out,labels,full

def report(g,bm,stage,p,arm,ref,rec):
    q=g[g.E0.notna()]
    y=q[p]
    perday=q.groupby('day')[p].mean()
    sc=bm.loc[perday.index]
    paired=perday-sc.bm
    e0=q.E0
    left=y.le(-15).mean()
    big=y.ge(50)
    def lift(rate,col):
        den=sc[col].sum()/sc.n.sum()
        return rate/den if den else np.nan
    diff=(perday-ref).dropna()
    d=dict(arm=arm,layer=stage,exit=p,window_days=len(bm),warmup_days=139,
           tickets=len(g),avg_tickets=len(g)/len(bm),nonempty_pct=100*g.day.nunique()/len(bm),
           ready_days=len(bm)-139,ready_avg=len(g)/(len(bm)-139),ready_pct=100*g.day.nunique()/(len(bm)-139),
           untradable=(g.status=='untradable').sum(),risk_reject=(g.status=='risk_reject').sum(),
           open_at_cut=(g.status=='open_at_cut').sum(),n=len(q),days=len(perday),buy_nonempty_pct=100*len(perday)/len(bm),
           avg_buys=len(q)/len(bm),net_pct=perday.mean(),ticket_net_pct=y.mean(),bm_pct=sc.bm.mean(),
           excess_pp=paired.mean(),paired_days=len(diff),delta_previous_pp=diff.mean(),
           win_pct=100*y.gt(0).mean(),payoff=y[y>0].mean()/-y[y<0].mean(),
           deep_n=y.le(-15).sum(),deep_pct=100*left,deep_ratio=lift(left,'left'),
           deep_cut_pp=100*(e0.le(-15).mean()-left),
           deep_cut_pct=100*(1-left/e0.le(-15).mean()) if e0.le(-15).any() else np.nan,
           ge50_n=big.sum(),ge50_pct=100*big.mean(),ge50_lift=lift(big.mean(),'big'),
           ge100_n=y.ge(100).sum(),ge100_pct=100*y.ge(100).mean(),ge100_lift=lift(y.ge(100).mean(),'double'),
           kept50_n=(big&e0.ge(50)).sum(),base50_n=e0.ge(50).sum(),
           retained_pct=100*big[e0.ge(50)].mean(),paired_e0_pp=(perday-q.groupby('day').E0.mean()).mean())
    if stage==2:
        d.update(**bootstrap(paired.reindex(bm.index)),**rematch(q,bm),**rec[arm])
    return d,perday

def main():
    assert sha(Z/'seal.json')==SEAL and not (Z/'metrics.csv').exists()
    s=json.loads((Z/'seal.json').read_text())
    assert all(sha(Z/k)==v for k,v in s['files'].items()) and all(sha(SRC/k)==v for k,v in s['source'].items())
    t=pd.read_csv(Z/'frozen.csv',dtype={'day':str,'t0':str})
    a,days,codes=load()
    x={key:a[key].to_numpy() for key in ['bm','c','o','open','factor','buy','ok','sell_c','sell_o']}
    bm,sale=benchmarks(x,days)
    assert len(bm)==210 and bm.index[-1]=='20261117'
    u=pair(t,x,days,codes,sale)
    rec,core,board=recall(t,a,days,codes)
    rows=[]
    daily=bm.copy()
    for arm in ['R1','R2']:
        g=u[u.arm==arm]
        one=g[g.layer==1]
        two=g[g.layer==2]
        r,p=report(one,bm,1,'E0',arm,pd.Series(dtype=float),rec)
        daily[arm+'_L1']=p
        rows.append(r)
        r,e=report(two,bm,2,'E0',arm,p,rec)
        daily[arm+'_L2']=e
        rows.append(r)
        for plan in ['E1','E2']:
            r,v=report(two,bm,3,plan,arm,e,rec)
            daily[arm+'_'+plan]=v
            assert e.index.equals(v.index)
            rows.append(r)
    m=pd.DataFrame(rows)
    m.loc[m.layer==2,'holm_p']=holm(m.loc[m.layer==2,'p_one'].to_numpy())
    assert len(m)==8 and not audit['denied'] and m.n.min()>0
    print(m[['arm','layer','exit','tickets','risk_reject','n','days','net_pct','excess_pp','deep_pct','deep_ratio',
             'ge50_n','ge50_lift','ge100_n','payoff','retained_pct','paired_e0_pp','holm_p','both_pp']].round(4).to_string(index=False))
    print(rec,int(core.union.sum()),int(board.union.sum()))
    print(board[board.union & (board.board_day=='20261215')].to_string(index=False))
    print('BM',bm.bm.mean(),bm.sum().to_dict())
    for name,f in [('events',u),('core',core),('board',board),('daily',daily.reset_index()),('metrics',m)]:
        csv(name,f)
    write('done.json',dict(seal=SEAL,hashes={k:sha(Z/(k+'.csv')) for k in ['metrics','events','core','board','daily']},
          eval_source={k:sha(SRC/k) for k in ['evaluate.py','ledger.py']},bm_rows=int(bm.n.sum()),inputs=audit['files']))

if __name__=='__main__':
    main()
