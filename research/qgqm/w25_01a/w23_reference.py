"""Static W23 reference subset (5b134aab) and A2 (7ceef1cc) entry with W23 previous-J.
No runtime replacement, no model changes. Original fee and DNA clocks retained.
"""
from __future__ import annotations
import numpy as np
import pandas as pd
import qgqm_adaptive_ops as op
from qgqm_adaptive_ops import scale_series, EntryParams

FEE_FLOOR=(1+.003)/(1-.003)-1

def cost_update(costs,prim,theta):
    e=theta._elastic
    c,o,w,y,atr=[prim[k] for k in ('ca','oa','wl','yl','atr20')]
    pw=np.r_[np.nan,w[:-1]]
    vr=prim['vr20']
    scale=np.maximum(atr,1e-8)
    thrust=np.clip((c-o)/scale,0,2)*np.clip(2*prim['clv']-1,0,1)*np.clip(vr-1,0,1)
    push=np.where((c>w)&(c>prim['prev_c']),thrust,0.)
    ride=np.where((w>y)&(c>w)&(w>pw),np.clip((c-w)/scale,0,1),0.)
    # No diagnosis masks or future labels. Weakness acts on evidence, never on the emitted color.
    shock=((o-c)>scale)&(vr>=1.5)
    rupture=(c<w)&(shock|theta._s1)
    crossed=(w<y)&(w<pw)
    gone=(c<y)&(c<w)
    loss=gone.astype(float)+crossed.astype(float)+2*rupture.astype(float)
    a=theta.warmup_dp
    # A confirmed advance retires stale selling evidence too, even while the long line lags.
    advance=(c>w)&(w>pw)&(c>prim['prev_c'])&(~rupture)
    traction=np.where(advance,np.clip((c-w)/scale,0,2),0.)
    costs[:,3]+=np.nan_to_num(((2-e)*push+traction)[a:])
    costs[:,2]+=np.nan_to_num(((1.6+.4*e)*ride+traction)[a:])
    costs[:,0]+=loss[a:]
    costs[:,1]+=1.5*loss[a:]
    return costs,loss[a:],np.nan_to_num((push+ride+traction)[a:])

def decode(costs,theta,loss,gain):
    state=np.zeros(4);hist=np.empty_like(costs);pen=theta.gamma*theta.m_cw
    debt=0.
    for i,x in enumerate(costs):
        debt=min(3.,max(0.,debt+loss[i]-.75-gain[i]))
        state[:2]*=np.exp(-gain[i])
        # Erase stale bullish advantage on breaks. Never make retreat more expensive.
        state[2:]*=np.exp(-debt)
        state=x+(state[:,None]+pen).min(axis=0)
        state=np.minimum(state-state.min(),theta.gamma)
        hist[i]=state
    return hist.argmin(axis=1),op.np_softmax(-hist/(theta.gamma/2.5),axis=1).astype(np.float32)

def behavior(o,h,l,c,v):
    s=pd.Series(c);prev=s.shift().to_numpy()
    tr=np.maximum(h-l,np.maximum(abs(h-prev),abs(l-prev)))
    atr=pd.Series(tr).rolling(20).mean().shift().to_numpy()
    oldhi=pd.Series(h).rolling(20).max().shift().to_numpy()
    vr=v/np.maximum(pd.Series(v).rolling(20).mean().shift().to_numpy(),1e-12)
    white=s.ewm(span=10,adjust=False).mean().ewm(span=10,adjust=False).mean().to_numpy()
    yellow=sum(s.rolling(i).mean() for i in [14,28,57,114]).to_numpy()/4
    live=np.isfinite(atr)&(atr>0);safe=np.where(live,atr,np.nan)
    walk=np.where(live,tr/prev,np.nan)
    bowl=white-yellow
    # A narrow bowl amplifies error. Reliability falls with ATR relative to bowl width.
    valid=live&(bowl>0)&(c<prev)&(vr<1)
    depth=np.where(valid,np.clip((white-l)/np.maximum(bowl,1e-10),0,1)*2-1,np.nan)
    weight=np.where(valid,bowl**2/(bowl**2+safe**2),0.)
    near=live&(h>=oldhi-safe)
    burst=np.minimum(vr,3)*(np.maximum(0,h-np.maximum(o,c))+np.maximum(0,o-c))/safe
    fade=np.maximum(0,prev-c)/safe/np.maximum(1,vr)
    return np.column_stack([walk,depth,np.where(near,burst,np.nan),np.where(near,fade,np.nan),weight])

