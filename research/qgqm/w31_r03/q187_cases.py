"""Regression witnesses. Invoke via q187_tests.py."""
from unittest.mock import patch
import numpy as np
import pandas as pd
import q187_raw_panel as raw
import q187_temperament as temp
from q187_adj import AdjLedger
from q187_pit import align

def overlap():
    hi=np.array([10.2,10.13000001,10.2,10.13000001,10.2])[:,None]
    lo=np.full_like(hi,10.)
    before,after=[],[]
    for a,b in [(1,0),(.5,-2),(.125,-5),(10,5)]:
        h,l=hi*a+b,lo*a+b
        before.append(float(raw.ref183.compute_overlap5_iou_strict(h,l)[-1,0]))
        after.append(float(raw.overlap_raw(np.round((h-b)/a,8),np.round((l-b)/a,8))[-1,0]))
    assert before[0]>.65>before[1] and len(set(after))==1 and after[0]>.65
    assert np.isnan(raw.overlap_raw(lo,lo)[-1,0])
    return dict(status='PASS',legacy=before,raw=after)

def cfo():
    dates=np.array(['20200401','20200402','20200430','20200501','20200506'])
    codes=np.array(['000001.SZ'])
    rec=dict(code6="000001",ann_date="20200401",report_date="20200331",cfo_src="CASHFLOW",
             cfo_ann_date="20200501",cfo_yi=2.,np_yi=1.)
    def run(rows):
        return align(dates,codes,pd.DataFrame(rows),set())[:,0].tolist()
    result=run([rec])
    assert result==[False]*4+[True]
    assert not any(run([dict(rec,cfo_ann_date=None)]))
    assert not any(run([dict(rec,cfo_yi=-3.)]))
    assert not any(run([dict(rec,cfo_ann_date='20200301')]))
    earlier=dict(rec,report_date="20191231",ann_date="20200320",cfo_ann_date="20200321")
    assert run([earlier,rec])==[True,False,False,False,True]
    latest=dict(rec,cfo_ann_date=None)
    lagged=dict(earlier,ann_date="20200415",cfo_src="MGJYXJJE_EST",cfo_ann_date=None)
    for rows in ([latest,lagged],[lagged,latest],[latest,dict(earlier,cfo_ann_date="20200415")]):
        assert not any(run(rows))
    assert run([rec,lagged])==result
    initial_dates=dates.tolist()
    rev=dict(rec,ann_date='20200415',np_yi=-2.,cfo_ann_date='20200601')
    dates=np.array(['20200416','20200506','20200602'])
    assert run([rec,rev])==run([rev,rec])==[False,False,False]
    left=dict(rec,ann_date='20200415',cfo_ann_date='20200410')
    right=dict(left,cfo_ann_date='20200412',cfo_yi=-3.)
    assert run([left,right])==run([right,left])==[False]*3
    assert run([left,dict(right,cfo_ann_date='20200410')])==[False]*3
    assert run([dict(left,cfo_yi=-3.),dict(right,cfo_yi=2.)])==[True]*3
    assert run([dict(left,np_yi=-2.),left])==[False]*3
    assert run([latest,lagged,dict(left,code6="000002")])==[False]*3
    return dict(status='PASS',same_period_revisions=True,late_previous_blocked=True,dates=initial_dates,eligible=result,missing_release_blocked=True)

def prior():
    a=np.ones((4,51))
    u=a.astype(bool)
    z=np.zeros_like(u)
    r=dict(op=a*10,hi=a*12,lo=a*8,cl=a*10,pc=a*10,wl=a*10,yl=a*9,low5_lag1=a*9,
           sane_raw=u,pos_px=u,st_today_raw=z,r_raw=a*0)
    r["cl"][:,0]=11
    amt=a*np.arange(1,52)
    amt[:,0]=np.nan
    mats=dict(dates=np.arange(4),codes=np.arange(51),amt20=amt,active=u)
    with patch.object(temp,"compute_raw_sane_and_st",return_value=r):
        te=temp.AllMarketTemperamentEngine(mats,object())
    assert te.buckets[0,0]==-1 and te.cs_mkt[1,0]==51 and te.cs_bkt[1,:,0].sum()==50
    pr=te._causal_bucket_prior(2,0)
    assert np.isclose(pr["mu_bp"],(50*.5+.75)/51)
    return dict(status='PASS',market=51,tertiles=50,observed=pr['mu_bp'])

