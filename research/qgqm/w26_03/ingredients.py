"""Project vetted daily_basic fields onto existing legacy60 keys. No additional price store."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
from recover import recover

HERE = Path(__file__).resolve().parent
PIN = dict(plan='5f97cb3c22495eb568ce4c7abf4e7dc6267f80ebb95d55f6661a7b8d4b270c2d',
    reader='e0d2039fa82076ae239ab76b838db0c4d821213515b3f6197b2145f0a6475ad1',
    loader='f3ce7d4dd153e3582ab7b157e7f818ff04e52a4fe66b25c2d5b7b797584db87b',
    panel='b764ff50ed11803eeef8941529cda6c631566735d36f02602c747aedecc5fab7',
    roster='89e3270865baedc93bede7a58a3fe2111071d254904aae604e31954b4f717328')
KEY = ['ts_code','trade_date']
FIELDS = ['turnover_rate','circ_mv','holding_ret']
CANARY = ['000509.SZ','300053.SZ','600422.SH']


def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def module(k,p):
    if p.is_symlink() or sha(p)!=PIN[k]:
        raise ValueError('source mismatch: '+k)
    spec = importlib.util.spec_from_file_location('qgqm_'+k,p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def holding(close,pct,reset):
    """Finite 250-session window, full replacement at 100%, no retained pre-window mass."""
    close, pct = np.asarray(close,float),np.asarray(pct,float)
    if not (len(close)==len(pct)==len(reset) and (close>0).all() and np.isfinite(close).all()):
        raise ValueError('bad price series')
    rate = np.where(np.isfinite(pct)&(pct>=0),np.minimum(1.,pct*.01),np.nan)
    weights = np.zeros(250)
    out = np.full(len(close),np.nan)
    valid = np.zeros(len(close),int)
    run = 0
    for i,r in enumerate(rate):
        if reset[i] or not np.isfinite(r):
            weights.fill(0)
            run = 0
        if not np.isfinite(r):
            continue
        weights[:-1] = weights[1:]*(1.-r)
        weights[-1] = r
        run += 1
        valid[i] = run
        if run>=250 and weights.sum()>1e-6:
            cost = np.dot(weights,close[i-249:i+1])/weights.sum()
            out[i] = close[i]/cost-1.
    return out,valid


def direct(price,turn):
    """Independent scalar check for one complete window."""
    assert len(price)==len(turn)==250
    amount = units = 0.
    for p,t in zip(price,turn):
        w = min(t/100,1.)
        amount = amount*(1-w)+w*p
        units = units*(1-w)+w
    return price[-1]*units/amount-1 if units>1e-6 else np.nan


def pull(reader,codes):
    chunks, audit = [],[]
    for y in range(2010,2017):
        v=reader.load('mv',str(y)+'0101',str(y)+'1231',project='QGQM',strict=False,
                      bridge=y<2015,allow_gaps=False,codes=codes,include_bj=False)
        assert v.attrs['strict_pit'] is False and not v.attrs['missing_sessions']
        assert set(v.ts_code)<=set(codes) and v.trade_date.str.startswith(str(y)).all()
        src = v.source_id.eq(0).fillna(False)
        audit.append(dict(year=y,returned=len(v),direct=int(src.sum()),warning=int(v.arithmetic_warning.eq(True).sum())))
        x=v.loc[src,KEY+['turnover_rate','circ_mv','float_share','arithmetic_warning']].copy()
        x['trade_date']=pd.to_datetime(x.trade_date,format='%Y%m%d').dt.strftime('%Y-%m-%d')
        chunks.append(x)
    facts=pd.concat(chunks,ignore_index=True)
    assert not facts.duplicated(KEY).any()
    return facts,audit


def project(loader,quotes,facts):
    frames,checks=[],[]
    for c,g in quotes.groupby('code',sort=True):
        p=loader.dev_symbol(g)
        x=p.rename(columns={'date':'trade_date'}).merge(facts.loc[facts.ts_code==c],on=KEY,
            how='left',validate='1:1',indicator=True)
        assert x.trade_date.is_monotonic_increasing
        x['reported']=x['_merge'].eq('both')
        flagged=x.arithmetic_warning.fillna(False).astype(bool)
        x['turnover_rate']=x.turnover_rate.where(x.turnover_rate.ge(0)&np.isfinite(x.turnover_rate))
        x['circ_mv']=x.circ_mv.where(x.circ_mv.gt(0)&np.isfinite(x.circ_mv)&~flagged)
        x['mv_alert']=flagged
        t=x.turnover_rate.to_numpy(float)
        v=x.close.to_numpy(float)
        breaks=pd.to_datetime(x.trade_date).diff().dt.days.gt(30).to_numpy()
        jumps=np.r_[False,np.abs(v[1:]/v[:-1]-1)>.22]
        reset=breaks|jumps
        x['holding_ret'],life=holding(v,t,reset)
        x['valid_bars']=np.minimum(250,life).astype('int16')
        x['reason']=np.select([~np.isfinite(t),life<250,~np.isfinite(x.holding_ret)],
                              ['NO_TURN','SHORT_WINDOW','NO_MASS'],default='OK')
        length=np.arange(len(x))+1
        length-=np.maximum.accumulate(np.where(reset,length-1,0))
        x['length_ok']=length>=250
        # Diagnostics do not replace a provider observation.
        approx=x.raw_volume/(100*x.float_share)
        price=x.circ_mv/x.float_share
        x['turn_gap']=abs(approx-x.turnover_rate)
        x['price_gap']=abs(price-x.raw_close)
        # Keep the original observations. A local denominator conflict flags the entire
        # affected rolling window for uses requiring a cross-checked turnover series.
        x['turn_conflict']=x.turn_gap.gt(.01)
        filtered=np.where(x.turn_conflict,np.nan,t)
        x['holding_ret_checked'],_=holding(v,filtered,reset)
        ok=x.holding_ret_checked.notna()
        np.testing.assert_allclose(x.loc[ok,'holding_ret_checked'],x.loc[ok,'holding_ret'],rtol=0,atol=1e-12)
        ready=np.flatnonzero(x.holding_ret.notna().to_numpy())
        for i in np.unique(ready[[0,len(ready)//2,-1]]) if len(ready) else []:
            assert not reset[i-248:i+1].any()
            expected=direct(v[i-249:i+1],t[i-249:i+1])
            assert abs(expected-x.holding_ret.iat[i])<1e-12
            checks.append((c,x.trade_date.iat[i]))
        frames.append(x[KEY+FIELDS+['reported','mv_alert','valid_bars','reason','length_ok','turn_gap','price_gap','turn_conflict','holding_ret_checked']])
    return pd.concat(frames,ignore_index=True),checks


def coverage(x):
    return dict(n=len(x),days=x.trade_date.nunique(),codes=x.ts_code.nunique(),source_keys=int(x.reported.sum()),
        turn_checked=int((x.turnover_rate.notna()&~x.turn_conflict).sum()),
        holding_checked=int(x.holding_ret_checked.count()),alerts=int(x.mv_alert.sum()),length_ok=int(x.length_ok.sum()),all3=int(x[FIELDS].notna().all(axis=1).sum()),
        **{k:int(x[k].count()) for k in FIELDS},turn_over_100=int((x.turnover_rate>100).sum()),
        turn_gap_gt_001pp=int(x.turn_gap.gt(.01).sum()),price_gap_gt_1cent=int(x.price_gap.gt(.010001).sum()),
        med_turn=x.turnover_rate.median(),med_circ_yi=x.circ_mv.median()/1e4,med_profit=x.holding_ret.median())


def run(a):
    assert __debug__ and sys.dont_write_bytecode and sha(HERE/'PLAN.md')==PIN['plan']
    loader=module('loader',a.loader)
    reader=module('reader',a.reader)
    assert sha(a.roster)==PIN['roster']
    codes=sorted(pd.read_csv(a.roster).code.tolist())
    assert len(set(codes))==len(codes)==60
    q=loader.load_dev(a.panel,PIN['panel'],codes)
    assert len(q)==91271
    small,_=pull(reader,CANARY)
    can,probes=project(loader,q[q.code.isin(CANARY)],small)
    assert set(can.ts_code)==set(CANARY) and can.holding_ret.count()>0
    print('canary',len(can),len(probes),flush=True)
    facts,years=pull(reader,codes)
    base_keys=facts[KEY].copy()
    facts,repair=recover(reader,q,facts,CANARY)
    x,checks=project(loader,q,facts)
    pd.testing.assert_frame_equal(can,x[x.ts_code.isin(CANARY)].reset_index(drop=True))
    ev=x[x.trade_date>='2014-01-01']
    assert len(x)==91271 and len(ev)==40115 and int(ev.length_ok.sum())==26813
    assert not x.duplicated(KEY).any() and x.trade_date.max()=='2016-12-30'
    rows=[dict(period=period,**coverage(group)) for period,group in
          [('2010-16',x),('2014-16',ev),*x.groupby(x.trade_date.str[:4])]]
    issue=x[x.turn_gap.gt(.01)|x.price_gap.gt(.010001)|~x.reported|x.mv_alert]
    issue[KEY+['turn_gap','price_gap','mv_alert','reported']].to_csv(a.out/'unit_checks.csv',index=False)
    pd.DataFrame(rows).to_csv(a.out/'coverage.csv',index=False)
    z=x[KEY+FIELDS+['reported','mv_alert','valid_bars','reason','turn_conflict','holding_ret_checked']].copy()
    z['archive_recovery']=z.reported & ~pd.MultiIndex.from_frame(z[KEY]).isin(pd.MultiIndex.from_frame(base_keys))
    z["turnover_rate_checked"]=z.turnover_rate.mask(z.turn_conflict)
    z.attrs.update(strict_pit=False,source='Tushare daily_basic, shared mv, source_id 0',
                   clock='economic date close proxy, earliest use next session',
                   units='turnover_rate pct; circ_mv 10k CNY; holding_ret fraction')
    file=a.out/'legacy60_eod_features.parquet'
    z.to_parquet(file,index=False,compression='zstd')
    pd.testing.assert_frame_equal(z,pd.read_parquet(file),check_exact=True)
    signatures={}
    base=reader.HERE.parent/'SHARED_A_SHARE_PIT_BASE'
    early=json.loads((reader.HERE/'evidence/bridge.json').read_text())['years']
    late=json.loads((base/'evidence/read_pins.json').read_text())['pins']
    for y in map(str,range(2010,2017)):
        signatures[y]=early[y]['files']['mv']['sha256'] if y<'2015' else late[str(base/'data/market_value'/(y+'.parquet'))][1]
    audit=dict(pins=PIN,source_years=years,partition_sha=signatures,probes=len(checks),
        source_only_keys=len(facts)-int(x.reported.sum()),input_rows=len(x),script=sha(Path(__file__)),recovery=repair,recovery_code=sha(HERE/"recover.py"),
        feature_sha=sha(file),strict_pit=False,model_changed=False,orders_sent=False)
    (a.out/'eod.json').write_text(json.dumps(audit,indent=2))
    print('complete',len(x),'eval',len(ev),'checks',len(checks),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ('panel','roster','loader','reader','out'):
        p.add_argument('--'+k,type=Path,required=True)
    args=p.parse_args()
    args.out.mkdir(exist_ok=False)
    run(args)
