"""044 signal-side features, no outcomes. The frozen lamp has no filesystem data reader."""
import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace
import json

import numpy as np
import pandas as pd

from xray_lock import LOCK, sha

LAMP='727c8a2be85fe4544935dde707f1dc567d7391bfe07620082ce7e95107f7a529'
HISTORY='20250701'
SIGNALS='2dc4e3b5a4c1464411c86436b4442ce4da2e48d6dee20cfdc4a6a6a0f6854a15'
KEY=['trade_date','ts_code']


def methods(j):
    assert sha(j/'lamp.json')==LAMP and sha('XRAY.md')==LOCK
    cfg=json.loads((j/'lamp.json').read_text())
    lamp,shapes=j/'FOUR_STAGE_W25_01B.py',j/'SHAPES.py'
    assert sha(lamp)==cfg['stage_sha256'] and sha(shapes)==cfg['formulas_sha256']
    spec=importlib.util.spec_from_file_location('htfz044_lamp',lamp)
    module=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=module
    spec.loader.exec_module(module)
    formulas=dict(vars(module))
    exec(compile(shapes.read_text(),'isolated_shapes','exec'),formulas)
    return SimpleNamespace(**formulas)


def ordinary(t):
    # Raw volume in shares, float_share in 10k shares; rate in percent.
    calc=t.vol/(100*t.float_share)
    rate=t.turnover_rate
    ok=(t.float_share.gt(0)&rate.ge(0)&t.arithmetic_warning.eq(False)&
        np.isfinite(rate)&np.isfinite(calc)&(calc-rate).abs().le(.0000500001))
    return rate.where(ok)


def environment(reader,days,end,turn=True):
    from archetype_data import daily,archive
    bars=daily(reader,HISTORY,end,True)
    fac=archive(reader,'adj_factor',['adj_factor'],HISTORY,end)
    bars=bars.merge(fac,on=KEY,how='left',validate='1:1').sort_values(['ts_code','trade_date'])
    assert bars.trade_date.max()==end and not bars.duplicated(KEY).any()
    level=bars.close*bars.adj_factor.where(bars.adj_factor.gt(0))
    ma=level.groupby(bars.ts_code).rolling(60).mean().droplevel(0).reindex(bars.index)
    good=(ma>0)&(level>0)
    b=pd.DataFrame(dict(valid=good.groupby(bars.trade_date).sum(),
        above=(good&(level>ma)).groupby(bars.trade_date).sum()))
    b['b60']=100*b.above/b.valid
    b['m5']=b.b60.rolling(5).mean()
    b['on']=b.b60.ge(b.m5).where(b.m5.notna())
    assert b.reindex(days)['on'].notna().all()
    sh=bars[bars.ts_code.str.endswith(('.SH','.SZ'))].copy()
    if not turn:
        return sh,b,{}
    mv=reader.load('mv',HISTORY,end,strict=False)
    sh=sh.merge(mv[KEY+['float_share','turnover_rate','arithmetic_warning']],on=KEY,how='left',validate='1:1')
    sh['turn']=ordinary(sh)
    cal=pd.Index([d for d in reader.contract()['calendar'] if HISTORY<=d<=end])
    day_num=pd.Series(cal.get_indexer(sh.trade_date),index=sh.index)
    assert day_num.ge(0).all()
    sh['turn5']=sh.groupby('ts_code',sort=False).turn.rolling(5).mean().droplevel(0).reindex(sh.index)
    sh['turn5']=sh.turn5.where(day_num.groupby(sh.ts_code).diff(4).eq(4))
    for n in ['turn','turn5']:
        sh[n+'_pct']=100*sh.groupby('trade_date')[n].rank(method='average',pct=True)
    sample=sh[sh.trade_date.isin(days)]
    stats=dict(rows=len(sample),valid=int(sample.turn.notna().sum()),
               unknown=int(sample.turn.isna().sum()),warnings=int(sample.arithmetic_warning.eq(True).sum()),
               missing_rate=int(sample.turnover_rate.isna().sum()),five=int(sample.turn5.notna().sum()))
    return sh,b,stats


