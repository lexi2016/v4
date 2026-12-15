from pathlib import Path
import json, os, sys, hashlib, collections
import pandas as pd, numpy as np
P='QGQM_171_'
T=Path(os.environ['ROOT171'])
path=Path(os.environ['INTERFACE'])
sys.path.insert(0,os.environ['READER'])
from ops import research_panel_logical as rp
def digest(f):return hashlib.sha256(Path(f).read_bytes()).hexdigest()
def anchor():
    m=json.loads((path/'CURRENT_SELECTOR_READY_PANEL.json').read_bytes())
    p=(path/'CURRENT_SELECTOR_READY_PANEL.txt').read_text().strip()
    assert m['selector_path']==p and digest(p)==m['selector_sha256']=='84060020ec8a64329c64673c2a405a23b1c1a172d6f0b2d24aa194c914fde13a'
    assert digest(m['source_manifest_path'])==m['source_manifest_sha256']
    a=rp.parquet.ParquetFile(p)
    return a,m
import pyarrow as pa
import pyarrow.compute as pc
native='B1 B2 B3 primary_buy_signal zge_white_line zge_yellow_line'.split()
def fence(a):
    b=next(a.path.parent.parent.glob('selector_ready_current_to_20261113*/*.parquet'))
    assert digest(b)=='413023beec33094b1f2fdf09d8d725e99e5ab7b1633187de804708f393844f95'
    meta=json.loads(b.read_bytes().split(b'\n',1)[1])
    assert str(meta['projection']['asof_date'])=='20261113' and len(meta['blocks'])==5691
    assert all(x.get(k)==y.get(k) for x,y in zip(a.blocks,meta['blocks']) for k in ('symbols','key_rows','sha256','path'))
    return meta
def source(cols,stop='20261113',start='19901219'):
    a,m=anchor()
    meta=fence(a)
    assert stop<='20261113' and 'ts_code' in cols
    codes=[s for s in a.blocks[0]['key_rows'] if s.endswith(('.SZ','.SH')) and s not in meta['excluded_symbols']]
    add={s for b in meta['blocks'][1:] for s in b.get('symbols',[]) if s.endswith(('.SZ','.SH'))}
    allowed=pa.array(sorted((set(codes)|add)-set(meta['excluded_symbols'])))
    def one(i):
        with a._file(i) as f:
            k=f.schema_arrow.names.index('trade_date')
            stats=[f.metadata.row_group(j).column(k).statistics for j in range(f.num_row_groups)]
            assert all(x.has_min_max and x.max<='20261113' for x in stats)
            if all(x.min>stop for x in stats):return None
            b=a.blocks[i]
            groups=sorted({g for s in b['key_rows'] if s.endswith(('.SZ','.SH')) for g in b['key_rows'][s]})
            x=a._scope(a._align(f.read_row_groups(groups,columns=cols,use_threads=False),cols),b)
            x=x.filter(pc.and_(pc.is_in(x['ts_code'],value_set=allowed),pc.less_equal(x['trade_date'],stop)))
            x=x.filter(pc.greater_equal(x["trade_date"],start))
            return x.to_pandas(ignore_metadata=True)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool:
        parts=[q for q in pool.map(one,range(1,len(meta['blocks']))) if q is not None and len(q)]
    keys=['ts_code','trade_date']

    base=one(0)
    assert not base.duplicated(keys).any()
    if not parts:return base
    extra=pd.concat(parts,ignore_index=True).drop_duplicates(keys,keep='last')
    s=base.ts_code.isin(extra.ts_code.unique())
    if s.any():
        idx=base[s].set_index(keys).index.isin(extra.set_index(keys).index)
        base=base.drop(index=base.index[s][idx])
    out=pd.concat([base,extra],ignore_index=True)
    assert out.trade_date.max()<=stop and out.ts_code.str.endswith(('.SH','.SZ')).all()
    return out
def probe():
    a,m=anchor()
    v=source(['ts_code','market_type','trade_date','amount','volume','close','is_st_snapshot','J']+native)
    assert (v.market_type=='A_SHARE').all(),v.market_type.value_counts()
    assert len(set(v.trade_date[v.trade_date>'20261030']))==10
    v=v[v.trade_date<='20261030']
    v['unit']=v.amount/(v.close*v.volume).where((v.amount>0)&(v.close>0)&(v.volume>0))
    v['full']=v[native].notna().all(axis=1)
    v['armed']=(v.B1.eq(1)|v.B2.eq(1)|v.B3.eq(1))
    v['year']=v.trade_date.str[:4]
    out=v.groupby('year')[native+['is_st_snapshot','J']].count().join(v.groupby('year').agg(rows=('unit','size'),full=('full','sum'),armed=('armed','sum'),unit=('unit','median')))
    print(out.tail(10).to_string(),flush=True)
    out.to_csv(T/(P+'coverage.csv'))
    qual=v.full&(v.amount>=45e6)&v.is_st_snapshot.eq(0)
    record=dict(selector=m['selector_sha256'],generation=m['generation'],manifest=m['source_manifest_sha256'],reader=digest(rp.__file__),
          rows=len(v),all_median=v.unit.median(),qualified_median=v.unit[qual].median(),
          first={x:str(v.loc[v[x].notna(),'trade_date'].min()) for x in native},
          verified=5691,device_drift=sum(Path(x['path']).stat().st_dev!=x['stat']['device'] for x in a.blocks),
          max_decoded_date='20261113',exposed_in_oos=0,first_complete=str(v.trade_date[v.full].min()))
    print(record,flush=True)
    (T/(P+'preflight.json')).write_text(json.dumps(record,indent=2))

if __name__=='__main__':probe()
