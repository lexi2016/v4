"""One-shot HTFZ-046 signal seal. Only date-scoped shared archive members."""
import hashlib, os, sys, math, resource, time
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow as pa

Z=Path(os.environ['Z']).resolve()
H=Z.parents[1]
A=H.parent
def one(root,pat):
    p,=root.glob(pat)
    return p

def setup():
    for k in 'X A O PK T Y'.split():
        os.environ[k]=str(Z)
    os.environ.update(F=str(one(Z.parent,'HTFZ_038_*')),U=str(one(Z.parent,'HTFZ_041_*')),
        I=str(one(A/'TOP200_HUB/03_ISOLATED_STAGING','W8_R06_*')),
        ST=str(A/'SHARED_A_SHARE_PIT_BASE/data'),
        P=str(Path.home()/'Library/Application Support/com.lexi.v35.local/state/research_panel_daily'))
setup()
from binding import ROOT, digest, checked, read, save, frozen, definitions
from second_inputs import sources, GEN
from archetype_data import INDEX, daily, KEY
from xray_features import environment, lamp_history, methods, HISTORY
from patterns import original

START,END,STOP='20260105','20260430','20260605'
J=one(Z.parent,'HTFZ_044_ACCEL_*')
PLAN='183a80ea11ee0970c5d6b2001449be679019d45456f15b37b2b81ad24c81625c'

def bind():
    pa.set_cpu_count(2)
    pa.set_io_thread_count(2)
    checked('RANK046.md',PLAN)
    home=ROOT['ST'].parent
    checked(home/'evidence/read_pins.json',INDEX)
    sys.path.insert(0,str(home/'src'))
    import reader as r
    assert Path(r.__file__).resolve()==home/'src/reader.py'
    cfg=r.contract()
    days,pin,_=sources()
    m=read(pin('candidate_receipt.json'))
    assert read(pin('/CURRENT_SELECTOR_READY_PANEL.json'))['generation_id']==GEN==m['generation_id']
    assert m['market_basis']['A']['price_basis']=='QFQ_ASOF'
    assert digest(pin('/ops/research_panel_logical.py'))==m['logical_reader_sha256']
    for k in ('selector','backtest'):
        assert digest(m['candidates'][k])==m['candidate_sha256'][k]
    dates=[d for d in days if START<=d<=STOP]
    assert dates==[d for d in cfg['calendar'] if START<=d<=STOP]
    assert len(dates)==100 and dates[76]==END and dates[96]=='20260602'
    assert all(set(dates)<=set(cfg['days'][k]) for k in ['st','trade','quotes'])
    return r,dates

def market(dates):
    from pack import stream
    (info,pf),=stream('index_daily',lambda s:s.endswith('=000300.SH.parquet'))
    f=pf.read(columns=['trade_date','ts_code','close','pre_close']).to_pandas()
    f=f.loc[f.trade_date.between(dates[0],dates[-1])].set_index('trade_date').sort_index()
    assert f.index.tolist()==dates and f.ts_code.eq('000300.SH').all()
    return f.close/f.pre_close-1,info[3]

def csv(f,name):
    f.to_csv(Z/(name+'.csv'),index=False,mode='x',encoding='utf-8-sig')