def wave_state(stage,up,rates):
    buf=[]
    counts=[];total=[]
    for i,s in enumerate(stage):
        if s not in (0,1) or (s==0 and (i==0 or stage[i-1]!=0)):
            buf=[]
        if s in (0,1) and up[i] and len(buf)<3:
            buf.append(rates[i])
        counts.append(len(buf))
        total.append(sum(buf) if buf else np.nan)
    return np.array(counts),np.array(total)


def lamp_history(raw,op,confirm):
    df=raw.rename(columns=dict(trade_date='date',open='raw_open',high='raw_high',low='raw_low',
                               close='raw_close',pre_close='ref_prev_close',vol='volume')).copy()
    df['LIM']=.2 if df.ts_code.iat[0].startswith(('30','68')) else .10
    hf=op.to_causal_hfq(df)
    parts,_=op.split_causal_segments(hf,op)
    out=[]
    for seg in parts:
        n=len(seg['dates'])
        if n<114:
            continue
        rates=df.set_index('date').turn.loc[seg['dates']].to_numpy(float)
        a=op.compute_zge_three_questions_features(seg,rates,'TURNOVER_CERTIFIED_LT38',False,op)
        stage=a.stage.to_numpy()
        if confirm:
            primary,lock=op.identify(seg)
            np.testing.assert_array_equal(primary,stage)
            np.testing.assert_array_equal(lock,a.lock)
        count,total=wave_state(stage,a.up3.to_numpy(),rates)
        assert ((np.isfinite(total)&(total<38))==a.proof.eq(1)).all()
        v=a[['stage','vr_ex','prior_j','j','dy','dw','proof','raw19','brick19','trend_push',
             'overhead10','overhead20','clean','q12','not_aftershock','anc_push','anc_b19']].copy()
        v['wave_n']=count
        v['wave_sum']=total
        v['prev_stage']=a.stage.shift()
        v['fresh_green']=a.stage.eq(1)&a.stage.shift().ne(1)
        v['held_green']=a.stage.eq(1)&a.stage.shift().eq(1)
        v['shape_push']=(a.stage.eq(1)&(a.wl>a.yl)&(a.yl>=a.yl.shift(5))&
            (seg['close']>seg['open'])&(seg['close']>np.r_[np.nan,seg['high'][:-1]])&
            a.vr_ex.between(1.1,2.5)&a.dw.le(1.8)&a.prior_j.lt(60)&a.dy.le(3.6))
        # Distinguish the required true-turnover version from unsupported production PIT certification.
        v=v.astype({'raw19':'boolean','brick19':'boolean','trend_push':'boolean'})
        v.loc[~np.isfinite(rates),['raw19','brick19']]=None
        v.loc[a.proof.eq(-2),['brick19','trend_push']]=None
        v=v.iloc[113:].copy()
        v.index.name='trade_date'
        out.append(v)
    return pd.concat(out) if out else pd.DataFrame(index=pd.Index([],name='trade_date'))


def measures(x):
    from archetypes import features,build
    h=features(x)
    h['y5']=100*(h.Y/h.Y.shift(5)-1)
    h['ydev']=100*(h.close/h.Y-1)
    h['yplus']=h.ydev.clip(lower=0)
    for n in [60,120]:
        h['gain'+str(n)]=100*(h.close/h.low.rolling(n).min()-1)
    red=x.vol.where(x.close>x.open,0)
    for n in [10,20]:
        h['red'+str(n)]=100*(red.shift().rolling(n).sum()/x.vol.shift().rolling(n).sum())
    stalled=x.vol.ge(x.vol.rolling(20).max()) & x.close.le(x.pre_close)
    h['stall']=stalled.astype(float).shift().rolling(20).max()
    h['wy']=np.sign(h.W-h.Y)
    h['ysign']=np.sign(h.y5)
    return h


