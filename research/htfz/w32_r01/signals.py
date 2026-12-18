from pathlib import Path
import os,json,sys,runpy,hashlib
import pandas as pd,numpy as np
from check import digest,check
A=Path(os.environ['A'])
ref=json.load(open('private/ref.json'))
assert digest('FREEZE.md')==Path('plan.sha').read_text().split()[0]
assert digest(A/'market.py')==ref['market']
market=runpy.run_path(str(A/'market.py'))
dates=np.array(market['dates']); start=market['start']; n=len(dates)
arms=['C_ABOVE_A2','C_ABOVE_A1','B_BELOW_SB1','B_BELOW_BLIND_A1']
def roll(x,k,func='mean'):
 return getattr(pd.DataFrame(x).rolling(k),func)().to_numpy()
def lag(x,k=1):
 y=np.full(x.shape,np.nan); y[k:]=x[:-k];return y
def rnd(x):return np.round(x,12)
def div(a,b):return np.divide(a,b,out=np.full_like(a,np.nan,dtype=float),where=b>0)
def ema(x):return pd.DataFrame(x).ewm(span=10,adjust=False,ignore_na=True).mean().to_numpy()
def tech(u):
 c,o,h,l,p,v=[u[k] for k in ['C','O','H','L','P','vol']]
 ret=rnd(u['ret']); vr=rnd(div(v,roll(v,20)))
 u['vr']=vr; u['W']=ema(ema(c))
 u['Y']=sum(roll(c,k) for k in (14,28,57,114))/4
 u['atr']=roll(np.maximum(h-l,np.maximum(abs(h-p),abs(l-p))),14)
 lo=roll(l,9,'min')
 rsv=100*div(c-lo,roll(h,9,'max')-lo)
 j=np.full_like(c,np.nan); K=D=np.full(c.shape[1],50.)
 for t,r in enumerate(rsv):
  ok=np.isfinite(r)
  K=np.where(ok,(2*K+r)/3,K);D=np.where(ok,(2*D+K)/3,D)
  j[t]=np.where(ok,3*K-2*D,np.nan)
 u['J']=j
 hh=roll(h,60,'max')
 pos=rnd((c-l)/np.maximum(h-l,1e-8))
 u['pos']=pos
 u['s1']=((rnd(h/roll(h,20,'max'))>=.95)|(rnd(c/hh)>=.85)|(rnd(p/hh)>=.85))&(vr>=2)&((ret<=-.04)|((h>l)&(rnd(div(h-np.maximum(c,o),h-l))>=.35)&(pos<=.50)))
 for k in (10,30):u['s'+str(k)]=roll(u['s1'],k,'sum')
 u['adv5']=rnd(c/roll(lag(c),5,'min')-1)
 u['true']=(vr>=1.8)&(c>o)&(pos>=.50)&((ret>=.06)|((ret>=.03)&(u['adv5']>=.12)))
 u['first']=u['true']&~np.vstack([np.zeros(c.shape[1],bool),u['true'][:-1]])
 keys=u['keys'].astype(str)
 pct=np.where(np.char.endswith(keys,'.BJ'),.3,np.where(np.char.startswith(keys,'68')|np.char.startswith(keys,'30'),.2,.1))
 up=np.where(u['up']>u['prev'],u['up'],np.floor(np.round(u['prev']*(1+pct),6)*100+.5)/100)
 u['locked']=(u['o']>=up-1e-6)&(u['h']==u['l'])
 u['reopen']=(u['o']>=up-1e-6)&~u['locked']
 u['guard']=u['pool']&(u['c']<up-1e-6)&(ret<.07)&(lag(j)<80)
 u['ranks']=np.zeros_like(c,dtype='int16')
 for t in range(start,n):
  ii=np.flatnonzero(u['pool'][t]); ids=ii[np.argsort(-ret[t,ii],kind='stable')[:200]]
  u['ranks'][t,ids]=np.arange(1,201)
 assert (u['ranks']>0).sum()==46600
