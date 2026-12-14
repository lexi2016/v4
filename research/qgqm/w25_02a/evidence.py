"""Read-only extraction of evaluated predicates from pinned engines. No code rewriting."""
from dataclasses import replace
from types import SimpleNamespace
import sys
import numpy as np
import pandas as pd
from proxy_detail import inspect_wave
from frozen import templates, require

KIND = {'brick_19':'brick19','brick_local':'brick_turn','b3_relay':'b3',
        'b2_ignite':'b2','breakout_keyk':'key','trend_push':'trend_push','super_b1':'super_spring'}
ANCHOR = dict(zip(KIND, ('b19','bturn','b3','b2','keyk','push','sp')))


def observe(m, c):
    """Limit profiling to feature returns in this thread. Only read immutable outputs and locals."""
    old, new, waves = [], [], []
    targets = {m.new.compute_lockup_wave_proxy.__code__:waves,m.old.compute_features.__code__:old,
               m.new.compute_zge_three_questions_features.__code__:new}
    def read(frame, event, val):
        if event=='return' and frame.f_code in targets and val is not None:
            targets[frame.f_code].append((SimpleNamespace(**frame.f_locals),val))
    require(sys.getprofile() is None, 'active profiler')
    sys.setprofile(read)
    try:
        base = templates(m,c)
    finally:
        sys.setprofile(None)
    for (x,t),(w,_) in zip(new,waves,strict=True):
        x.detail = inspect_wave(w,t.index)
    return base,old,new


def predicates(x, t, modern):
    """Assert the complete AND-vector equals each frozen pre-router family before use."""
    c,w,y,j,o,v,vr = x.c,x.w,x.y,x.j,x.o,x.v,x.vr
    trend = dict(white_yellow=w>=y, yellow_slope=y>=x.yl_lag5)
    if modern:
        base = dict(phase=(x.stage==0)|(x.stage==1), bear=~x.lock, ready=x.enough,
                    clean=x.clean, close_yl=c>=y, wave=x.approved,
                    s1_10=x.gd['no_overhead_s1_ok'], heavy_20=x.no_overhead_heavy_20,
                    range80=x.not_aftershock)
        up = base | trend
        shared = up
    else:
        base = dict(phase=x.alive, bear=~x.lock, wave=x.approved)
        up = dict(phase=x.alive,bear=~x.lock,s1_10=x.gd['no_overhead_s1_ok'],
                  extension=x.gd['not_overextended_ok'],funding20=x.funding) | trend
        shared = up | dict(ready=x.enough,clean=x.clean)
    impulse = dict(strong=w>y, low_j=x.recent_lowj if modern else x.recent, yang=c>o,
                   rise=x.p['ret']>=x.cfg.entry.b2_ret_atr*x.atr,
                   volume=x.p['vr1']>=x.cfg.entry.b2_vr1_min, prev_j=x.prev_j<55, above=c>w)
    relay = dict(green=x.stage==1,above=c>=w,strong=w>y,
                 prior_b2=x.recent_b2 if modern else x.recent_ig,
                 amplitude=(x.h-x.l)<=x.cfg.entry.b3_amp_atr*x.p['atr20'], shrink=v<x.prev_v)
    push = dict(green=x.stage==1,strong=w>y,yang=c>o,new_high=c>x.prev_h,
                vr_band=(vr>=1.1)&(vr<=2.5), dist_w=x.dw<=1.8, prev_j=x.prev_j<60)
    flags = {
        'brick_19':base|dict(brick19=x.br['brick_19_resonance'],s1_10=x.gd['no_overhead_s1_ok'],clean=x.clean),
        'brick_local':base|dict(fanbao=x.br['fanbao_local'],yang=c>o),
        'breakout_keyk':up|dict(clean=x.clean,wave=x.approved,key_k=x.gd['key_k_up'],key_context=x.en['entry_breakout_keyk']),
        'b2_ignite':shared|impulse, 'b3_relay':up|relay, 'trend_push':shared|push}
    if modern:
        flags['brick_19'].update(dist_y=x.dy<=3.5,prev_j=x.prev_j<=55,j=j<=80)
        flags['brick_local'].update(dif=x.p['dif']>0,low_j=x.j_min3<=25,j=j<=40,shrink5=x.shrink5,dist_y=x.dy<=2.8)
        flags['breakout_keyk']['dist_y']=x.dy<=4.2
        flags['b2_ignite']['dist_y']=x.dy<=4.2
        flags['trend_push']['dist_y']=x.dy<=3.6
        for kind,tests in flags.items():
            tests['anchor']=x.anchor_clean(t['anc_'+ANCHOR[kind]].to_numpy())
    else:
        flags['brick_local'].update(clean=x.clean,j=j<=60,dist_y=(x.dy>=-1.5)&(x.dy<=2.5))
        flags['b3_relay']['ready']=x.enough
        flags['trend_push']['dist_w'] &= x.dw>=0
    for kind,g in flags.items():
        f = 'brick_fb' if not modern and kind=='brick_local' else KIND[kind]
        np.testing.assert_array_equal(np.logical_and.reduce(list(g.values())), t[f].to_numpy())
    return flags