def eb_depth(a):
    keep=np.isfinite(a[:,1])&(a[:,4]>0)
    d=a[keep,1];w=a[keep,4]
    if len(d)<4:return 0.
    mu=np.average(d,weights=w)
    # Heterogeneous observation uncertainty; empirical prior from disjoint blocks.
    block=np.flatnonzero(keep)//63
    means=[np.average(d[block==i],weights=w[block==i]) for i in np.unique(block)]
    noise=max(.01,np.average((d-mu)**2,weights=w))
    prior=max(.01,float(np.var(means))-noise*len(means)/w.sum())
    return mu*prior/(prior+noise/w.sum())

def fingerprint(a):
    a=a[-504:];travel=a[np.isfinite(a[:,0]),0]
    if len(travel)<126 or np.median(travel)<=0:return np.zeros(3),False
    e=np.tanh(np.log2(np.quantile(travel,.9)/np.median(travel))-1)
    b,f=np.minimum(a[np.isfinite(a[:,2]),2:4],3).sum(axis=0)
    return np.array([e,eb_depth(a),(b-f)/(b+f+10)]),True

def config(dna):
    e,w,p=map(float,dna)
    assert max(abs(e),abs(w),abs(p))<=1
    q=baseline()
    st=q.stage4;st._elastic=e
    st.gamma=7.5
    st.m_cw=op.DEFAULT_M_CW.copy()
    st.m_cw[2:,0:2]*=.9+.1*e
    st.m_cw[0,1]*=.9+.1*e
    st.m_cw[:2,2:]*=1-.2*max(0,e)
    st.m_cw[2,3]*=1-.2*max(0,e)
    st.slow_hl=round(60-10*max(0,e));st.ma_slow_win=st.slow_hl
    st.fast_hl_top=8
    st.fast_hl_bot=round(14+2*e)
    st.chand_k=2.2+.5*e+.2*w
    st.bot_icebreak_weight=1-.5*e
    q.guard.keyk_ret_atr=1.5+.2*e
    q.guard.k_yl_above_atr=2.5-.5*w
    q.entry.b3_wl_dist_atr=1.5-.5*w
    q.entry.sb1_drop_atr=1.3+.3*w
    q.stop.anchor_buf_atr=.25+.1*w
    return q

def baseline():
    cfg=op.QGQMOperatorConfig.atr_adaptive_default()
    cfg.stop.be_floor_fixed=FEE_FLOOR;cfg.stop.be_floor_atr=0.
    return cfg

def response(z,valid):
    if not valid:return np.zeros(3)
    return np.array([z[0],z[1],np.tanh(4*(z[2]-.50))])

def capacity(chip,prim):
    # Missing capacity never becomes a score. Reconstruct the same concept by turnover of money.
    mv=chip['pit_circ_mv']
    small=np.log(1e6/np.maximum(mv,1))
    alternative=np.log(np.sqrt(8e7*3e8)/np.maximum(prim['amount20'],1))
    u=np.tanh(np.where(np.isfinite(mv)&(mv>0),small,alternative))
    lock=chip['chip_bottom_lock']
    cost=np.nan_to_num(prim['vwap250_ret'],nan=0.)
    intact=np.where(np.isfinite(lock),2*lock-1,np.tanh(4*cost))
    return np.nan_to_num(u),intact

def reference_red(prim):
    c=pd.Series(prim['ca'])
    # Structural veto on an ongoing breakdown; this is NOT an ex-post crash label.
    return (((c/c.rolling(60,min_periods=20).max()-1)<=-.20)&
            (c<c.rolling(20).mean())&(c.rolling(20).mean()<c.rolling(60).mean())).to_numpy()

