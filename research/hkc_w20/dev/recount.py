"""Adapted from the frozen R07 independent fill-by-fill ledger recount."""
from collections import Counter
import numpy as np
import pandas as pd
from market import gross, charges, slide, holding_fee


def verify(root, OUT, s, choices,q):
    granted = {(x.tag, x.t, x.code) for x in choices.itertuples() if x.decision == 'PASS'}
    def load(n):return pd.read_csv(OUT/(n+'.csv'),float_precision='round_trip')
    d,f,m,z,goals=map(load,['daily','fills','marks','positions','targets'])
    def draw(v):
        a=np.asarray(v)
        return float((1-a/np.maximum.accumulate(a)).max())
    def select(x):return x[(x.tag==tag)&(x.ticks==k)]
    def byday(x):return {i:list(y.itertuples(index=False)) for i,y in x.groupby('t')}
    assert len(d)==10*903 and not d.residual.any() and not m.duplicated(['tag','ticks','t','code']).any()
    assert len(s)==484 and s.P0.isin(['green','yellow']).sum()==338
    ss={(r.t,r.code):r.P0 for r in s.itertuples()}
    report=[]
    for (tag,k),g in d.groupby(['tag','ticks']):
        b=tag!='BM0'
        assert g.t.tolist()==list(range(903)) and g.date.is_monotonic_increasing and g.date.is_unique
        assert g.date.min()=='2018-01-02' and g.date.max()=='2021-12-28'
        fills=select(f);marks=select(m);lots=select(z)
        ff=byday(fills);mm=byday(marks)
        if not b:
            w=select(goals)
            assert w.t.nunique()==48
            targets={(r.t,r.code):r.target-r.held for r in w.itertuples()}
        cash=100000000;due=Counter();qty=Counter();entry={};exits={};pnl=Counter()
        dates=pd.to_datetime(g.date).tolist()
        for r in g.itertuples():
            t=r.t;cash+=due.pop(t,0)
            for a in ff.get(t,[]):
                c=a.code; buy=a.side=='B'
                assert a.issued<t and c.startswith('HK.') and a.channel in (1,2,3)
                assert a.shares%100==0 and a.shares>0
                assert a.px==slide(a.op,k if buy else -k,r.date,'HIST') and gross(a.shares,a.px)==a.gross
                tax=charges(r.date,a.gross,'HIST')
                assert tax==(a.stamp,a.sfc,a.af,a.trade,a.tariff,a.settlement,a.commission,a.flat)
                assert a.net==(-a.gross if buy else a.gross)-sum(tax)
                if buy:
                    assert a.issued==t-1 and a.due==t
                    if b:
                        orig=q.original[t-1,c] if tag=='DELAY' else t-1
                        assert not qty[c] and ss[orig,c] in ('green','yellow')
                        assert ('F1',orig,c) in granted
                        if tag=='DELAY':assert 1<=q.si[t-1]-q.si[orig]<=10
                        if tag!='F1':
                            assert q.rank[orig,q.index[c]]>=(.65 if tag=='WIDE' else .8)
                    if not qty[c]:entry[c]=t
                    qty[c]+=a.shares;cash+=a.net
                else:
                    assert a.due==t+2
                    if b:
                        assert exits.pop(c)==(a.issued,a.reason,a.shares)
                    qty[c]-=a.shares;due[t+2]+=a.net
                    assert qty[c]>=0
                    if qty[c]==0:
                        del qty[c];del entry[c];exits.pop(c,None)
                if not b:assert targets[a.issued,c]==(a.shares if buy else -a.shares)
            mv=frozen=0
            assert {x.code:x.shares for x in mm.get(t,[])}==dict(qty)
            for x in mm.get(t,[]):
                v=gross(x.shares,x.mark);mv+=v;frozen+=x.frozen*v
                if b:
                    start=entry[x.code]
                    j=q.index[x.code]
                    reason=None
                    if t-start>=39:reason='H40'
                    elif tag not in ('F1','BM0') and q.rank[t,j]<(.35 if tag=='WIDE' else .5):reason='RS_EXIT'
                    if reason:exits.setdefault(x.code,(t,reason,x.shares))
                    if tag=='F1':assert x.issued==(exits[x.code][0] if x.code in exits else -1)
            if tag not in ('F1','BM0'):
                history=[100000000]+g.nav.iloc[:t+1].tolist()
                sigma=pd.Series(history[-21:]).pct_change().std()*np.sqrt(252) if t>=19 else 0
                scale=min(1.,max(.3,(.20 if tag=='CAP20' else .15)/sigma)) if sigma>0 else 1.
                previous=set(exits)
                rest=sum(gross(x.shares,x.mark) for x in mm.get(t,[]) if x.code not in exits)
                for x in mm.get(t,[]):
                    if t<902 and rest>int(r.nav*scale) and x.code not in exits:
                        retained=x.shares*int(r.nav*scale)//rest//100*100
                        exits[x.code]=(t,'VOL_CAP',x.shares-retained)
                    if tag=='CAP20' and t<902 and gross(x.shares,x.mark)>.18*r.nav and x.code not in previous:
                        trim=x.shares-100*int(x.shares*18*r.nav//(10000*gross(x.shares,x.mark)))
                        if trim>exits.get(x.code,(0,'',0))[2]:exits[x.code]=(t,'NAME_CAP',trim)
                    assert x.issued==(exits[x.code][0] if x.code in exits else -1)
                    assert x.selling==(exits[x.code][2] if x.code in exits else 0)
            nights=(dates[t+1]-dates[t]).days if t<902 else 1
            assert r.carry==holding_fee(mv,nights,'HIST')
            cash-=r.carry
            assert (cash,sum(due.values()),mv,frozen,len(qty))==(r.cash,r.rec,r.mv,r.pocket,r.held)
            assert r.nav==cash+sum(due.values())+mv and cash>=0
        assert (lots.sale-lots.cost-lots.carry+lots.mv).sum()==r.nav-100000000
        ok=lots[lots.status=='SETTLED']
        assert (ok.end<=900).all() and (ok.pnl==ok.sale-ok.cost-ok.carry).all()
        w=ok.pnl[ok.pnl>0];l=ok.pnl[ok.pnl<0]
        v=[100000000,*g.nav];ret=v[-1]/v[0]-1
        row=dict(tag=tag,ticks=k,total=ret,cagr=(1+ret)**(365.25/((dates[-1]-dates[0]).days+1))-1,
                 mdd=draw(v),util=((g.mv-g.pocket)/g.nav).mean(),closed=len(ok),win_rate=len(w)/len(ok),payoff=-w.mean()/l.mean(),
                 fees_hkd=(fills.loc[:,'stamp':'flat'].sum().sum()+g.carry.sum())/100,
                 slip_hkd=sum(abs(a.gross-gross(a.shares,a.op)) for a in fills.itertuples())/100,
                 end_nav=r.nav/100,open_lots=len(lots)-len(ok),names=lots.code.nunique(),frozen_days=int((g.pocket>0).sum()))
        prev=v[0]
        for year,h in g.groupby(g.date.str[:4]):
            x=[prev,*h.nav];row['Y'+year]=x[-1]/prev-1;row['DD'+year]=draw(x);prev=x[-1]
        row.update(turnover=fills.gross.sum()/2/g.nav.mean()*365.25/1457,fills=len(fills),
                   buys=(fills.side=='B').sum(),sells=(fills.side=='S').sum(),
                   exposure=(g.mv/g.nav).mean(),idle=(g.held==0).mean(),idle_days=(g.held==0).sum())
        report.append(row)

    table = pd.DataFrame(report).sort_values(['ticks','tag'], ascending=[False, True])
    ref = pd.read_csv(root/'stats/master.csv')
    assert len(table) == 10
    for row in table[table.tag.isin(['BM0','F1'])].itertuples(index=False):
        other = ref[(ref.tag == row.tag) & (ref.ticks == row.ticks)].iloc[0]
        for k, val in row._asdict().items():
            if k != 'tag' and k in other.index:
                assert abs(val-other[k]) < 1e-9, (row.tag, row.ticks, k)
    table.to_csv(OUT/'master.csv', index=False)
    print('PASS',len(d),len(f),len(m),len(z),'max_abs_cents',d.residual.abs().max())