def locate(u):
 c,o,h,l,p,v=[u[k] for k in ['C','O','H','L','P','vol']]
 cascade=(c<lag(c))&(lag(c)<lag(c,2))&(lag(c,2)<lag(c,3))&(v<lag(v))&(lag(v)<lag(v,2))
 v5=roll(v,5); ma=roll(c,5); res=[]
 for t in range(start,n):
  wave=u['first'][t-20:t-1][::-1]
  ids=np.flatnonzero(wave.any(0)&u['guard'][t])
  k=t-2-wave[:,ids].argmax(0)
  ix=t-np.arange(20)[:,None]; keep=ix>k
  low=np.min(np.where(keep,c[ix,ids],np.inf),axis=0)
  base=l[k,ids]; bottom=np.min(np.where(keep,l[ix,ids],np.inf),axis=0)
  broken=rnd(bottom/base)<1
  rel=rnd(v[t,ids]/v[k,ids]); ret=rnd(u['ret'][t,ids]); ct=c[t,ids]; ot=o[t,ids]
  dev=rnd(ct/u['Y'][t,ids]-1)
  a1=(rel<.65)&(v[t,ids]<v5[t,ids])&(abs(ret)<=.03)
  above=(dev>=0)&(dev<=.15)&(t-k<=10)&(rnd(low/base)>=1)&(rnd(low/c[k,ids])<1)&~cascade[t,ids]
  a2=(rel>=.65)&(rel<=1.25)&(ret>=0)&(ret<=.03)&(ct>=ot)
  sb=(t-k<=15)&broken&(rnd(low/base)>=.85)&(ct>ot)&(ret>=.005)&(ret<=.065)&(u['pos'][t,ids]>=.55)&(v[t,ids]>=.8*v[t-1,ids])&(rel<=1.60)&((rnd(ct/base)>=1)|(ct>np.maximum(h[t-1,ids],ma[t,ids])))
  for arm,mask in zip(arms,[above&a2,above&a1,sb,(dev<0)&a1&np.isfinite(low)]):
   q=ids[mask]; b=k[mask]; scale=c[t,q]/u['c'][t,q]
   def at(name):return u[name][t,q]
   res.append(pd.DataFrame(dict(arm=arm,i=t,j=q,day=dates[t],code=u['keys'][q],name=at('name'),k=b,impulse_day=dates[b],gap=t-b,anchor_ret=u['ret'][b,q],anchor_vr=u['vr'][b,q],anchor_adv5=u['adv5'][b,q],anchor_pos=u['pos'][b,q],anchor_low=base[mask]/scale,anchor_close=c[b,q]/scale,pull_low=bottom[mask]/scale,pull_close=low[mask]/scale,broken=broken[mask],vol_ratio=rel[mask],ret=ret[mask],close_pos=at('pos'),J_prev=u['J'][t-1,q],W=at('W')/scale,Y=at('Y')/scale,ATR=at('atr')/scale,dev=dev[mask],mv=at('mv'),estimated=at('est'),s10=at('s10'),s30=at('s30'),rank=at('ranks'),industry=u['industry'][q] if dates[t]>='20261102' else '',**{m:at(m) for m in ['o','h','l','c','prev','vol']})))
 return pd.concat(res,ignore_index=True)
def dedup(z):
 z=z.sort_values(['i','code','arm']).copy()
 du=z.duplicated(['arm','code','k'])
 z['reason']=np.where(du,'CLUSTER_DUP','FIRST')
 last={}
 for row in z.loc[~du,['arm','code','i','k']].itertuples():
  key=(row.arm,row.code)
  if row.k<=last.get(key,-1):z.at[row.Index,'reason']='ANCHOR_NOT_AFTER_TRIGGER'
  else:last[key]=row.i
 return z