def signal_route(st,prim,guard,entry,chip,smallness,intact):
    n=len(st);routes=np.full(n,'NONE',dtype='U24');anchors=np.full(n,np.nan)
    sums=np.full(n,np.nan);proof=np.full(n,'EMPTY',dtype='U12')
    wave=False;used=set();turns=[];joint=np.zeros(n,bool)
    def save(i,k):
        routes[i]=k;anchors[i]=entry['anchors'][k][i]
    for i in range(1,n):
        state,prev=st[i],st[i-1]
        if state==0 and prev!=0:wave=True;used=set();turns=[]
        if state not in (0,1):wave=False;turns=[];continue
        onset=state==0 or (prev==0 and state==1)
        if wave and onset and prim['ret'][i]>=.03 and prim['ca'][i]>prim['oa'][i] and len(turns)<3:
            turns.append(chip['pit_turnover_rate'][i])
        if turns:
            sums[i]=sum(turns)
            proof[i]='UNKNOWN' if not all(np.isfinite(t) and t>=0 for t in turns) else ('PASS' if sums[i]<38 else 'EXCESS')
        if not (guard['no_overhead_s1_ok'][i] and guard['not_centipede_ok'][i] and guard['not_overextended_ok'][i]):continue
        if onset and wave:
            options=[('breakout_keyk',guard['didi_tu_cross_yl'][i] or entry['entry_breakout_keyk'][i]),
                     ('brick_local',entry['entry_brick_local'][i]),('b2_ignite',entry['entry_b2_ignite'][i])]
            for k,hit in options:
                permit=proof[i]=='PASS' or (proof[i]=='EMPTY' and k!='breakout_keyk')
                if hit and permit and k not in used:save(i,k);used.add(k);break
        elif state==1 and prev==2:
            # Every outstanding S1 in the last ten bars must have been reclaimed.
            j=max(0,i-10)
            overhead=any(guard['s1_any'][k] and np.max(prim['ca'][k+1:i+1])<prim['ha'][k] for k in range(j,i))
            if (not overhead and not guard['s1_any'][i] and prim['dif'][i]>0 and intact[i]>smallness[i]
                and prim['ca'][i]>prim['wl'][i]>prim['yl'][i] and entry['entry_breakout_keyk'][i]):
                save(i,'breakout_keyk')
        elif state==1 and prev==1:
            super1=guard['near_yl_ok'][i] and entry['entry_super_b1'][i]
            yellow=proof[i]=='PASS' and (super1 or entry['entry_b1_near_yl'][i])
            white=entry['entry_b3_relay'][i]
            joint[i]=yellow and white
            if yellow:save(i,'super_b1' if super1 else 'b1_near_yl')
            elif white:save(i,'b3_relay')
    return routes,anchors,sums,proof,joint

def trim(seg,end):
    return {k:(v[:end].copy() if isinstance(v,np.ndarray) else v) for k,v in seg.items()}