def prepare(bars,status):
    x=bars.merge(status,on=KEY,how='left',validate='1:1').sort_values(['ts_code','trade_date'])
    c=x.close*x.adj_factor
    by=x.ts_code
    def ma(v,n):
        return v.groupby(by,sort=False).rolling(n).mean().droplevel(0).reindex(x.index)
    def ema(v):
        return v.groupby(by,sort=False).ewm(span=10,adjust=False).mean().droplevel(0).reindex(x.index)
    x['W']=ema(ema(c))/x.adj_factor
    x['Y']=sum(ma(c,n) for n in (14,28,57,114))/(4*x.adj_factor)
    x['r60']=100*(c/c.groupby(by).shift(60)-1)
    x['body']=100*(x.close-x.open)/x.pre_close
    x['amplitude_pct']=100*(x.high-x.low)/x.pre_close
    x['volume']=x.vol
    x['avgamt']=ma(x.amount,20)
    x['vr5']=x.vol/ma(x.vol,5)
    x['vr20']=x.vol/ma(x.vol,20)
    x['wide']=by.str.startswith(('30','68'))
    x['wdev']=100*(x.close/x.W-1)
    x['ydev']=100*(x.close/x.Y-1)
    x['A']=True
    x['name']=by
    x['regular']=x.trade_status.eq(1)&x.st_flag.eq(0)
    x['live']=x.regular&x.Y.gt(0)&x.W.gt(0)
    x['eligible']=x.regular&(x.groupby(by).cumcount()>=39)
    return x

def tier(f):
    a=f.sort_values(['score1','code'],ascending=[False,True]).copy()
    a['rank1']=np.arange(1,len(a)+1)
    a['rank2']=a.rank1
    known=a[a.risk.notna()].sort_values(['risk','rank1'])
    a.loc[known.index,'rank2']=sorted(known.rank1)
    assert sorted(a.rank2)==sorted(a.rank1)
    return a.sort_values('rank0')

def risk(turn,weak,beta):
    if turn>=38 or (weak and beta>1):
        return 1
    if not np.isfinite(turn) or (weak and not np.isfinite(beta)):
        return np.nan
    return 0

def screen(x,cal,dates,breadth,ix,pilot):
    ns=original('20261214')
    line="ds=pd.bdate_range(end='2026-12-14',periods=30).strftime('%Y%m%d').tolist()"
    src=frozen('screen_method.txt').decode()
    assert src.count(line)==1
    definitions(src.replace(line,'ds=window[-30:]'),['bscreen'],ns)
    base=x.loc[x.trade_date.isin(dates)]
    eligible=base.loc[base.eligible].groupby('trade_date').ts_code.apply(lambda v:sorted(v)).to_dict()
    pre=base.loc[ns['base'](base)]
    # Necessary condition only. The original screen repeats every check on full prefixes.
    key=(x.close>x.open)&(100*(x.close/x.pre_close-1)>=4-1e-8)&(x.vr20>=1.5-1e-12)&(2*x.close>=x.high+x.low-1e-8)&(x.high>x.low)
    possible=key.groupby(x.ts_code).shift().groupby(x.ts_code).rolling(5).max().droplevel(0)
    pre=pre.loc[possible.reindex(pre.index).eq(1)]
    ids=set(pre.ts_code)
    print('pre',len(pre),len(ids),flush=True)
    raw=x[x.ts_code.isin(ids)]
    ns['packages']=lambda pool:raw['ts_code trade_date pre_close open high low close vol amount'.split()].itertuples(index=False,name=None)
    stock=ns['enrich'](ids)
    events=[]
    for d in dates:
        ns['window']=cal[:cal.index(d)+1]
        b=pre[pre.trade_date==d].set_index('ts_code')
        bars={k:stock[k].loc[stock[k].day<=d] for k in b.index}
        sel,_=ns['bscreen'](b,bars)
        for i,z in sel.iterrows():
            t=bars[z.code].iloc[-1-z.days]
            assert t.day==z.day<d and t.key
            strength=t.ret*t.vr*t.clv
            squeeze=1-z.amp/(16 if z.code.startswith(('30','68')) else 12)
            shrink=1/math.sqrt(z.vr5*z.vr20)
            score1=strength*(squeeze/math.sqrt(z.vr5*z.vr20))
            assert math.isclose(score1/(1+min(abs(z.wdev),abs(z.ydev))),z.score,rel_tol=1e-12)
            events.append(dict(z,trade_date=d,rank0=i+1,score1=score1,strength=strength,
                squeeze=squeeze,shrink=shrink,white_ge_yellow=z.W>=z.Y))
    f=pd.DataFrame(events).drop(columns='name')
    print('original',len(f),f.code.nunique(),flush=True)
    op=methods(J)
    feats=[]
    cuts=f.groupby('code').trade_date.apply(list).to_dict()
    checks=0
    for k,g in raw.loc[raw.ts_code.isin(cuts)].groupby('ts_code'):
        g=g.loc[g.trade_date<=max(cuts[k])].drop(columns='volume').reset_index(drop=True)
        hist=lamp_history(g,op,True)
        ret=(g.close/g.pre_close-1).set_axis(g.trade_date)
        for d in cuts[k]:
            block=cal[cal.index(d)-18:cal.index(d)+1]
            u,v=ret.reindex(block),ix.reindex(block)
            beta=u.cov(v)/v.var() if u.notna().all() else np.nan
            cols=['wave_n','wave_sum','stage']
            row=hist.reindex(index=[d],columns=cols).iloc[0]
            if checks<3 and d<max(cuts[k]):
                short=lamp_history(g[g.trade_date<=d],op,True)
                np.testing.assert_allclose(short.reindex(index=[d],columns=cols).iloc[0],row,equal_nan=True)
                checks+=1
            weak=bool(breadth.at[d,'b60']<breadth.at[d,'m5'])
            feats.append(dict(row,code=k,trade_date=d,beta=beta,weak=weak,risk=risk(row.wave_sum,weak,beta)))
    f=f.merge(pd.DataFrame(feats),on=['code','trade_date'],validate='1:1')
    result=pd.concat([tier(g) for _,g in f.groupby('trade_date')],ignore_index=True)
    assert set(eligible)==set(dates)
    assert all(t.code in eligible[t.trade_date] for t in result.itertuples())
    return result,eligible,checks

