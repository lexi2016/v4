"""Future observations are attached only after all signal arrays are frozen."""
import numpy as np
import pandas as pd
from inputs import require
from fixed import can_sell


def future(m,sl,i):
    n=len(m.cal)
    j=i+1
    if j>=n:
        return dict(execution='tail')
    if sl.is_halt[j] or sl.is_delisted[j] or m.ledger.is_limit_up_open_pure_causal(
            sl.raw_open[j],sl.ref_prev_close[j],sl.lim[j]):
        return dict(execution='blocked')
    buy=sl.open_adj[j]
    result=dict(execution='filled',entry=m.cal[j],entry_px=buy)
    for h in (2,5,20):
        k=j+h
        while k<n and not can_sell(m.ledger,sl,k):
            k+=1
        if k<n:
            result['net'+str(h)]=sl.open_adj[k]*.997/(buy*1.003)-1
            result['sell'+str(h)]=m.cal[k]
            result['defer'+str(h)]=k-j-h
    if j+5<=n:
        a=sl.close_adj[j:j+5]
        result['broken5']=float(np.nanmin(a)<sl.low_adj[i])
        result['observed5']=np.isfinite(a).sum()
    return result


def build_events(m,items,sets,shift):
    evidence=[]
    outcomes=[]
    for code,item in items.items():
        d=item.frame
        indices=np.flatnonzero(item.raw | item.w25.entry_signal | item.b1.entry_signal |
                                d.weak.eq(True).to_numpy() | d.relapse.eq(True).to_numpy() |
                                d.shock.eq(True).to_numpy() | d.damage.eq(True).to_numpy())
        f=d.iloc[indices].copy()
        # Calendar reindex can promote bool to object even after dropping suspended dates.
        require(not f.kind.isna().any(),'unexpected halt in candidate ledger')
        for k in item.hist.select_dtypes(include='bool').columns:
            f[k]=f[k].astype(bool)
        f.insert(0,'code',code)
        f['shift']=shift[code][indices]
        for name,group in sets.items():
            f[name]=group[code].entry_signal[indices]
        f['legacy_type']=item.w25.entry_type[indices]
        f['strict_j']=f.kdj_j.le(-10)
        f['new_leg']=f.shock & f.pressure.eq('') & ~f.weak & f.key_loc
        f['weak_leg']=f.weak & f.ca.gt(f.oa)
        f['decision']=np.select([f.unified,f.kind.eq('NONE'),f.hard.ne('')],['accepted','context',f.hard],
                                default='volume_or_distance')
        evidence.append(f.reset_index())
        for i in indices:
            outcomes.append(dict(code=code,date=m.cal[i],**future(m,item.native,i)))
    x=pd.concat(evidence,ignore_index=True)
    y=pd.DataFrame(outcomes)
    require(len(x)==len(y) and not x.duplicated(['code','date']).any(),'event overlap')
    return x,y


def diagnostics(x,y):
    f=x.merge(y,on=['code','date'],validate='one_to_one')
    # Three questions are explicitly scored against other candidate events, not random dates.
    pulls=f.raw_b1|f.brick
    safe=pulls & f.supported & f.pressure.eq('') & ~f.damage & (
        (f.raw_b1 & f.dry) | (f.brick & f.test))
    supply=pulls & (f.damage | f.pressure.ne('') | f.invalid.eq('below_impulse'))
    keys=f.key
    strong=keys & f.key_loc & f.pressure.eq('') & ~f.damage & ((f.ca-f.oa)>=.5*f.atr20)
    samples={'wash':(safe,supply),'start':(f.new_leg,f.weak_leg),'key':(strong,keys&~strong),
             'selection':(f.All_Unified,f.Raw & ~f.All_Unified),
             'gold19':(f.brick&f.All_Unified,f.brick&~f.All_Unified)}
    groups=[]
    for label,(a,b) in samples.items():
        require(not (a&b).any(),'ambiguous direction')
        for side,mask in [('positive',a),('negative',b)]:
            for year in ['all','2014','2015','2016']:
                z=f[mask & (True if year=='all' else f.date.str.startswith(year))]
                z5=z[z.net5.notna()]
                agg=z5.groupby('code').net5.mean()
                day=z5.groupby('date').net5.mean()
                groups.append(dict(question=label,side=side,year=year,n=len(z),filled=z.execution.eq('filled').sum(),
                  n5=len(z5),n20=z.net20.count(),n_codes=len(agg),n_days=len(day),mean5=z5.net5.mean(),
                  median5=z5.net5.median(),win5=z5.net5.gt(0).mean(),break5=z5.broken5.mean(),
                  mean20=z.net20.mean(),stock_equal5=agg.mean(),day_equal5=day.mean()))
    return pd.DataFrame(groups)