def entry_previous_j(
    seg: dict,
    prim: dict,
    stage4: dict,
    guard: dict,
    brick: dict,
    theta: EntryParams,
) -> dict:
    """Op 5: Stage-aware entry signals with strictly causal structural stop_anchor_px."""
    n = prim["n"]
    oa, ha, la, ca, va = prim["oa"], prim["ha"], prim["la"], prim["ca"], prim["va"]
    prev_v, prev_l = prim["prev_v"], prim["prev_l"]
    wl, yl, bbi, dif = prim["wl"], prim["yl"], prim["bbi"], prim["dif"]
    j = prim["kdj_j"]
    st = stage4["stage"]

    yl_ok = np.isfinite(yl) & np.isfinite(wl) & np.isfinite(bbi)
    bull_lines = yl_ok & (wl > yl) & (bbi > wl)
    amp = (ha - la) / np.maximum(prim["prev_c"], 1e-8)

    b1_amp_max = scale_series(prim, theta.mode, theta.b1_amp_fixed, theta.b1_amp_atr)
    b1_ret_min = scale_series(prim, theta.mode, theta.b1_ret_min_fixed, -theta.b1_ret_atr)
    b1_ret_max = scale_series(prim, theta.mode, theta.b1_ret_max_fixed, theta.b1_ret_atr)
    b1_core = (
        bull_lines
        & (j <= theta.b1_j_max)
        & (amp <= b1_amp_max)
        & (prim["ret"] >= b1_ret_min)
        & (prim["ret"] <= b1_ret_max)
        & (va < prev_v)
        & guard["guard_all_ok"]
    )

    # Super B1: recent heavy-volume non-limit-down washout followed by shrink & J < 0 & doji/reclaim
    sb1_drop = scale_series(prim, theta.mode, theta.sb1_drop_fixed, -theta.sb1_drop_atr)
    wash_bar = (prim["ca"] < prim["oa"]) & (prim["ret"] <= sb1_drop) & (prim["vr20"] >= theta.sb1_vr20_min)
    recent_wash_low = np.full(n, np.nan, dtype=np.float64)
    last_w_lo, last_w_t = np.nan, -999
    for t in range(n):
        if wash_bar[t]:
            last_w_lo = float(la[t])
            last_w_t = t
        if 1 <= (t - last_w_t) <= 6:
            recent_wash_low[t] = last_w_lo
    entry_super_b1 = (
        yl_ok & (wl > yl)
        & np.isfinite(recent_wash_low)
        & (ca >= recent_wash_low)
        & (j < 0.0)
        & (va < prev_v)
        & guard["no_overhead_s1_ok"]
        & guard["not_centipede_ok"]
    )

    # B2 ignite: within 5 bars after B1, breakout yang + volume up + J < b2_j_max
    b2_ret_min = scale_series(prim, theta.mode, theta.b2_ret_fixed, theta.b2_ret_atr)
    recent_b1_5 = pd.Series(b1_core | (j < theta.b1_j_max)).rolling(5, min_periods=1).max().to_numpy() > 0.5
    entry_b2_ignite = (
        yl_ok & (wl > yl)
        & recent_b1_5
        & (ca > oa)
        & (prim["ret"] >= b2_ret_min)
        & (prim["vr1"] >= theta.b2_vr1_min)
        & (np.r_[np.nan, j[:-1]] < theta.b2_j_max)
        & guard["no_overhead_s1_ok"]
        & guard["not_centipede_ok"]
    )

    # B3 relay: tight shrink-vol bar near White Line within 4 bars of B2
    b3_amp_max = scale_series(prim, theta.mode, theta.b3_amp_fixed, theta.b3_amp_atr)
    recent_b2_4 = pd.Series(np.r_[False, entry_b2_ignite[:-1]]).rolling(4, min_periods=1).max().to_numpy() > 0.5
    near_wl = np.abs(ca - wl) / np.maximum(wl, 1e-8) <= (theta.b3_wl_dist_atr * prim["atr_pct"])
    entry_b3_relay = (
        (st == 1) & yl_ok & (wl > yl) & recent_b2_4 & near_wl
        & (amp <= b3_amp_max) & (va < prev_v) & guard["no_overhead_s1_ok"]
    )

    # Gold-brick entries with Z哥 MACD>0 & WL>YL前置
    entry_brick_local = (
        brick["fanbao_local"] & (dif > 0.0) & yl_ok & (wl > yl)
        & guard["no_overhead_s1_ok"] & guard["not_centipede_ok"]
    )
    entry_brick_19 = brick["brick_19_resonance"] & guard["no_overhead_s1_ok"] & guard["not_centipede_ok"]
    entry_brick_21 = brick["brick_21_baseok"] & guard["no_overhead_s1_ok"] & guard["not_centipede_ok"]
    entry_breakout_keyk = guard["key_k_up"] & yl_ok & (wl > yl) & guard["no_overhead_s1_ok"] & guard["not_centipede_ok"]

    # Strictly causal structural stop anchor for each entry bar t
    yl_floor = np.where(yl_ok, yl * (1.0 - theta.yl_stop_buf_atr * prim["atr_pct"]), la)
    b1_anchor = np.maximum(np.minimum(la, prev_l), yl_floor)
    sb1_anchor = np.where(np.isfinite(recent_wash_low), recent_wash_low, la)
    b2_anchor = np.minimum(la, oa)
    brick_anchor = np.minimum(la, prev_l)

    anchors = {
        "b1_near_yl": b1_anchor,
        "super_b1": sb1_anchor,
        "b2_ignite": b2_anchor,
        "b3_relay": np.minimum(la, wl * (1.0 - theta.yl_stop_buf_atr * prim["atr_pct"])),
        "brick_local": brick_anchor,
        "brick_19": brick_anchor,
        "brick_21": brick_anchor,
        "breakout_keyk": np.minimum(la, oa),
    }

    return {
        "entry_b1_near_yl": b1_core,
        "entry_super_b1": entry_super_b1,
        "entry_b2_ignite": entry_b2_ignite,
        "entry_b3_relay": entry_b3_relay,
        "entry_brick_local": entry_brick_local,
        "entry_brick_19": entry_brick_19,
        "entry_brick_21": entry_brick_21,
        "entry_breakout_keyk": entry_breakout_keyk,
        "anchors": anchors,
    }