def trace(m, segments, modern):
    frames = []
    for x,t in segments:
        rules = predicates(x,t,modern)
        z = dict(stage=x.stage, wave=x.approved, j=x.j, prev_j=x.prev_j, dy=x.dy, dw=x.dw,
                 key_up=x.gd['key_k_up'], key_down=x.gd['key_k_down'], volume_ratio=x.vr,
                 above_s1=x.gd['no_overhead_s1_ok'], white=x.w, yellow=x.y, atr=x.atr,
                 close=x.c, open=x.o, high=x.h, low=x.l, volume=x.v, ret=x.p['ret'])
        if modern:
            z.update(x.detail.to_dict('list'))
            z.update(r60=x.r60, heavy_clear=x.no_overhead_heavy_20, red=x.br.get('red_count',np.zeros(len(t))),
                     near=x.near, flow=x.flow, shrink5=x.shrink5)
            z['runner_ok'],z['runner_break']=m.loader.s1_signals(x.p,x.ex)
        else:
            z.update(funding20=x.funding)
        for kind, tests in rules.items():
            names = list(tests)
            mask = np.array(list(tests.values())).T
            z[kind] = ['|'.join(k for k,b in zip(names,row) if not b) for row in mask]
            label = 'fb' if kind=='brick_local' and not modern else ANCHOR[kind]
            z['anchor_'+kind] = t['anc_'+label].to_numpy()
        frames.append(pd.DataFrame(z,index=t.index))
    return pd.concat(frames).reindex(m.cal)


def p1_sleeve(m,c,z,segments):
    frames = []
    details = []
    def read(frame,event,val):
        if event=='return' and frame.f_code is m.new.compute_lockup_wave_proxy.__code__ and val is not None:
            details.append(SimpleNamespace(**frame.f_locals))
    for x,t in segments:
        p1 = m.loader.P1_DUAL_CLOCK_HYSTERESIS(x.stage,x.p,m.new._reference_red(x.p))
        sys.setprofile(read)
        try:
            f = m.new.compute_zge_three_questions_features(x.seg,None,'LOCKUP_WAVE_PROXY',True,m.op,
                                                           stage_override=p1)
        finally:
            sys.setprofile(None)
        np.testing.assert_equal(f.stage.to_numpy(),p1)
        frames.append(f)
    u = pd.concat(frames).reindex(m.cal)
    params = vars(z).copy()
    for k in params.keys() - {'sl','ix'}:
        if k=='stage':
            params[k]=u[k].fillna(-1).to_numpy(int)
        elif params[k].dtype==bool:
            params[k]=u[k].eq(True).to_numpy(bool)
        else:
            params[k]=u[k].to_numpy(float)
    fields = 'yl oc stage s1_any didi v3_zg_wl wl_dead_cross_yl above_both fangmaifei_score four_brick_hit flip_green is_yang high_s1'.split()
    sl = replace(z.sl, s1_soft_shrink=u.soft.eq(True).to_numpy(bool),
                 **{k:u[k].fillna(0).to_numpy(dtype=getattr(z.sl,k).dtype) for k in fields})
    reasons=pd.concat([inspect_wave(d,f.index) for d,f in zip(details,frames,strict=True)])
    return m.new.route_dna2_sleeve(SimpleNamespace(**(params|dict(sl=sl))),m.dna[c][1]), reasons.reindex(m.cal)


def build(m,c):
    (a,d,z,jumps),old,new = observe(m,c)
    u,v = trace(m,old,False), trace(m,new,True)
    require(np.array_equal(u.stage.isna().to_numpy(),a.is_halt), 'W22 unexpected stage gap')
    require(not np.any(a.entry_signal & a.is_halt), 'W22 halt trigger')
    p1,detail = p1_sleeve(m,c,z,new)
    d = replace(d,runner_ok=v.runner_ok.eq(True).to_numpy(bool),
                runner_break=v.runner_break.eq(True).to_numpy(bool),
                white_break=(v.close<v.white).to_numpy(bool))
    return SimpleNamespace(a=a,d=d,p1=p1,u=u,v=v,detail=detail,jumps=jumps)


def failures(m,c,obj,i,kind,modern):
    """Describe why the same family failed in the opposite version. Count blockers jointly."""
    t,sl,dna = (obj.v,obj.d,m.dna[c][1]) if modern else (obj.u,obj.a,m.dna[c][0])
    if kind=='super_b1':
        return 'family_absent' if not modern else ''
    row = t.iloc[i]
    blockers = row[kind].split('|') if row[kind] else []
    if (dna[i,0]==2) != (kind in ('brick_19','brick_local')):
        blockers.append('class')
    if kind=='b3_relay' and dna[i,0]==1:
        bound=1.5+(.8*(1-dna[i,1])+.4*dna[i,3] if modern else 1-dna[i,2])
        if not row.dw<=bound:
            blockers.append('white_distance')
    if not blockers and sl.entry_type[i]!=kind:
        require(sl.entry_signal[i], 'unexplained route')
        blockers.append('priority_'+sl.entry_type[i])
    return '|'.join(blockers)
