import numpy as np,pandas as pd
from signals import dates,n,start,rnd,digest
from pathlib import Path
terms=['2','5','10','20','60','wave']
fees=[75,60]
def wave(u,t,j,op):
 c,o,h,w,s=[u[k] for k in ['C','O','H','W','s1']]
 m=len(j)
 floor=np.minimum(u['L'][t,j],op*.94)
 armed=np.zeros(m,bool); live=armed.copy();live[:]=True
 prev_under=armed.copy(); peak=np.zeros(m)
 half=np.zeros(m);halfday=np.zeros(m,int);armday=halfday.copy()
 final=np.full(m,np.nan); end=np.zeros(m,int)
 why=np.full(m,'CENSORED',dtype='U16')
 def sell(mask,price,d,reason):
  hit=live&mask
  end[hit]=d
  final[hit]=price[hit]
  why[hit]=reason
  why[hit&~np.isfinite(price)]='EXIT_NO_PRICE'
  live[hit]=False
 for d in range(1,min(41,n-t)):
  a=t+d
  close=c[a,j]; ok=np.isfinite(close)
  why[live&~ok]='MISSING_PATH'; live&=ok
  if d==40:
   sell(live.copy(),close,d,'CAP40')
   break
  peak=np.maximum(peak,close)
  was=armed.copy()
  armed|=rnd(h[a,j]/op)>=1.10
  armday[live&armed&~was]=d
  under=armed&(close<w[a,j])
  if a+1==n:break
  nxt=o[a+1,j]
  sell(rnd(close/floor)<1,nxt,d+1,'FLOOR')
  if d==4:sell(~armed&(rnd(peak/op)<1.03)&(close<op),nxt,d+1,'TIME4')
  sell(armed&prev_under&under,nxt,d+1,'WHITE2')
  sell(armed&(rnd(close/peak)<=.88),nxt,d+1,'DD12')
  trim=live&was&s[a,j]&(halfday==0)
  halfday[trim]=d+1;half[trim]=nxt[trim]
  why[trim&~np.isfinite(nxt)]='HALF_NO_PRICE';live&=~(trim&~np.isfinite(nxt))
  prev_under=under
 value=np.where(halfday!=0,(half+final)/2,final)
 return dict(gwave=value/op-1,reason_exit=why,exit_d=end,half_d=halfday,armed_d=armday,half_px_ratio=np.where(halfday>0,half/op,np.nan),exit_px_ratio=final/op,floor_ratio=floor/op)
def day(u,t):
 j=np.flatnonzero(u['pool'][t])
 e=t+1
 op=u['O'][e,j]
 ok=np.isfinite(op)&~u['locked'][e,j]
 g=dict(j=j,top=u['ranks'][t,j]>0,entry=np.where(ok,'OPEN',np.where(np.isfinite(op),'LOCK_UP','NO_OPEN')),reopen=u['reopen'][e,j],open_raw=u['o'][e,j])
 op=np.where(ok,op,np.nan)
 for h in [2,5,10,20,60]:
  if t+h<n:g[f'g{h}']=u['C'][t+h,j]/op-1
 for h in [1,5]:
  if t+h<n:g[f'hit{h}']=np.where(ok,(u['ranks'][e:e+h,j]>0).any(0).astype(float),np.nan)
 for h in [20,40]:
  if t+h>=n:continue
  hi=u['H'][e:e+h,j]/op-1;lo=u['L'][e:e+h,j]/op-1
  g[f'mfe{h}']=np.maximum(0,np.max(hi,axis=0))
  g[f'mae{h}']=np.maximum(0,-np.min(lo,axis=0))
  if h==20:
   safe=np.minimum.accumulate(rnd(lo),axis=0)>-.06
   for q in [15,25]:
    g[f'first{q}']=np.where(np.isfinite(g['mfe20']),((rnd(hi)>=q/100)&safe).any(0).astype(float),np.nan)
 g.update(wave(u,t,j,op))
 for k in ['reason_exit','armed_d','half_d','exit_d']:
  g[k][~ok]='NO_ENTRY' if k=='reason_exit' else 0
 return g
def bench(t,g):
 b=dict(i=t,day=dates[t],pool=len(g['j']),tradable=int((g['entry']=='OPEN').sum()),locks=int((g['entry']=='LOCK_UP').sum()))
 for group,keep in [('all',np.ones(len(g['j']),bool)),('top',g['top'])]:
  for term in terms:
   k='g'+term
   if k not in g:continue
   a=g[k][keep&np.isfinite(g[k])]
   b[f'{group}_n{term}']=len(a)
   if not len(a):continue
   b[f'{group}_g{term}']=a.mean()
   for fee in fees:
    x=rnd(a-fee/1e4)
    for target in (20,30,50,-15):
     b[f'{group}_{fee}_{term}_{target}']=((x>=target/100) if target>0 else (x<=-.15)).mean()
  for k in ['first15','first25','hit1','hit5','mae20','mae40','mfe20','mfe40']:
   if k in g:
    a=g[k][keep&np.isfinite(g[k])]
    b[f'{group}_{k}']=a.mean() if len(a) else np.nan
 return b
def evaluate(u,x):
 rows=[]; tables=[]
 for t in range(start,n-1):
  g=day(u,t)
  rows.append(bench(t,g))
  idx=x.loc[x.i==t,'j'].unique()
  r=np.searchsorted(g['j'],idx)
  assert np.array_equal(g['j'][r],idx)
  tables.append(pd.DataFrame({**{k:v[r] for k,v in g.items()},'i':t}))
 b=pd.DataFrame(rows)
 b.to_csv('05_daily_benchmark.csv',index=False)
 detail=x.merge(pd.concat(tables,ignore_index=True),on=['i','j'],how='left',validate='many_to_one')
 detail['entry']=detail.entry.fillna('CENSORED')
 for k in terms:
  for fee in fees:detail[f'r{k}_{fee}']=detail['g'+k]-fee/1e4
 detail['common']=detail[['g20','g60','gwave','mfe20']].notna().all(axis=1)
 detail['half']=np.where(detail.day<='20260630','H1','H2')
 assert detail[detail.entry!='OPEN'][['g'+k for k in terms]].isna().all().all()
 assert detail.loc[detail.common,'i'].max()<n-60
 for name,df in detail.groupby('variant'):
  df.to_parquet('06_events_'+name+'.parquet',index=False,compression='zstd')
 raw=pd.read_parquet('01_raw_triggers.parquet')
 for k,v in enumerate(np.array_split(np.arange(len(raw)),2)):
  raw.iloc[v].to_parquet(f'01_triggers_{k+1}.parquet',index=False,compression='zstd')
 print(detail.groupby(['variant','entry']).size())
