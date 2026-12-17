"""Reconcile realized portfolio paths, original reference, exit prints and signal outcomes."""
import pandas as pd
import numpy as np
from q187_paths import OUT_DIR,D185_DIR,BASE
import q187_distill as d

def read(name):
    return pd.read_csv(OUT_DIR/f'QGQM_187_{name}.csv',float_precision='round_trip')

def fills(trades):
    rows=[]
    for frozen,file in [(True,d.CACHE_SUMMARY_185_PQ),(False,d.CACHE_SUMMARY_PQ)]:
        x=pd.read_parquet(file).set_index(["ts_code","trade_date"])
        for r in trades[trades.arm.str.startswith('B0')==frozen].itertuples():
            entry=r.entry_route[-4:]
            exit_time='0938' if r.reason.startswith('INTRA_0937') else ('1456' if r.reason in ('DIDI_1455_HARD','DIDI_1455_YELLOW') else 'open')
            for side,day,tau,px in [('BUY',r.entry_date,entry,r.entry_px),('SELL',r.exit_date,exit_time,r.exit_px)]:
                if side=='SELL' and r.reason in ('MTM_END','DIDI_1455_PENDING_END'):
                    continue
                bar=x.loc[(r.ts_code,str(day)),:]
                if tau=='open':
                    value,lo,hi=bar.px_open,bar.raw_low,bar.raw_high
                else:
                    value,lo,hi=[bar[k+'_'+tau] for k in ('vwap','low','high')]
                assert round(float(value),3)==px,(day,px,value)
                if not frozen:
                    assert abs((r.entry_exact if side=='BUY' else r.exit_exact)-value)<1e-9
                rows.append(dict(arm=r.arm,window=r.window,ts_code=r.ts_code,date=day,side=side,clock=tau,
                    value=value,low=lo,high=hi,outside=not lo-1e-9<=value<=hi+1e-9))
    audit=pd.DataFrame(rows)
    audit.to_csv(OUT_DIR/'QGQM_187_FILL_CHECK.csv',index=False)
    ref=audit.arm.str.startswith("B0")
    bad=audit[audit.outside]
    assert not (~bad.arm.str.startswith("B0")).any()
    return dict(reference_prints=int(ref.sum()),new_prints=int((~ref).sum()),new_outside=int(audit.loc[~ref,'outside'].sum()),
                reference_outside=len(bad),unique_bad=len(bad.drop_duplicates(['ts_code','date','side','clock'])),
                reference_clean_outside=int(bad.window.str.startswith("CLEAN").sum()))

def reconcile():
    nav=read('DAILY_NAV')
    tr=read('TRADES')
    m=read('METRICS')
    assert not nav.duplicated(['arm','window','trade_date']).any()
    for r in m.itertuples():
        q=nav[(nav.arm==r.arm)&(nav.window==r.window)]
        t=tr[(tr.arm==r.arm)&(tr.window==r.window)]
        assert len(q)==r.days and len(t)==r.trades and q.trade_date.is_monotonic_increasing
        z=q.daily_ret.to_numpy()
        wealth=np.cumprod(1+z)
        assert np.allclose(wealth,q.nav,rtol=0,atol=1e-13)
        assert round(float((wealth[-1]**(252/len(q))-1)*100),2)==r.ann_ret_pct
        dd=1-wealth/np.maximum.accumulate(np.r_[1.,wealth])[1:]
        assert round(float(dd.max()*100),2)==r.max_dd_pct
        assert round(float(z.mean()/z.std(ddof=1)*np.sqrt(252)) if z.std(ddof=1)>1e-12 else 0.,3)==r.sharpe
    base=pd.read_csv(D185_DIR/'QGQM_185_TRADES.csv')
    fields='window ts_code sig_date entry_date exit_date entry_px exit_px hold reason ret_pct'.split()
    ref=tr[tr.arm.str.startswith('B0')][fields]
    orig=base[base.arm.eq('A0_UNIFORM_P3_FIXED') & base.window.isin(ref.window)][fields]
    pd.testing.assert_frame_equal(ref.sort_values(fields).reset_index(drop=True),orig.sort_values(fields).reset_index(drop=True),check_exact=True)
    c=read('CHASE_TAX')
    x=read('EXIT_DETAIL')
    assert len(c)==len(x)==len(tr)+len(pd.read_csv(BASE/'QGQM_186_TRADES.csv'))
    assert np.allclose(c.total_bp,c.open_to_0946_bp+c.after_0946_open_basis_bp,rtol=0,atol=1e-8)
    obs=x[x.gap_status=='OK']
    assert np.allclose(obs.exit_minus_next_open_bp,(obs.exit_next_basis/obs.next_open-1)*1e4)
    assert x.loc[x.gap_status!='OK','exit_minus_next_open_bp'].isna().all()
    return dict(status='PASS',paths=len(m),nav_days=len(nav),trade_rows=len(tr),B0_exact=len(ref),chase=len(c),
                exit_gaps=len(obs),**fills(tr))

def supplemental(f,df,p,l):
    import q187_engine as e
    dates=f["dates_s"]
    codes=f["codes_s"]
    m=f['raw_mats']
    te=e.temp186.AllMarketTemperamentEngine(m,l)
    il=e.FastLookup186(df)
    out=[]
    for s,cs in e.build_cands_186(f,p,te,ledger=l).items():
        for c in cs:
            i=c["i"]
            row=il.get(i,s+1)
            for clock in ("0946","1031"):
                px=float(row[il.idx["vwap_"+clock]]) if row is not None else np.nan
                ok=bool(row[il.idx["can_buy_"+clock]]) if row is not None else False
                ev=e._forward_eval_paths(i,s+1,px,dates,codes,il,l,m,end_idx_cap=len(dates)-1) if ok else None
                out.append(dict(sig_date=dates[s],ts_code=c["code"],clock=clock,score=c["score"],keyk=dates[c["kk_idx"]],
                    temperament=c["temperament"],tail_veto=e.is_tail_sneak_186(il,i,c["kk_idx"]),can_buy=ok,
                    reference_vwap=px,**(ev or {})))
    pd.DataFrame(out).to_csv(OUT_DIR/"QGQM_187_EXTENDED_LABELS.csv",index=False)
    assert len(out)==2*int(p["pool_186_clean"][dates>="20170103"].sum())
    return dict(status="PASS",reference_lanes=len(out))

if __name__=='__main__':
    print(reconcile())
