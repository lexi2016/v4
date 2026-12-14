"""DESIGN_2 mechanism-only checks, with no portfolio or parameter search."""
import os,json,sys
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from verify_dev import m,ledger,home,roots,manifest,read,save,op,q,resources

def physical(f,cols):
    sink=pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pandas(f[cols],preserve_index=False),sink,compression=None)
    return pq.read_table(pa.BufferReader(sink.getvalue()),columns=cols,use_threads=False).to_pandas()

def calculate(raw,pit):
    f=m.causal_prices(raw)
    assert list(f.date)==list(pit.trade_date.str.replace(r'(....)(..)(..)','\\1-\\2-\\3',regex=True))
    pieces=[]
    for s in op.split_suspension_segments(f)[0]:
        p=op.compute_base_primitives(s)
        z=q.personal(s,p)
        z['p1']=m.P1_DUAL_CLOCK_HYSTERESIS(z.old.to_numpy(),p,q.reference_red(p))
        z['date']=s['dates']
        for k in ('wl','yl','atr20','ret','vr20','oa','ha','la','ca','raw_v','prev_l','bbi','vr1','kdj_j','kdj_k','kdj_d'):
            z[k]=p[k]
        z['tr']=p['tr'].to_numpy()
        cfg=q.config([0,0,0])
        e=op.compute_s1_detector(s,p,cfg.exit)
        e['didi']=op.compute_didi_detector(p,cfg.exit)
        e['wl_dead_cross_yl']=p['wl']<p['yl']
        e['fangmaifei_score']=op.compute_fangmaifei_v14(p)
        for k in ('s1_any','didi','wl_dead_cross_yl','fangmaifei_score','s3_stair','s1_akill','s1_big_yin','s1_windmill'):
            z[k]=e[k]
        z['safe'],z['damage']=m.s1_signals(p,e)
        z['event']=z.s1_any&~z.didi&~z.wl_dead_cross_yl&(z.fangmaifei_score>=4)
        z['ref']=s['ref_prev_close'];z['ro']=s['raw_open'];z['lim']=s['lim']/100
        pieces.append(z)
    out=pd.concat(pieces,ignore_index=True)
    out['pit_status']=pit.pit_cert_status.to_numpy()
    out['mv']=pit.pit_circ_mv.to_numpy()
    out['turnover']=pit.pit_turnover_rate.to_numpy()
    return out

def prefix(raw,pit,x):
    n=len(raw)
    gaps=np.flatnonzero(pd.to_datetime(raw.date).diff().dt.days.gt(30))
    cuts={j for k in gaps for j in (int(k),int(k+1))}|{168,169}
    cuts.update(map(int,np.linspace(185,n-1,15-len(cuts),dtype=int)))
    assert len(cuts)==15
    results=[]
    for k in sorted(cuts):
        y=calculate(physical(raw.iloc[:k],m.PRICE_COLUMNS),physical(pit.iloc[:k],m.PIT_COLUMNS))
        pd.testing.assert_frame_equal(y,x.iloc[:k],check_exact=True)
        results.append(dict(k=k,end=y.date.iloc[-1],max_abs_err=0.))
    return results

def blocked(x,i):
    return ledger.is_limit_down_sell_blocked(False,x.ro[i],x.ref[i],x.lim[i])

def evaluate(x,i,hist):
    stop=i+20
    assert stop<len(x)
    base=x.ca[i]
    path=x.ca.iloc[i:stop+1].to_numpy()
    dd=float(min(path/np.maximum.accumulate(path)-1))
    assert abs(dd-hist['mdd'])<1e-8 and abs(path[-1]/base-1-hist['T20'])<1e-8
    assert hist['score']==x.fangmaifei_score[i] and hist['status']==x.pit_status[i]
    def due(j):
        return next((t for t in range(j+1,stop+1) if not blocked(x,t)),None)
    def date(j):
        return x.date[j] if j is not None else None
    def value(j):
        return x.oa[j]/base-1 if j is not None else x.ca[stop]/base-1
    first=due(i)
    invalid=x.damage|(x.s1_any&~x.safe)
    defensive=next((j for j in range(i+1,stop+1) if invalid[j]),None) if x.safe[i] else i
    white=next((j for j in range(i+1,stop+1) if x.ca[j]<x.wl[j]),None)
    signal=white if x.safe[i] else i
    if defensive is not None and (first is None or defensive<first):
        signal=defensive
    half=bool(x.safe[i] and first is not None and (signal is None or signal>=first))
    last=due(signal) if half and signal is not None else (None if half else first)
    old=value(first)
    new=.5*(old+value(last)) if half else old
    points=[x.ret[i]>0,x.ca[i]>=x.bbi[i],not(x.ca[i]<x.oa[i] and x.vr1[i]>=1.2),
            x.wl[i]>=x.wl[i-1],not(x.kdj_j[i]<x.kdj_k[i] and x.kdj_j[i]<x.kdj_d[i])]
    assert sum(points)==hist['score']
    answer=dict(code=hist['code'],date=date(i),score=hist['score'],parts=hist['components'],points=list(map(int,points)),
        route=hist['route'],actual_old_intent=hist['intent'],old_full_open=date(first),first_return=old,
        s1_close=base,white=x.wl[i],yellow=x.yl[i],prior_low=x.prev_l[i],vr20=x.vr20[i],
        new_action='HALF' if half else 'FULL',exit_signal=date(signal),last_fill=date(last),
        white_break=date(white),defensive_signal=date(defensive),
        defensive_gross=.5*(old+value(due(defensive) if defensive is not None else None)) if half else old,
        tail_open=last is None,T20=x.ca[stop]/base-1,mdd=dd,runner_or_mark=value(last),
        new_gross=new,delta_vs_full=new-old,original_intent_mark_proxy=old if hist['intent']=='FULL_EXIT'
            else .5*(old+x.ca[stop]/base-1),end=date(stop))
    return answer