def run(pilot):
    start=time.monotonic()
    r,days=bind()
    dates=days[:5 if pilot else 77]
    end=dates[-1]
    cal=[d for d in r.contract()['calendar'] if HISTORY<=d<=end]
    ix,index_sha=market(cal[-len(dates)-18:])
    print('bound',end,index_sha,flush=True)
    bars,b,quality=environment(r,dates,end)
    print('environment',len(bars),quality,flush=True)
    st=r.table(r.DATA/'status/2026.parquet',KEY+['st_flag','trade_status'],START,end,None)
    x=prepare(bars,st)
    f,pool,n=screen(x,cal,dates,b,ix,pilot)
    print('check',len(f),n,flush=True)
    if pilot:
        csv(f,'pilot')
        return
    pilot0=pd.read_csv(Z/'pilot.csv',dtype={'trade_date':str,'day':str})
    pd.testing.assert_frame_equal(pilot0,f.iloc[:len(pilot0)],check_dtype=False,rtol=1e-10,atol=1e-10)
    c=b.loc[dates].copy()
    c['index_ret']=ix
    c['n_random']=[len(pool[d]) for d in dates]
    c['n_B']=f.groupby('trade_date').size().reindex(dates,fill_value=0)
    c['missing_status']=x.st_flag.isna().groupby(x.trade_date).sum().reindex(dates)
    c['members_sha']=[hashlib.sha256('\n'.join(pool[d]).encode()).hexdigest() for d in dates]
    csv(c.rename_axis('trade_date').reset_index(),'calendar')
    csv(f,'signals')
    save(Z/'random.json',pool)
    save(Z/'seal.json',dict(plan=PLAN,generation=GEN,reader=INDEX,index=index_sha,quality=quality,
         files={p:digest(Z/p) for p in ('calendar.csv','signals.csv','random.json')},
         source={p:digest(p) for p in ['rank046.py','archetype_eval.py','xray_features.py','binding.py']},
         original=digest(ROOT['F']/'screen_method.txt'),prefix=n,seconds=time.monotonic()-start,
         rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
if __name__=='__main__':
    assert sys.argv[1:] in [['pilot'],['seal']]
    run(sys.argv[1]=='pilot')