def cap():
    l=AdjLedger(panel_asof_int=20261216)
    c='002222.SZ'
    d=20261217
    assert not l.today_events(c,d) and not l.ex_div_today(c,d) and not l.rights_issue_today(c,d)
    assert l.qfq_forward_params(c,d-1,d)==(1.,0.,1.)
    assert l.preopen_raw_pre_close(c,d,10.)==10. and l.causal_split_vol_scale(c,d-1,d)==1.
    pos={'shares':100}
    assert l.apply_preopen_corp_action_to_pos(pos,c,d)==0 and pos=={'shares':100}
    assert all(k[1]<=20261216 for k in l.by_sym_date)
    assert all(ev[0]<=20261216 for v in l.events_by_sym.values() for ev in v)
    assert AdjLedger(panel_asof_int=d).preopen_raw_pre_close(c,d,10.)==9.9
    return dict(status='PASS',cap_16=10.,cap_17=9.9)

def direction(a,b):
    delta=round(float(a)-float(b),8)
    assert np.isfinite(delta)
    verb='高于' if delta>0 else ('低于' if delta<0 else '等于')
    assert (verb=='高于')==(a>b) and (verb=='低于')==(a<b) and (verb=='等于')==(a==b)
    return verb,delta

def signed():
    assert direction(-21.68,-15.36)==('低于',-6.32)
    assert direction(-15.36,-21.68)==('高于',6.32)
    assert direction(0,0)==('等于',0)
    return dict(status='PASS',legacy_oos_delta_pp=-6.32)

def route():
    import q187_engine as e
    from types import SimpleNamespace
    def replay(a,b,close,low,k,white=13.):
        def price(x):
            return np.asarray([[x*a+b]],dtype=float)
        mats=dict(zge_white_line=price(white),close=price(close),low=price(low),
                  volume=np.ones((1,1)),J=np.full((1,1),30.))
        f=dict(raw_mats=mats,dates_s=np.array(["20201130"]),codes_s=np.array(["000001.SZ"]),
               r1_mkt_pct_raw=np.ones((1,1)))
        pools=dict(no_melt=[True],pool_186_clean=np.ones((1,1),bool),keyk_idx_186=np.array([[k]]))
        tp=dict(temperament="SMOOTH_TREND",temperament_score=1.,liq_bucket="B",liq_bucket_id=1,
                p_fierce_eb=.1,p_smooth_eb=.9,n_pb_events=3)
        te=SimpleNamespace(get_temperament=lambda *args:tp)
        led=SimpleNamespace(qfq_forward_params=lambda *args:(a,b,1/a))
        return e.build_cands_186(f,pools,te,ledger=led)[0][0]
    checks=0
    for close,low,expected in [(12.87,11.87,True),(12.86999999,11.87,False),
                               (12.8,12.74,True),(12.8,12.73999999,False)]:
        ref=replay(1,0,close,low,0)
        assert ref["near_wl"]==expected
        for a,b in [(.7,-.3),(.5,-2.),(.125,-5.),(3.7,8.)]:
            assert replay(a,b,close,low,0)==ref
            checks+=1
    for white,expected in [(13.000000005,False),(12.999999995,True),(13.,True)]:
        ref=replay(1.,0.,12.87,11.87,0,white)
        assert ref["near_wl"]==expected
        for a,b in [(.9,-1.),(.7,-.3),(.5,-2.),(.125,-5.),(3.7,8.)]:
            assert replay(a,b,12.87,11.87,0,white)==ref
            checks+=1
    return dict(status="PASS",route_comparisons=checks,halfway_boundary=True)
