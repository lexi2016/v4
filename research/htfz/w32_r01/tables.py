import sys,time,resource
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from outcomes import *
from signals import arms
tic=time.monotonic()
bm=pd.read_csv('05_daily_benchmark.csv').set_index('i')
def fmt(a):return float(np.mean(a)) if len(a) else np.nan
def ratio(a,b):return a/b if b>0 else np.nan
def pf(a):return ratio(a[a>0].sum(),-a[a<0].sum())
def base(z,key):
 x=bm.loc[z.i,key].to_numpy()
 assert np.isfinite(x).all(),key
 return x
def dist(a):
 win=a[a>0];loss=a[a<0]
 return dict(n=len(a),mean=fmt(a),median=np.median(a),p75=np.quantile(a,.75),p90=np.quantile(a,.9),win=fmt(a>0),payoff=ratio(fmt(win),-fmt(loss)),PF=pf(a))
def paths(z):
 d={}
 for h in (20,40):
  y=z.dropna(subset=[f'mfe{h}',f'mae{h}'])
  mf=y[f'mfe{h}'];ma=y[f'mae{h}']
  r=mf[ma>0]/ma[ma>0]
  for k,v in dict(n=len(y),MFE_mean=mf.mean(),MFE_med=mf.median(),MAE_mean=ma.mean(),MAE_med=ma.median(),ratio_med=r.median(),ratio_of_medians=ratio(mf.median(),ma.median()),zero_MAE=(ma==0).sum(),all_mfe=fmt(base(y,f'all_mfe{h}')),all_mae=fmt(base(y,f'all_mae{h}'))).items():d[f'{k}_{h}']=v
 for target in (15,25):
  name=f'first{target}';y=z.dropna(subset=[name]);d[name]=y[name].mean()
  for market in ['all','top']:
   key=market+'_'+name;d[key]=fmt(base(y,key));d[key+'_lift']=ratio(d[name],d[key])
 return d
def hits(z):
 d={}
 for h in [1,5]:
  key=f'hit{h}';y=z.dropna(subset=[key]);d[key+'_n']=len(y);d[key]=y[key].mean()
  for m in ['all','top']:
   k=m+'_'+key;d[k]=fmt(base(y,k));d[k+'_lift']=ratio(d[key],d[k])
 return d
def calc(y,fee,h):
 a=y[f'r{h}_{fee}'].to_numpy();d=dist(a)
 for q in [20,30,50,-15]:
  d[f'rate{q}']=fmt(rnd(a)>=q/100 if q>0 else rnd(a)<=-.15)
 for m in ('all','top'):
  b=base(y,m+'_g'+h)-fee/1e4
  d[m+'_net']=fmt(b);d[m+'_excess_pp']=100*fmt(a-b)
  for q in [20,30,50,-15]:
   rate=fmt(base(y,f'{m}_{fee}_{h}_{q}'))
   d[f'{m}_p{q}']=rate;d[f'{m}_lift{q}']=ratio(d[f'rate{q}'],rate)
 return d
def blocks(z,freq):
 return pd.to_datetime(z.day,format='%Y%m%d').dt.to_period(freq).astype(str).to_numpy()
def weights(k):
 rng=np.random.default_rng(2101)
 return rng.multinomial(k,np.full(k,1/k),size=2000).astype(float)
def ci(v):
 v=v[np.isfinite(v)]
 return (*np.percentile(v,[2.5,97.5]),len(v)) if len(v) else (np.nan,np.nan,0)
def bootstrap(z,fee,h):
 a=z[f'r{h}_{fee}'].to_numpy(); b=base(z,'all_g'+h)-fee/1e4
 mat=dict(n=np.ones_like(a),ret=a,ex=a-b,top_ex=a-(base(z,'top_g'+h)-fee/1e4),pos=np.maximum(a,0),neg=np.maximum(-a,0))
 for q in (20,30,50):
  mat[f'y{q}']=(rnd(a)>=q/100).astype(float)
  mat[f'b{q}']=base(z,f'all_{fee}_{h}_{q}')
 out={}
 for freq in ['W','M']:
  g=pd.DataFrame(mat).groupby(blocks(z,freq)).sum()
  p=weights(len(g))@g.to_numpy()
  m=dict(zip(g.columns,p.T))
  with np.errstate(divide='ignore',invalid='ignore'):
   vect=dict(mean=m['ret']/m['n'],excess=m['ex']/m['n'],top_excess=m['top_ex']/m['n'],PF=m['pos']/m['neg'])
   for q in (20,30,50):vect[f'lift{q}']=m[f'y{q}']/m[f'b{q}']
  out[freq+'_blocks']=len(g)
  for label,v in vect.items():
   for tail,num in zip(('lo','hi','valid'),ci(v)):out[f'{freq}_{label}_{tail}']=num
 return out