def stage31(seg,p,cfg):
    """Use original A2 clocks and reconstruct its four costs at the decoder boundary."""
    theta=cfg.stage4
    out=op.op_stage4_dualclock(seg,p,theta)
    k=theta.warmup_dp
    if hasattr(theta,'_elastic') and len(seg['dates'])>k:
        theta._s1=op.compute_s1_detector(seg,p,cfg.exit)['s1_any']
        s,t,b=(out[name][k:] for name in ('S_slow','F_top','F_bot'))
        costs=np.column_stack([np.maximum(0,s-.10)+np.maximum(0,-b),
            np.maximum(0,-s)+np.maximum(0,-t),np.maximum(0,-(s+.20))+np.maximum(0,t),
            np.maximum(0,s)+np.maximum(0,b)])
        out['stage'][k:],out['prob'][k:]=decode(costs,theta,*cost_update(costs,p,theta)[1:])
    out['stage'][reference_red(p)&(out['stage']>=0)]=3
    return out


def personal(seg,p):
    data=behavior(seg['open'],seg['high'],seg['low'],seg['close'],seg['volume'])
    n=len(data)
    df=pd.DataFrame(index=range(n))
    cuts=[0,*range(168,n,126),n]
    blocks=[]
    for start,end in zip(cuts,cuts[1:]):
        z,ok=fingerprint(data[:max(0,start-19)])
        dna=response(z,ok)
        cfg=config(dna) if ok else baseline()
        sec=trim(seg,end)
        prefix={k:(v[:end] if isinstance(v,(np.ndarray,pd.Series)) else v) for k,v in p.items()}
        prefix['n']=end
        st=stage31(sec,prefix,cfg)
        blocks.append(pd.DataFrame(dict(old=st['stage'][start:end],ready=ok,E=dna[0],W=dna[1],P=dna[2])))
    return pd.concat(blocks,ignore_index=True)


def neutral(seg,p):
    cfg=config([0.,0.,0.])
    chip=op.op_chip_capacity(seg,p,None,cfg.chip)
    st=stage31(seg,p,cfg)
    e=op.op_exit_closed_loop(seg,p,st,{},chip,cfg.exit)
    guard=op.op_breakout_and_guard(seg,p,e['s1_any'],chip,cfg.guard)
    brick=op.op_brick_signals(seg,p,chip,cfg.brick)
    ent=entry_previous_j(seg,p,st,guard,brick,cfg.entry)
    route,anchor,*_=signal_route(st['stage'],p,dict(guard,s1_any=e['s1_any']),ent,chip,*capacity(chip,p))
    return cfg,st,e,brick,route,anchor