def project(x,days,op,confirm=True):
    from archetypes import build
    x=x[x.trade_date<=max(days)].reset_index(drop=True)
    a=measures(x)
    keep='trade_date ts_code turn turn_pct turn5 turn5_pct y5 ydev yplus gain60 gain120 red10 red20 stall wy ysign'.split()
    y=a.loc[a.trade_date.isin(days),keep].copy()
    y['gentle']=[bool(build(a,t)[0]) for t in y.index]
    y['price_check']=x.loc[y.index,'close']
    y['w_check']=a.W.loc[y.index]/a.adj_factor.loc[y.index]
    y['y_check']=a.Y.loc[y.index]/a.adj_factor.loc[y.index]
    result=y.join(lamp_history(x,op,confirm),on='trade_date',validate='1:1')
    return result.reset_index(drop=True)


def sample():
    from archetype_data import Z,read
    meta=read(Z/'screen.json')
    assert sha(Z/'screen.json')==SIGNALS and sha(Z/'sealed.csv')==meta['signals']
    assert all(sha(p)==s for p,s in meta['inputs'].items())
    df=pd.read_csv(Z/'sealed.csv',dtype={'trade_date':str,'ts_code':str})
    df=df[df.group=='主升加速'][KEY+['close','white','yellow','name','break_day']].copy()
    assert len(df)==3626 and df.ts_code.nunique()==1037 and not df.duplicated(KEY).any()
    return df


def main(canary):
    from archetype_data import bind,save,END
    root=Path(os.environ['J'])
    op=methods(root)
    r,dates=bind()
    df=sample()
    if canary:
        df=df[df.ts_code.isin(['000404.SZ','000565.SZ','000593.SZ'])]
        assert len(df)>=3
    bars,b,audit=environment(r,dates[:30],END)
    grp=bars[bars.ts_code.isin(df.ts_code)].groupby('ts_code')
    rows=[];checked=0
    for i,(c,g) in enumerate(df.groupby('ts_code')):
        raw=grp.get_group(c)
        days=sorted(g.trade_date)
        obj=project(raw,days,op)
        rows.append(obj)
        if len(days)>1:
            prefix=project(raw[raw.trade_date<=days[0]],days[:1],op,False)
            assert len(prefix)==1
            pd.testing.assert_frame_equal(obj.iloc[:1],prefix.reindex(columns=obj.columns),
                                          check_dtype=False,check_exact=True)
            checked+=1
        if (i+1)%250==0:
            print('done',i+1,flush=True)
    out=df.merge(pd.concat(rows,ignore_index=True),on=KEY,validate='1:1')
    assert len(out)==len(df)
    for col,other in [('close','price_check'),('white','w_check'),('yellow','y_check')]:
        np.testing.assert_allclose(out[col],out[other],atol=1e-5,rtol=1e-5)
    out=out.join(b[['b60','m5','on']],on='trade_date')
    print('features',len(out),'stage',out.stage.value_counts(dropna=False).to_dict(),
          'turn',out.turn.count(),'truncated',checked,flush=True)
    if canary:
        return
    out.to_csv(root/'decisions.csv',index=False,mode='x')
    save(root/'decisions.json',dict(rules=LOCK,cap=LAMP,signals=SIGNALS,
        decisions=sha(root/'decisions.csv'),source=sha(__file__),prefix=checked,
        known_turn=int(out.turn.count()),known_5d=int(out.turn5.count()),coverage=audit,
        stage_codes=op.COLORS,stage_known=int(out.stage.count()),N=len(out),
        signal_max=out.trade_date.max(),rechecked_prices=True,standalone_stage_match=True))


if __name__=='__main__':
    assert sys.argv[1:] in (['--canary'],['--seal'])
    main(sys.argv[1]=='--canary')