def design(canary):
    w=Path(os.environ['W24'])
    frozen=read(w/'W24_WORST5_SHA256_MANIFEST.json','e39929efb2f84a49ea25f44df61363528670b1d67e151237bc8f53c8aa35698d')
    hist=read(w/'evidence/events.json','2f66a65b6e2977a7e6e82d18973c8575800aee8a056c27c69d6ae735bc5aa1e2')['rows']
    index={(r['code'],r['date']):r for r in hist}
    assert len(index)==frozen['events']==22
    name='DESIGN2_STRICT_PIT_SHARE_MV_TURNOVER_20261214.parquet'
    allpit=m.pinned_table(home/'inputs'/name,manifest['inputs'][name]['sha256'],m.PIT_COLUMNS)
    assert allpit.certification_scope.eq('ANN_DATE_PROXY_ONLY').all() and allpit.strict_source_pit_status.eq('CANNOT_CONFIRM').all()
    assert set(allpit.ts_code)=={'000547.SZ','002865.SZ'} and len(allpit)==5523
    result={};rows=[];plots={}
    for n,meta in manifest['inputs'].items():
        if not n.startswith(('htfz_','junda_')):continue
        df=m.pinned_table(roots['D2']/n,meta['sha256'],m.PRICE_COLUMNS)
        raw=df[~df.is_halt].sort_values('date').reset_index(drop=True)
        code=raw.ts_code[0]
        assert set(raw.ts_code)=={code} and code in ('000547.SZ','002865.SZ')
        pit=allpit[allpit.ts_code==code].sort_values('trade_date').reset_index(drop=True)
        if canary:
            a=calculate(raw.iloc[:169],pit.iloc[:169])
            b=calculate(physical(raw.iloc[:168],m.PRICE_COLUMNS),physical(pit.iloc[:168],m.PIT_COLUMNS))
            pd.testing.assert_frame_equal(a.iloc[:168],b,check_exact=True)
            print(code,'168/169 exact')
            continue
        x=calculate(raw,pit)
        crash=x[x.date.between('2026-05-26','2026-09-30')]
        assert len(crash)==90 and crash.ready.all()
        result[code]=dict(n=len(x),old_yellow=int((crash.old==0).sum()),yellow=int((crash.p1==0).sum()),
            crash_hist=crash.p1.value_counts().to_dict(),bars=len(crash),fields=list(x.columns),cuts=prefix(raw,pit,x))
        print(code,result[code]['crash_hist'],flush=True)
        for i in np.flatnonzero(x.event):
            rec=evaluate(x,i,index[code,x.date[i]])
            rows.append(rec)
            if rec['date'] in ('2015-06-05','2025-11-21','2022-02-24'):
                cols='date oa ha la ca raw_v wl yl safe damage'.split()
                plots[rec['date']]=x[cols].iloc[i-30:i+21].to_dict('records')
    if not canary:
        assert {(r['code'],r['date']) for r in rows}==set(index) and len(rows)==22 and len(plots)==3
        save('design',dict(checks=result,events=rows,resources=resources()))
        save('s1plots',plots)
        print([(r['date'],r['new_action'],r['last_fill'],round(r['new_gross'],4)) for r in rows if r['date'] in plots])
if __name__=='__main__':
    assert sys.argv[1:] in (['canary'],['design'])
    design(sys.argv[1]=='canary')
