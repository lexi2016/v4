"""HTFZ 043. Freeze candidate/denominator keys before the separate return join."""
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from archetype_data import (END, GEN, INDEX, KEY, LOCK, OHL, START, Z, bind, digest, history,
                            raw_witness, save)
from archetypes import TAGS, features, tag
from patterns import match, reference


def unit(x):
    y=np.log(x.reshape(len(x),-1))
    y-=y.mean(axis=1,keepdims=True)
    norm=np.linalg.norm(y,axis=1,keepdims=True)
    return y/np.where(norm>1.e-10,norm,np.nan)


def scan(days,raw,names,refs):
    codes=sorted(raw.ts_code.unique())
    def pivot(c,table=raw):
        return table.pivot(index='trade_date',columns='ts_code',values=c).reindex(index=days,columns=codes)
    c=pivot('close')
    contiguous=(pivot('pre_close')-c.shift()).abs().le(1e-5).rolling(19).sum().eq(19)
    complete=c.rolling(20).count().eq(20)
    avg=pivot('amount').rolling(20).mean()
    scaled=c*pivot('adj_factor')
    # 114 observed sessions are needed to compute the existing positive yellow line.
    yellow_ok=scaled.gt(0).cumsum().ge(114) & scaled.gt(0)
    mats=np.stack([pivot(k).to_numpy() for k in OHL+['vol']],axis=-1)
    target=np.stack(list(refs.values()))
    rp,rv=unit(target[:,:,:4]).T,unit(target[:,:,4]).T
    picks=[]; universe={}; checks=[]
    for i,d in enumerate(days):
        if d<START:
            continue
        n=names[names.trade_date==d].set_index('ts_code').reindex(codes)
        name=n.name.fillna('')
        status=n.trade_status.eq(1).fillna(False)
        known=c.loc[d].notna()
        live=status & name.ne('') & ~name.str.upper().str.contains('ST|退') & yellow_ok.loc[d]
        valid=complete.loc[d]&contiguous.loc[d]&live&avg.loc[d].ge(5e7)
        ix=np.flatnonzero(valid.to_numpy(dtype=bool))
        syms=np.array(codes)[ix]
        universe[d]=syms.tolist()
        if len(ix)==0:
            checks.append([d,int(known.sum()),int((known&name.eq('')).sum()),0,0,0,0])
            continue
        a=mats[i-19:i+1,ix,:].transpose(1,0,2)
        p=unit(a[:,:,:4])@rp
        v=unit(a[:,:,4])@rv
        found=np.flatnonzero(((p>=.8)&(v>=.5)).any(axis=1))
        for j in found:
            level,pc,vc,anchor=match(a[j],refs)
            assert level==2 and anchor<d
            code=syms[j]
            picks.append(dict(trade_date=d,ts_code=code,name=name.loc[code],
                              template=anchor,price_corr=pc,vol_corr=vc))
        checks.append([d,int(known.sum()),int((known & name.eq('')).sum()),
                       int((known&n.trade_status.isna()).sum()),len(ix),len(found),
                       int((valid&n.st_flag.eq(1)).sum())])
    return picks,universe,checks


def label(raw,picks):
    out=[]
    requested=pd.DataFrame(picks)
    by_code=raw[raw.ts_code.isin(requested.ts_code)].sort_values(['ts_code','trade_date']).groupby('ts_code')
    for code,rows in requested.groupby('ts_code'):
        bars=features(by_code.get_group(code).reset_index(drop=True))
        index=dict(zip(bars.trade_date,range(len(bars))))
        for event in rows.to_dict('records'):
            out.append(event | tag(bars,index[event['trade_date']]))
    return pd.DataFrame(out).sort_values(KEY).reset_index(drop=True)


def run(small):
    r,study=bind()
    days,raw,names=history(r,study,small)
    refs=reference()
    assert max(refs)<START
    picks,pool,checks=scan(days,raw,names,refs)
    print('projected',len(days),len(raw),'universe',sum(map(len,pool.values())),'C',len(picks),flush=True)
    if small:
        assert len(raw)>0 and len(days)>115
        for _,f in raw.groupby('ts_code'):
            temp=features(f.sort_values('trade_date').reset_index(drop=True))
            assert tag(temp,len(temp)-1)['group'] in TAGS
        return
    assert sorted(pool)==study[:30] and min(map(len,pool.values()))>0
    res=label(raw,picks)
    assert len(res)==len(picks) and not res.duplicated(KEY).any()
    assert set(res.trade_date)==set(study[:30])
    testdays=study[0],study[14],study[29]
    for d in testdays:
        short=raw[raw.trade_date<=d]
        subset,up,_=scan(days[:days.index(d)+1],short,names[names.trade_date<=d],refs)
        assert up[d]==pool[d]
        cpu=label(short,[a for a in subset if a['trade_date']==d])
        expected=res[res.trade_date==d].reset_index(drop=True)
        pd.testing.assert_frame_equal(cpu.reindex(columns=res.columns),expected,
                                      check_exact=True,check_dtype=False)
    witness=raw_witness(raw)
    print('witness',witness,flush=True)
    print(res.group.value_counts().to_dict(),res.raw_tags.value_counts().to_dict(),flush=True)
    res.to_csv(Z/'sealed.csv',index=False,mode='x',encoding='utf-8-sig')
    save(Z/'pool.json',pool)
    save(Z/'screen.json',dict(lock=LOCK,reader=INDEX,generation=GEN,signals=digest(Z/'sealed.csv'),
        pool=digest(Z/'pool.json'),refs=sorted(refs),witness=witness,prefix=testdays,
        inputs={p:digest(p) for p in ['archetypes.py','archetype_screen.py','archetype_data.py',
                    'binding.py','patterns.py','second_inputs.py']},
        audit_cols='date raw missing_name missing_status eligible C risk_flag_in_eligible',audit=checks))


if __name__=='__main__':
    assert sys.argv[1:] in (['--canary'],['--seal'])
    run(sys.argv[1]=='--canary')
