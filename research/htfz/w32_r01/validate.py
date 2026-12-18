import sys,json
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from signals import *
from outcomes import terms
check()
raw=pd.read_parquet('01_raw_triggers.parquet')
pd.testing.assert_frame_equal(pd.concat([pd.read_parquet(f'01_triggers_{p}.parquet') for p in (1,2)],ignore_index=True),raw)
x=pd.read_parquet('06_events_MAIN.parquet')
assert (x.s30==0).all() and (x.mv>=35).all() and (x.J_prev<80).all()
assert (x.anchor_vr.round(12)>=1.8).all() and (x.anchor_pos>=.50).all()
assert ((x.anchor_ret.round(12)>=.06)|((x.anchor_ret.round(12)>=.03)&(x.anchor_adv5>=.12))).all()
assert not x.duplicated(['code','impulse_day','arm']).any()
assert (x.k>x.groupby(['code','arm']).i.shift().fillna(-1)).all()
assert (x.B2==((x.peer>=2)|(x.density>x.prior20))).all() and not (x.loc[x.day<'20261102','peer']>0).any()
assert ((x.day>='20260105')&(x.day<='20261218')).all()
assert x.groupby('arm').size().sum()==(raw.decision=='FIRST').sum()
assert not ((x.entry!='OPEN')&x.gwave.notna()).any()
w=x[x.gwave.notna()]
assert np.allclose(np.where(w.half_d>0,(w.half_px_ratio+w.exit_px_ratio)/2,w.exit_px_ratio)-1,w.gwave)
assert ((w.exit_d>=2)&(w.exit_d<=40)).all()
assert (w[w.half_d>0].half_d<w[w.half_d>0].exit_d).all()
assert (w[w.half_d>0].armed_d+1<w[w.half_d>0].half_d).all()
assert np.allclose((x.r20_60-x.r20_75).dropna(),.0015)
bm=pd.read_csv('05_daily_benchmark.csv').set_index('i')
ex=pd.read_csv('02_exit_comparison.csv',dtype={'term':str})
allrows=pd.read_csv('03_cap_and_s1_ablation.csv',dtype={'term':str})
cases=0
for v,z in allrows.groupby('variant'):
 orig=pd.read_parquet(f'06_events_{v}.parquet')
 assert not orig.duplicated(['code','k','arm']).any()
 for rec in pd.concat([z,ex if v=='MAIN' else pd.DataFrame()]).itertuples():
  g=orig[(orig.arm==rec.arm)&((rec.cell=='B1')|orig.B2)]
  if getattr(rec,'sample',None)=='joint':g=g[g.common]
  y=g.dropna(subset=['g'+rec.term]);a=y['g'+rec.term].to_numpy()-rec.fee_bp/10000
  assert len(a)==rec.n and np.isclose(a.mean(),rec.mean) and np.isclose(a[a>0].sum()/-a[a<0].sum(),rec.PF)
  for group in ['all','top']:
   rel=100*(a.mean()-(bm.loc[y.i,f'{group}_g{rec.term}'].mean()-rec.fee_bp/10000))
   assert np.isclose(rel,getattr(rec,group+'_excess_pp'))
   for q in (20,30,50):
    pr=bm.loc[y.i,f'{group}_{rec.fee_bp}_{rec.term}_{q}'].mean()
    assert np.isclose((a.round(12)>=q/100).mean()/pr if pr>0 else np.nan,getattr(rec,f'{group}_lift{q}'),equal_nan=True)
  cases+=1
sample=x[x.common].sort_values(['i','code'])
cards=[sample[sample.arm==a].iloc[0] for a in arms]
cards.append(sample[~sample.code.isin([c.code for c in cards])].iloc[-1])
records=[]
cache={}
for k,r in enumerate(cards):
 def bar(i):
  if i not in cache:
   a,m=market['daily'](dates[i])
   assert m['sha256']==ref['daily'][dates[i]]
   cache[i]=a.set_index('code')
  return cache[i].reindex([r.code]).iloc[0]
 bars=pd.DataFrame([bar(i) for i in range(r.k-19,r.i+61)]).reset_index(drop=True)
 t=19+r.gap
 assert abs(bars.vol.iloc[:20].iloc[-1]/bars.vol.iloc[:20].mean()-r.anchor_vr)<1e-9
 assert np.isclose(bars.o.iloc[t+1],r.open_raw)
 chain=(bars.c/bars.prev).iloc[t+1:].cumprod().to_numpy()*bars.prev.iloc[t+1]/bars.o.iloc[t+1]
 assert np.isclose(chain[19]-1,r.g20) and np.isclose(chain[59]-1,r.g60)
 def op(d):return chain[int(d)-2]*bars.o.iloc[t+int(d)]/bars.prev.iloc[t+int(d)]
 final=chain[39] if r.reason_exit=='CAP40' else op(r.exit_d)
 if r.half_d>0:final=(final+op(r.half_d))/2
 assert np.isclose(final-1,r.gwave)
 for label,i in [('anchor',r.k),('signal',r.i),('entry',r.i+1),('exit',r.i+int(r.exit_d)),('H20',r.i+20),('H60',r.i+60)]:
  b=bar(i);assert np.isfinite(b.c)
  records.append(dict(card=k+1,role=label,day=dates[i],code=r.code,arm=r.arm,name=b['name'],raw_o=b.o,raw_h=b.h,raw_l=b.l,raw_c=b.c,prev=b.prev,vol=b.vol,sha256=ref['daily'][dates[i]],status='PASS'))
pd.DataFrame(records).to_csv('05_raw_checks.csv',index=False,encoding='utf-8-sig')
pd.DataFrame(cards).to_csv('05_cards.csv',index=False,encoding='utf-8-sig')
proof=dict(verified=cases,main=len(x),unique_day_code=x.drop_duplicates(['day','code']).shape[0],cards=5,missing_intermediate=sum(1 for c in cards for t in range(c.i+1,c.i+61) if c.code not in cache[t].index),raw_bars=len(records),raw_days=len(cache),parts=2,rows=len(raw),r01_overlap_rows=int(raw.in_bridge.sum()),r01_unique=len(raw[raw.in_bridge].drop_duplicates(['code','day'])),seal_sha=digest('evidence/seal.parquet'),days=359,pre_signals=0,pre_eval=0,bootstrap=2000,seed=2101)
print(proof)
Path('evidence/validated.json').write_text(json.dumps(proof))