def delta(x,y,a,b):
 out=dict(n_x=len(x),n_y=len(y),mean_diff=x[a].mean()-y[b].mean())
 for f in ('W','M'):
  def tab(z,k):return z.groupby(blocks(z,f))[k].agg(['sum','size'])
  t=tab(x,a).join(tab(y,b),how='outer',rsuffix='_y').fillna(0)
  u,v,w,s=(weights(len(t))@t.to_numpy()).T
  with np.errstate(invalid='ignore',divide='ignore'):interval=ci(u/v-w/s)
  out[f+'_lo'],out[f+'_hi'],out[f+'_valid']=interval
 return out
def write(name,l):
 pd.DataFrame(l).to_csv(name+'.csv',index=False,encoding='utf-8-sig',float_format='%.12g')
e0=[];hit=[];gate=[];exitrows=[];pathsrows=[];abl=[];contrasts=[];summary=[];groups={}
for variant in ['MAIN','MICRO','CORE','GE40','S10']:
 raw=pd.read_parquet('06_events_'+variant+'.parquet')
 for arm in arms:
  for cell in ('B1','B2'):
   z=raw[raw.arm.eq(arm)&(raw.B2| (cell=='B1'))].copy()
   groups[variant,arm,cell]=z
   ident=dict(variant=variant,arm=arm,cell=cell,signals=len(z),unique=z.code.nunique(),days=z.i.nunique(),daily=len(z)/233,filled=z.entry.eq('OPEN').sum(),reopened=z.reopen.eq(True).sum(),locked=z.entry.eq('LOCK_UP').sum(),absent=z.entry.eq('NO_OPEN').sum(),censored=z.entry.eq('CENSORED').sum(),estimated=z.estimated.sum())
   summary.append(ident)
   if variant=='MAIN':
    hit.append({**ident,**hits(z)})
    pathsrows.append({**ident,**paths(z)})
   for fee in fees:
    for h in terms:
     k=f'r{h}_{fee}'; y=z[z[k].notna()]
     row={**ident,'fee_bp':fee,'term':h,**calc(y,fee,h)}
     abl.append(row)
     if variant!='MAIN':continue
     if h!='wave':e0.append({**row,**hits(z)})
     gate.append({**row,'sample':'own',**bootstrap(y,fee,h)})
     if h not in ('wave','20','60'):continue
     y=z[z.common]
     id2={**ident,'fee_bp':fee,'term':h,'sample':'joint'}
     stock=y.groupby('code')[k].sum().idxmax()
     rest=y[y.code!=stock];winner=y[rnd(y.mfe20)>=.15]
     ex=dict(**id2,**calc(y,fee,h),max_code=stock,drop_n=len(y)-len(rest),drop_PF=pf(rest[k].to_numpy()),winner_n=len(winner),LossOfWinner=(winner[k]<0).mean(),**bootstrap(y,fee,h))
     for half,sub in y.groupby('half'):
      met=calc(sub,fee,h)
      for col in ('n','mean','median','PF','all_excess_pp','top_excess_pp','all_lift20','all_lift50'):ex[half+'_'+col]=met[col]
     exitrows.append(ex);gate.append(ex)
     if h!='wave':contrasts.append(dict(arm=arm,cell=cell,fee_bp=fee,term=h,comparison='WAVE_MINUS_FIXED',**delta(y,y,f'rwave_{fee}',k)))
for cell in ('B1','B2'):
 for fee in fees:
  for h in terms:
   k=f'r{h}_{fee}'
   for a,b in [(0,1),(2,3)]:
    xx,yy=[groups['MAIN',arms[z],cell].dropna(subset=[k]) for z in [a,b]]
    contrasts.append(dict(arm=arms[a],cell=cell,fee_bp=fee,term=h,comparison=arms[a]+' minus '+arms[b],**delta(xx,yy,k,k)))
write('02_E0_arms',e0);write('02_exit_comparison',exitrows);write('02_TOP200_hit',hit)
write('02_gate_bootstrap',gate);write('02_differences',contrasts)
write('03_cap_and_s1_ablation',abl);write('04_MAE_MFE_20_40',pathsrows);write('01_counts',summary)
print(len(e0),len(gate),len(exitrows),len(abl),time.monotonic()-tic,resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
