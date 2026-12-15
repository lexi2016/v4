"""Causal episode features. No cross-name scores, labels or caller-supplied knowledge of tomorrow."""
import numpy as np
import pandas as pd


def lag(x,n=1):
    return pd.Series(x).shift(n).to_numpy()


def rolling(x,n,fn):
    return getattr(pd.Series(x).rolling(n,min_periods=n),fn)().to_numpy()


def links(dates,c,o,h,l,v,j,ret,atr,clv,w,y,shock,damage,press,lowj,brick,key,push,clean):
    """All dates are active bars. Old invalidations are processed before new evidence."""
    records=[]
    fuel=b1=b2=broken=drop=bounce=-1
    risk=[]
    low_b1=middle=np.nan
    for i,d in enumerate(dates):
        risk=[k for k in risk if i-k<=20 and c[i]<h[k]]
        if press[i]:
            risk.append(i)
            drop=i
            bounce=-1
        overhead=max(risk,key=lambda k:h[k],default=-1)
        last_fuel=fuel
        invalid=''
        if fuel>=0:
            if c[i]<l[fuel]:
                invalid='below_impulse'
                broken=i
            elif damage[i]:
                invalid='supply'
            elif i-fuel>30:
                invalid='expired'
            if invalid:
                fuel=-1
        if drop>=0 and (i-drop>20 or c[i]>=h[drop]):
            drop=bounce=-1
        if drop>=0 and i>drop and c[i]>c[i-1] and v[i]<v[drop] and c[i]<h[drop]:
            bounce=i
        weak=bounce>=0 and drop>=0 and i>=bounce
        relapse=weak and i>bounce and c[i]<l[bounce]
        if b1>=0 and (c[i]<low_b1 or damage[i] or (b2<0 and i-b1>3)
                      or (b2>=0 and (i-b2>3 or c[i]<middle))):
            b1=b2=-1
        active=fuel>=0
        supported=active and c[i]>=l[fuel]
        quiet=(v[i]/v[fuel] if active else np.nan)
        earlier=(float(min(v[max(fuel+1,i-5):i])/v[fuel]) if active and i>fuel+1 else np.nan)
        near=(c[i]-y[i])/atr[i]
        depth=(max(h[max(0,i-20):i+1])-c[i])/atr[i]
        prior=min(l[max(0,i-20):max(1,i-5)])
        rising=bool(i>=5 and y[i]>=y[i-5] and l[i]>=prior)
        dry=bool(active and quiet<=.70 and v[i]<v[i-1])
        test=bool(active and earlier<=.70)
        safety=bool(i>=118 and overhead<0 and not damage[i] and c[i]>=y[i] and clean[i])
        b1_ok=bool(lowj[i] and supported and rising and safety and near<=2.5
                   and dry and (c[i]-l[i])/c[i]<=.03)
        b2_ok=bool(b1>=0 and b2<0 and 0<i-b1<=3 and safety and ret[i]>=.04
                   and c[i]>o[i] and v[i]>v[i-1] and j[i-1]<j[i]<55 and c[i]>h[b1])
        b3_ok=bool(b2>=0 and 0<i-b2<=3 and safety and c[i]>=middle and
                   h[i]-l[i]<=1.6*atr[i] and (c[i]>o[i] or v[i]<v[b2]) and c[i]>=w[i])
        if b2_ok:
            b2=i
            middle=(c[i]+o[i])/2
        if b1_ok and not (b2_ok or b3_ok):
            b1=i
            b2=-1
            low_b1=l[i]
        def day(k):
            return dates[k] if k>=0 else ''
        # An accepted B2/B3 can fire once per live chain. B1 retains its own original low.
        anchor=(max(l[i],middle) if b3_ok else low_b1 if b2_ok else l[i])
        key_loc=bool(i>=20 and (c[i]>max(h[i-20:i]) or
            c[i-1]<=w[i-1] and c[i]>w[i] or c[i-1]<=y[i-1] and c[i]>y[i]))
        slope=bool(i>=5 and y[i]>=y[i-5])
        raw_b1=bool(lowj[i] and i>=118)
        flags=(b3_ok,b2_ok,brick[i],raw_b1,key[i],push[i])
        labels=('b3_relay','b2_ignite','brick_19','b1_near_yl','breakout_keyk','trend_push')
        kind=next((k for k,f in zip(labels,flags) if f and i>=118),'NONE')
        close_risk=(c[i]-anchor)/c[i]
        common=[]
        if overhead>=0: common.append('pressure')
        if damage[i]: common.append('distribution')
        if not clean[i]: common.append('churn')
        if not c[i]>=y[i]: common.append('below_yellow')
        if not 0<=close_risk<=min(.115,2.8*atr[i]/c[i]): common.append('anchor_risk')
        if kind in ('b1_near_yl','brick_19','trend_push') and not supported:
            common.append('no_live_impulse')
        if kind=='b1_near_yl':
            if not rising: common.append('no_rising_base')
            if near>2.5 or close_risk>.03: common.append('too_far')
            if not v[i]<v[i-1]: common.append('not_shrinking')
        if kind=='brick_19':
            if not slope or c[i]<=o[i] or near>3.5: common.append('brick_position')
        if kind=='breakout_keyk':
            if not key_loc or c[i]-o[i]<.5*atr[i]: common.append('no_key_location_or_body')
            if not slope or clv[i]<.7: common.append('weak_break')
        if kind=='trend_push':
            if not (slope and c[i]>w[i]>y[i] and c[i]-w[i]<=1.8*atr[i]): common.append('not_advancing')
        if kind=='NONE': common.append('no_candidate')
        # Soft evidence is the sole channel for history. No profile overrides missing anchors or supply.
        amount_ratio=quiet if kind=='b1_near_yl' else earlier
        if kind in ('brick_19','b1_near_yl'):
            margin=(.70-amount_ratio) if np.isfinite(amount_ratio) else -10.
        elif kind in ('trend_push','breakout_keyk'):
            margin=(3.6-near)/5
        else:
            margin=1.
        accepted=not common and margin>=0
        trigger='|'.join(k for k,f in zip(labels,flags) if f)
        records.append(dict(date=d,fuel=day(fuel),fuel_low=l[fuel] if active else np.nan,
            fuel_volume=v[fuel] if active else np.nan,prior_fuel=day(last_fuel),invalid=invalid,
            pressure=day(overhead),pressure_high=h[overhead] if overhead>=0 else np.nan,
            broken=day(broken),drop=day(drop),bounce=day(bounce),weak=weak,relapse=relapse,
            b1=day(b1),b2=day(b2),b3=day(i) if b3_ok else '',b1_ok=b1_ok,b2_ok=b2_ok,b3_ok=b3_ok,
            b1_low=low_b1 if b1>=0 else np.nan,b2_mid=middle if b2>=0 else np.nan,
            shock=shock[i],damage=damage[i],supported=supported,dry=dry,test=test,
            quiet=quiet,prior_quiet=earlier,depth=depth,dist_y=near,key_loc=key_loc,
            rising=rising,raw_b1=raw_b1,brick=brick[i],key=key[i],push=push[i],
            risk=close_risk,anchor=anchor,flags=trigger,kind=kind,hard='|'.join(common),
            margin=margin,unified=accepted))
        if b3_ok:
            b1=b2=-1
        if shock[i] and not damage[i] and overhead<0:
            fuel=i
    return pd.DataFrame.from_records(records).set_index('date')


