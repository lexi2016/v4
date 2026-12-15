"""Ex ante quarterly profiles. No observation is allowed to mature after the cut."""
import numpy as np
import pandas as pd
from inputs import require

NAMES=('depth','quiet','direct','confirm','white','top','fail')
# Fixed normalizers in natural units, not selected by return.
SCALE=np.array([2.,.3,.30,.15,.25,.25,.25])


def observations(f):
    """All outcomes here refer to OLD cases wholly before the profile cutoff."""
    s=f.segment.to_numpy()
    c,l,w=f.ca.to_numpy(),f.la.to_numpy(),f.wl.to_numpy()
    ret,vr=f.ret.to_numpy(),f.vr20.to_numpy()
    prior=f.raw_b1.to_numpy()
    launch=f.shock.to_numpy()
    m=f.supported.to_numpy()
    day=np.arange(len(f))
    now=prior & m
    v=f.quiet.to_numpy()
    q=f.depth.to_numpy()
    early=f.s1.to_numpy()
    pivot=f.brick.to_numpy()|prior|f.key.to_numpy()|f.push.to_numpy()
    sample=[[],[],[],[],[],[],[]]
    for i in day:
        if now[i]:
            sample[0].append(q[i])
            sample[1].append(min(2.,v[i]))
        if i>=3 and s[i-3]==s[i] and launch[i]:
            sample[2].append(float(not prior[i-3:i].any()))
        if i+3<len(f) and s[i]==s[i+3] and prior[i]:
            follow=(ret[i+1:i+4]>=.04)&(vr[i+1:i+4]>1)
            sample[3].append(float(follow.any()))
        if i+5<len(f) and s[i]==s[i+5]:
            if launch[i] and np.isfinite(w[i]):
                sample[4].append(float((c[i+1:i+6]>=w[i+1:i+6]).all()))
            if early[i]:
                sample[5].append(float(c[i+5]>c[i]))
            if pivot[i]:
                sample[6].append(float(min(c[i+1:i+6])<l[i]))
    counts=np.array([len(a) for a in sample])
    values=np.array([(np.median(a) if k<2 else np.mean(a)) if a else np.nan for k,a in enumerate(sample)])
    return counts,values


def build(m,items):
    q=pd.to_datetime(m.cal).to_period('Q')
    cuts=np.r_[0,1+np.flatnonzero(q[:-1]!=q[1:])]
    groups=np.searchsorted(cuts,np.arange(len(q)),side='right')-1
    profiles=[]
    donors=[]
    evidence=[]
    for t in cuts:
        d=m.cal[t]
        counts,measure,vol,size,dates=[],[],[],[],[]
        for code in m.codes:
            h=items[code].hist
            end=h.index.searchsorted(d)-19
            f=h.iloc[max(0,end-504):end]
            require(len(f)>120 and f.index[-1]<d and len(h.loc[(h.index>f.index[-1])&(h.index<d)])==19,
                    'cut mismatch')
            n,x=observations(f)
            counts.append(n)
            measure.append(x)
            dates.append(f.index[-1])
            vol.append(float((f.atr20/f.ca).median()))
            size.append(float(np.log(f.amount.tail(20).median())))
        n,x=np.stack(counts),np.stack(measure)
        prior=np.nanmedian(x,axis=0)
        require(np.isfinite(prior).all(),'no common reference')
        weight=np.where(n>=8,n/(n+20.),0.)
        dev=np.clip((np.where(np.isfinite(x),x,prior)-prior)/SCALE,-1.,1.)*weight
        profiles.append(dev)
        maps=m.ledger.generate_bistratified_symmetric_permutations(m.codes,vol,size,d.replace('-',''),
                                       n_reps=199,base_seed=23031,n_vol_strata=3,n_size_strata=2)
        perm,_,_=m.a33.permutations(maps,m.codes,[10]*6)
        donors.append(perm)
        for i,code in enumerate(m.codes):
            rec=dict(code=code,decision=d,latest=dates[i],vol=vol[i],log_amount=size[i])
            for k,name in enumerate(NAMES):
                rec.update({name:x[i,k],name+'_n':n[i,k],name+'_prior':prior[k],
                            name+'_weight':weight[i,k],name+'_deviation':dev[i,k]})
            evidence.append(rec)
    return np.stack(profiles),np.stack(donors),groups,pd.DataFrame(evidence)


def choices(item,deviations,quarter):
    """One row per profile donor, including the anti profile. Hard vetoes always bind."""
    d=item.frame
    allowed=item.raw & d.hard.eq('').to_numpy()
    level=d.margin.fillna(-10).to_numpy()
    depth=d.depth.fillna(0).to_numpy()
    retest=np.isin(item.kind,['brick_19','b1_near_yl'])
    thrust=np.isin(item.kind,['trend_push','breakout_keyk'])
    diff=deviations[quarter].transpose(2,1,0)
    deep,quiet,direct,confirm,white,_,fail=diff
    # Larger normal retreats help only with deep pullbacks. A history of failed anchors penalizes them.
    pull=.15*(quiet+deep*np.clip((depth-2)/2,0,1)+confirm-direct-fail)
    drive=.15*(direct+white-fail)
    shift=np.where(retest,pull,np.where(thrust,drive,0.))
    personal=allowed & (level+shift>=0)
    anti=allowed & (level-shift>=0)
    np.testing.assert_array_equal(item.common,allowed & (level>=0))
    return personal,anti,shift