def resonance(z,den):
 z=z.copy()
 z['peer']=z.groupby(['arm','i','industry']).code.transform('size').where(z.industry!='',0)
 z['density']=np.nan;z['prior20']=np.nan
 for arm,g in z.groupby('arm'):
  d=g.i.value_counts().reindex(range(start,n),fill_value=0)/den[start:]
  z.loc[g.index,'density']=g.i.map(d)
  z.loc[g.index,'prior20']=g.i.map(d.shift().rolling(20).median())
 z['B2']=(z.peer>=2)|(z.density>z.prior20)
 return z
def freeze_signals(u):
 tech(u)
 f=[]
 def step(track,stage,num):
  f.append(dict(track=track,stage=stage,n=num,daily=num/233))
 p=A/'evidence/B_seal.parquet';assert digest(p)==ref['seal']
 base=pd.read_parquet(p,columns=['i','j','k','code','day'])
 i,j,k=[base[x].to_numpy() for x in ('i','j','k')]
 assert len(i)==48662 and (u['keys'][j]==base.code).all() and (dates[i]==base.day).all()
 step('R01','BASE',len(i))
 sel=u['true'][k,j]
 for label,cond in [('TRUE',True),('S1_30',u['s30'][i,j]==0),('CAP_MAIN',u['mv'][i,j]>=35),('NO_CHASE',u['guard'][i,j])]:
  sel&=cond;step('R01',label,int(sel.sum()))
 raw=locate(u)
 raw['in_bridge']=pd.MultiIndex.from_frame(raw[['i','j','k']]).isin(pd.MultiIndex.from_frame(base.loc[sel,['i','j','k']]))
 step('R01','SAME_ANCHOR_STRUCTURE',int(raw.in_bridge.sum()))
 step('R01','BRIDGE_FIRST',int((dedup(raw[raw.in_bridge]).reason=='FIRST').sum()))
 step('R02','TRUE_NEW_STRUCTURE_NO_CHASE',len(raw))
 step('R02','S1_30',int((raw.s30==0).sum()))
 step('R02','MISSING_CAP_AFTER_S1',int(((raw.s30==0)&raw.mv.isna()).sum()))
 mv=raw.mv; tests={'MAIN':(mv>=35,30),'CORE':(mv.between(35,300),30),'GE40':(mv>=40,30),'MICRO':(mv<35,30),'S10':(mv>=35,10)}
 result=[]
 for tag,(cap,w) in tests.items():
  z=dedup(raw[cap&(raw['s'+str(w)]==0)])
  step(tag,'CAP_BEFORE_DEDUP',len(z))
  for reason in ['CLUSTER_DUP','ANCHOR_NOT_AFTER_TRIGGER','FIRST']:step(tag,reason,int((z.reason==reason).sum()))
  if tag=='MAIN':
   raw['decision']=z.reason.reindex(raw.index).fillna('S1_OR_CAP')
   raw.to_parquet('01_raw_triggers.parquet',index=False,compression='zstd')
  d=resonance(z[z.reason=='FIRST'],u['pool'].sum(1))
  d['variant']=tag; result.append(d)
  assert not d.duplicated(['arm','code','k']).any() and (d.k>d.groupby(['arm','code']).i.shift().fillna(-1)).all()
  for arm,g in d.groupby('arm'):
   step(tag,arm+'_B1',len(g));step(tag,arm+'_B2',int(g.B2.sum()))
 pd.DataFrame(f).to_csv('01_funnel_dedup.csv',index=False)
 x=pd.concat(result,ignore_index=True)
 assert x.i.min()>=start and not (u['ranks'][:start]>0).any()
 x.to_parquet('evidence/seal.parquet',compression='zstd',index=False)
 Path('evidence/signal_lock.json').write_text(json.dumps(dict(sha=digest('evidence/seal.parquet'),freeze=digest('FREEZE.md'),raw=len(raw),events=len(x),labels=0)))
 print(pd.DataFrame(f)[:17].to_string(index=False),flush=True)
 return x