def segment(m,seg):
    op=m.op
    cfg=op.QGQMOperatorConfig.atr_adaptive_default()
    p=op.compute_base_primitives(seg)
    c,o,h,l,v,w,y,j,r,atr,vr,clv=[p[k] for k in
        'ca oa ha la va wl yl kdj_j ret atr20 vr20 clv'.split()]
    chip=op.op_chip_capacity(seg,p,None,cfg.chip)
    ex=op.compute_s1_detector(seg,p,cfg.exit)
    hard=m.new._distribution_high_s1(o,h,l,c,atr,vr,p['hi20'],y)
    s1=ex['s1_any']|hard
    gd=op.op_breakout_and_guard(seg,p,s1,chip,cfg.guard)
    br=op.op_brick_signals(seg,p,chip,cfg.brick)
    loc=(c>lag(p['hi20']))|((c>w)&(lag(c)<=lag(w)))|((c>y)&(lag(c)<=lag(y)))
    body=(c-o)>=.5*atr
    key=gd['key_k_up']
    shock=(c>o)&(r>=.03)&(vr>=1.5)&(clv>=.5)&body&(loc|key)
    damage=hard|gd['key_k_down']|((c<o)&(r<0)&(vr>=1.5)&(h>=.95*p['hi20'])&(clv<=.35))
    press=damage|(s1&(h>=.95*p['hi20']))
    lowj=(j<13)&(c<lag(p['hi10']))&((c<=lag(c))|(l<=lag(l)))
    push=(c>o)&(c>lag(h))&(w>y)&(c>w)&(vr>=1.1)&(vr<=2.5)&(lag(j)<60)
    f=links(seg['dates'],c,o,h,l,v,j,r,atr,clv,w,y,shock,damage,press,lowj,
            br['brick_19_resonance'],key,push,gd['not_centipede_ok'])
    for k in 'ca oa ha la va wl yl kdj_j atr20 vr20 ret amount clv'.split():
        f[k]=p[k]
    f['s1']=s1
    f['red']=br['red_count']
    f['segment']=seg['dates'][0]
    f['liquid_up']=(c>w)&(w>y)&(y>=lag(y,10))&((c-lag(c,20))>=.22*rolling(abs(c-lag(c)),20,'sum'))
    e=op.op_exit_closed_loop(seg,p,{'stage':np.zeros(len(c),int)}, {},chip,cfg.exit)
    f['runner_ok'],f['runner_break']=m.loader.s1_signals(p,e)
    return f
