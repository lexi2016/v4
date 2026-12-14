"""Read only the two 000547 members bound by the V4 logical selector."""
import os, json, struct, mmap, hashlib
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

CODE='000547.SZ'
END=20261214
GEN='4f06ef0f8a127b67feec08070bc7730d9dd0647376eaf732619d5ec32b377f1e'
sha=lambda b: hashlib.sha256(b).hexdigest()
read=lambda p: json.loads(Path(p).read_bytes())
def checked(p,h):
    raw=Path(p).read_bytes()
    assert sha(raw)==h
    return raw

def only_item(path):
    # Use symbol-specific JSON offsets, never deserialize a cross-sectional factor array.
    with Path(path).open('rb') as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as m:
        key=b'"000547.SZ": '
        start=m.rfind(key)
        assert start>0
        end=m.find(b'\n    }',start)
        assert 0<end-start<50000
        return json.loads(m[start+len(key):end+6])

def inputs():
    root=Path(os.environ['D'])
    hist=Path(os.environ['H'])/'03_ISOLATED_STAGING'
    ptr=read(root/'data_layer_interface_current/CURRENT_SELECTOR_READY_PANEL.json')
    assert ptr['generation_id']==GEN and str(ptr['selector_max_trade_date'])==str(END)
    manifest=json.loads(checked(ptr['source_manifest_path'],ptr['source_manifest_sha256']))
    assert GEN==manifest['generation_id'] and CODE in manifest['daily_symbol_coverage']['accepted_target_codes']
    assert manifest['candidate_sha256']['selector']==ptr['selector_sha256']
    basis=manifest['market_basis']['A']
    assert basis['price_basis']=='QFQ_ASOF' and int(basis['asof_date'])==END
    delta=read(next((Path(manifest['run_dir'])/'delta_checkpoints').glob(CODE+'.*.json')))
    assert delta['classification']=='APPEND' and delta['has_target']['selector'] and delta['full_prefix_current']
    with Path(ptr['selector_path']).open('rb') as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as m:
        off=m.rfind(b'"000547.SZ":{')
        assert off>0
        lineage=json.loads(m[off+12:m.find(b'}',off)+1])
    assert set(lineage)=={'native','archive'}
    snap=manifest['adjustment_snapshot']
    assert Path(snap['path']).stem==snap['sha256']
    item=only_item(snap['path'])
    assert item['event_coverage_complete'] and item['raw_resolution']=='ARCHIVE_PRIMARY_NATIVE_MISSING_AND_TAIL_V2'
    assert item['history_end_date'] in (20261211,'20261211',END,str(END))
    cache=root/'runtime/cache/data_layer_daily_formula_increment_update_v1'
    arc=next(Path(v['path']) for v in item['raw_files'] if v['source_role']=='archive')
    native=cache/'native_daily_history'/(CODE+'.'+lineage['native']+'.day')
    records={}
    overlap=price_conflicts=volume_conflicts=0
    for role,path in [('archive',arc),('native',native)]:
        assert path.name.startswith(CODE+'.') and not path.is_symlink()
        last=0
        for day,o,h,l,c,amt,v,_ in struct.iter_unpack('<5If2I',checked(path,lineage[role])):
            assert last<day<=END and min(o,l,c,v)>0 and l<=min(o,c)<=max(o,c)<=h
            last=day
            row=[o/100,h/100,l/100,c/100,v,amt]
            if day in records:
                overlap+=1
                price_conflicts+=int(records[day][:4]!=row[:4])
                volume_conflicts+=int(records[day][4]!=row[4])
            records.setdefault(day,row)
    df=pd.DataFrame.from_dict(records,orient='index',columns=['o','h','l','c','v','m']).sort_index()
    assert df.index[-1]==END and len(df)==delta['logical_rows']['selector']
    inp=read(hist/'HTFZ_SINGLE_KEYK_V1_20261213/inputs.json')
    bound=lambda k:checked(inp[k]['path'],inp[k]['sha256'])
    cal=json.loads(bound('calendar'))['SSE_calendar_reference']['date_keys']
    closed=set(map(int,json.loads(bound('closures'))['known_non_trading_dates']))
    days=[int(d) for d in cal if df.index[0]<=int(d)<=20251231]
    days+= [int(d) for d in pd.bdate_range('20260101',str(END)).strftime('%Y%m%d') if int(d) not in closed]
    assert days==sorted(set(days)) and set(df.index)<=set(days)
    df['i']=pd.Index(days).get_indexer(df.index)
    df['st']='未核'
    assert Path(inp['is']['path']).name.startswith('000547_')
    bound('is')
    prior=pq.read_table(inp['is']['path'],columns=['ts_code','date','is_st','is_halt','raw_close']).to_pandas()
    assert set(prior.ts_code)=={CODE}
    prior.index=prior.date.str.replace('-','').astype(int)
    mask=df.index.intersection(prior.index)
    df.loc[mask,'st']=np.where(prior.loc[mask].is_st,'ST','非ST')
    audit={'generation':GEN,'A':basis,'manifest':ptr['source_manifest_sha256'],'raw':lineage,'adjustments':snap['sha256'],'calendar':inp['calendar']['sha256'],'date_count':len(days),'bars':len(df),'legacy_price_parity':int(np.isclose(prior.loc[mask].raw_close,df.loc[mask].c).sum()),'legacy_matched':len(mask)}
    audit.update(start=int(df.index[0]),end=int(df.index[-1]),snapshot_coverage=item['history_end_date'],
                 action_dates=[int(a['ex_date']) for a in item['events']],overlap=overlap,
                 ohlc_disagree=price_conflicts,volume_disagree=volume_conflicts,append=delta['classification'])
    assert audit['legacy_price_parity']==audit['legacy_matched']==3404
    # A2 status comes only from the exact identifier in existing outputs.
    for pattern in ['HTFZ_033*/formal.out','HTFZ_036*/formal.out','HTFZ_037*/formal.out']:
        with next(hist.glob(pattern)).open('rb') as f, mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as mm:
            assert mm.find(b'"000547.SZ"')==-1, 'prior A2 match requires individual verification'
    return df,item['events'],days,audit

def adjust(df,events):
    x=df.copy()
    x['a']=1.;x['b']=0.;x['action']=False
    x['v_adj']=x.v.astype(float)
    for e in sorted(events,key=lambda v:int(v['ex_date'])):
        d=int(e['ex_date'])
        if d>x.index[-1]:continue
        m=x.index<d
        x.loc[m,'a']*=e['a']
        x.loc[m,'b']=x.loc[m,'b']*e['a']+e['b']
        x.loc[m,'v_adj']*=e['volume_a']
        if m.any():x.loc[x.index[m.sum()],'action']=True
    for k in 'ohlc':x['q'+k]=x[k]*x.a+x.b
    # Invert the common future affine map at each decision; historical screens use that day's scale.
    x['W']=x.qc.ewm(span=10,adjust=False).mean().ewm(span=10,adjust=False).mean()
    x['Y']=sum(x.qc.rolling(n).mean() for n in (14,28,57,114))/4
    x['y']=(x.Y-x.b)/x.a
    x['r60']=100*(x.c*x.a/(x.qc.shift(60)-x.b)-1)
    x['prev']=(x.qc.shift()-x.b)/x.a
    x.loc[~x.action,'prev']=x.c.shift()
    x['day']=x.index.astype(str)
    x['code']=CODE
    assert (x.ql>0).all()
    return x.reset_index(drop=True)
