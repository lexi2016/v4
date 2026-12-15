"""Static checks and matched annotations of already executed orders. No replay."""
import pandas as pd
import numpy as np
import json,io,hashlib
from rank046 import csv
from persist048_data import Z,KEY,D,C,checked,save,digest
from persist048_eval import sealed

def file(k):
    return pd.read_csv(Z/(k+'.csv'),dtype={D:str,'signal':str,'try_day':str,'exit_day':str,'breach':str})

def audit():
    seal=sealed()
    for k,v in json.loads((Z/'cash_receipt.json').read_text())['files'].items():
        assert digest(Z/(k+'.csv'))==v
    a,t,p,w,v,u,acc=[file(k) for k in ['signals','tickets','calendar','outcomes','nav','orders','accounts']]
    assert (a.day.astype(str)<a.trade_date).all()
    assert len(a)==len(w)==2065 and len(t)==2896 and len(p)==82
    assert (p.B>=10).sum()==61 and (p.B.clip(upper=10).sum()==724)
    assert not t.duplicated(['arm',D,'position']).any()
    ref=a.clv*(1-a.amp/np.where(a.code.str.startswith(('30','68')),16,12))/np.sqrt(a.vr5*a.vr20)
    scores=[a.score,ref*a.tret*a.tvr,ref*(1-np.maximum(a.p_key,a.p_D))]
    scores.append(scores[2]*np.exp(-abs((a.p_key+a.p_D)/2-a.pref_pct_20d)/np.maximum(a.iqr_20d,.1)))
    for j,score in enumerate(scores):
        assert np.allclose(a['score'+(str(j) if j else '')],score,atol=1e-12,rtol=1e-12)
        sub=a.assign(s=score).sort_values([D,'s','code'],ascending=[True,False,True]).groupby(D).head(10)
        assert list(zip(sub.trade_date,sub.code))==list(zip(t[t.arm==j].trade_date,t[t.arm==j].code))
    z=np.load(Z/'random.npy')
    assert z.shape==(512,82,10)
    for i,n in enumerate(p.B):
        for row in z[:,i,:]:
            assert len(set(row)-{b''})==min(n,10)==(row!=b'').sum()
    random=pd.DataFrame(z.astype('U9').reshape(-1,10),columns=['R'+str(i) for i in range(1,11)])
    random.insert(0,D,np.tile(p.trade_date,512))
    random.insert(0,'path',np.repeat(np.arange(512),82))
    buf=io.BytesIO()
    np.save(buf,random.iloc[:,2:].to_numpy(dtype='S9').reshape(512,82,10).copy(order='C'))
    assert hashlib.sha256(buf.getvalue()).hexdigest()==seal['files']['random.npy']
    tr=u[u.result=='buy'].merge(w,left_on=['signal','code'],right_on=[D,'code'],validate='m:1')
    tr['hold_pct']=np.where(tr.h==5,tr.net5,tr.net20)
    tr['delta_pp']=tr.ret_pct-tr.hold_pct
    er=tr[tr.reason=='maturity'].delta_pp.abs().max()
    assert er<1e-8
    results=[]
    for (arm,h),g in tr.groupby(['arm','h']):
        on=g[g.stop_on]
        off=g[~g.stop_on]
        m=on[(on.reason=='stop')&on.hold_pct.notna()]
        for f in [on,off]:
            ac=acc[(acc.arm==str(arm))&(acc.stop_on==f.stop_on.iloc[0])&(acc.h==h)].iloc[0]
            assert abs(f.pnl.sum()/10000-ac.ret_pct)<1e-8
            assert abs(f.fee.sum()-f.cost.sum()*.0075)<1e-6
        results.append(dict(arm=arm,h=h,buys_on=len(on),buys_off=len(off),stopped=(on.reason=='stop').sum(),
              paired=len(m),improved=m.delta_pp.gt(0).sum(),held_deep=m.hold_pct.le(-15).sum(),
              exited_deep=m.ret_pct.le(-15).sum(),held_positive=m.hold_pct.gt(0).sum(),
              paired_pp=m.delta_pp.mean(),fees_on=on.fee.sum(),fees_off=off.fee.sum(),
              gross_delta_pp=(on.proceeds.sum()+on.fee.sum()-on.cost.sum()-off.proceeds.sum()-off.fee.sum()+off.cost.sum())/10000,
              fee_delta_pp=(on.fee.sum()-off.fee.sum())/10000,account_delta_pp=(on.pnl.sum()-off.pnl.sum())/10000))
    stops=pd.DataFrame(results)
    assert np.allclose(stops.gross_delta_pp-stops.fee_delta_pp,stops.account_delta_pp)
    assert (v.cash.dropna()>=0).all() and v.held.max()==10 and tr.exit_day.notna().all()
    for (arm,h,on),g in v.groupby(['arm','h','stop_on']):
        assert len(g)==102
        s=acc[(acc.arm==arm)&(acc.h==h)&(acc.stop_on==on)].iloc[0]
        assert np.isclose((g.nav.iloc[-1]-1)*100,s.ret_pct)
        assert np.isclose((g.nav/g.nav.cummax().clip(lower=1)-1).min()*100,s.mdd_pct)
    wins=a.merge(w,on=[D,'code'],validate='1:1')
    csv(wins.loc[wins.net20>=50,[D,'code','net20','rank0','rank1','rank2','rank3','p_D','p_key','amount_yi']],'winners')
    csv(stops,'stops')
    csv(tr.loc[tr.reason=='stop',['arm','h','signal','code','try_day','initial_stop','fixed_stop','breach',
        'breach_line','breach_close','exit_day','ret_pct','hold_pct','delta_pp']],'stop_pairs')
    csv(random,'draws')
    print(stops.round(3).to_string(index=False))
    save(Z/'checks.json',dict(natural_exit_max_error=float(er),min_cash=float(v.cash.min()),
        closed=len(tr),attempts=len(u),unique_stocks=int(a.code.nunique()),random_array_roundtrip=True,
        candidate_score_and_rank=True,days=82,full_days=61,nav_series=20,peak_positions=int(v.held.max())))

if __name__=='__main__':
    audit()
