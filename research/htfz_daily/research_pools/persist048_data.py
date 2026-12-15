"""Only neutral market archives and HTFZ inputs. Historical data are research vintages."""
import re, hashlib, io, json, struct, sys, zipfile
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from rank046 import Z,A,ROOT,checked,digest,read,save,frozen,INDEX
from archetype_data import daily,PATTERN,KEY,FIELDS

PLAN='c70310a31dba0008633c1ccfab3152277354c672d6d8237d73531ef904dd5000'
D,C=KEY
START,END,TAIL='20260701','20261030','20261130'
GAP=['20260716','20260806']
F=KEY+FIELDS
PK_MANIFEST='b3900c17d07b52c9e71868a907d424c485792ef026dd8ae2be46771e9639512b'
PK_SHA='31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868'
ADJ='0c26b6a74d4c75ea38e2565503c16bc4bfb74d8641a8de8cb150df9347833d98'
PINS={}
def bind():
    pa.set_cpu_count(2)
    pa.set_io_thread_count(2)
    checked('PERSIST048.md',PLAN)
    home=ROOT['ST'].parent
    checked(home/'evidence/read_pins.json',INDEX)
    checked(home/'src/reader.py','9768de7f793116ac712e88bbdd30e18eff875aee9decde989bb2d00fffca1899')
    sys.path.insert(0,str(home/'src'))
    import reader as r
    assert Path(r.__file__).resolve()==home/'src/reader.py'
    cfg=r.contract()
    days=[d for d in cfg['calendar'] if START<=d<=TAIL]
    assert len(days)==103 and days[81]==END and days[101]=='20261127'
    assert all(set(days)<=set(cfg['days'][k]) for k in ['st','trade','mv'])
    return r,days

def stats(r,end):
    return r.table(r.DATA/'status/2026.parquet',KEY+['st_flag','trade_status'],START,end,None)

def bridge_sh():
    folder=A/'V4_POOL_20Y_PROP_QFQ_20261207'
    path=folder/'PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet'
    m=json.loads(checked(folder/'PK20Y_PROP_QFQ_POOL_MANIFEST.json',PK_MANIFEST))['files'][path.name]
    assert m['bytes']==path.stat().st_size and m['sha256']==PK_SHA
    x=pq.read_table(path,columns=KEY+['raw_open','raw_high','raw_low','raw_close','volume','amount','qfq_relative_factor'],
        filters=[(D,'>=',pd.Timestamp('20260601').date()),(D,'<=',pd.Timestamp(GAP[1]).date())],use_threads=False).to_pandas()
    x.columns=KEY+'open high low close vol amount f'.split()
    x[D]=pd.to_datetime(x[D]).dt.strftime('%Y%m%d')
    x=x.sort_values([C,D])
    prev=x.groupby(C).close.shift()
    theoretical=(x.close*x.f).groupby(x[C]).shift()/x.f
    x['pre_close']=prev.where((prev-theoretical).abs()<=1e-6,np.floor(theoretical*100+.5000001)/100)
    return x[F]

def bridge_bj(r):
    snapshot=ROOT['P'].parent/'workspace/数据/runtime/cache/data_layer_daily_formula_increment_update_v1/adjustment_snapshots'/(ADJ+'.json')
    h=json.loads(checked(snapshot,ADJ))
    assert h['asof_date']==20261214
    mv=r.table(r.DATA/'market_value/2026.parquet',KEY+['board_id','total_mv','total_share'],*GAP,None)
    ids=mv.loc[mv.board_id==4,C].unique()
    extras='000016.SZ 002731.SZ 002898.SZ 301139.SZ 601059.SH 601198.SH 603213.SH 688059.SH 688121.SH'.split()
    rows=[]
    for code in list(ids)+extras:
        item=h['symbols'].get(code)
        if item:
            ref=item['raw_files'][-1]
            assert ref['source_role']=='native' and item['event_coverage_complete']
            raw=checked(ref['path'],ref['sha256'])
            first=item['raw_files'][0]
            if first['source_role']=='archive' and first['original_ref']['inventory_first_date']>='2026-01-01':
                raw=checked(first['path'],first['sha256'])
            events={t['ex_date']:t for t in item['events'] if 20260716<=t['ex_date']<=20260806}
        else:
            assert code in ['920023.BJ','920305.BJ']+extras
            z=h['quarantine_symbols'][code]
            ref=z.get('accepted_raw') or z['original_status']
            raw=Path(ref['path']).read_bytes()
            pin=ref.get('sha256') or ref['source_sha256_after']
            if hashlib.sha256(raw).hexdigest()!=pin:
                raw=raw[:-32]
            assert hashlib.sha256(raw).hexdigest()==pin
            events={}
        last=None
        for d,o,hi,lo,cl,amt,vol,_ in struct.iter_unpack('<5If2I',raw):
            if d<20260601 or d>20260806 or min(vol,amt,cl,lo)<=0 or lo>min(o,cl) or hi<max(o,cl):
                continue
            prev=last
            if d in events and last is not None:
                t=events[d]
                prev=np.floor((t['a']*last+t['b'])*100+.5000001)/100
            rows.append([str(d),code,o/100,hi/100,lo/100,cl/100,prev,vol,amt])
            last=cl/100
    b=pd.DataFrame(rows,columns=F)
    test=b.merge(mv,on=KEY)
    assert len(ids)==334 and len(test)>5000
    assert np.isclose(test.close,test.total_mv/test.total_share,atol=.005).mean()>.99
    return b

def history(r,end):
    x=daily(r,'20260105',end,True)
    if end>=GAP[0]:
        assert end>=GAP[1]
        bridge=pd.concat([bridge_sh(),bridge_bj(r)],ignore_index=True)
        bridge=bridge[bridge.ts_code.str.fullmatch(PATTERN)].drop_duplicates(KEY)
        ipo={'001232.SZ':84.46,'301677.SZ':33.58,'603468.SH':17.46,'688806.SH':14.46,'688825.SH':8.66,
             '920117.BJ':17.83,'920079.BJ':14.36,'920238.BJ':18.89,'920176.BJ':22.16,'920065.BJ':24.30,'920038.BJ':29.06,'920258.BJ':4.48}
        no=bridge.pre_close.isna()&bridge.trade_date.between(*GAP)
        PINS['ipo']=dict(zip(bridge.loc[no,C],bridge.loc[no,D]))
        assert set(PINS['ipo'])==set(ipo) and no.sum()==12,PINS['ipo']
        bridge.loc[no,'pre_close']=bridge.loc[no,C].map(ipo)
        same=x.merge(bridge,on=KEY,validate='1:1')
        overlap={}
        for name,u in same.groupby(same.ts_code.str[-2:]):
            matched=np.isclose(u.close_x,u.close_y,atol=.00001)
            assert matched.mean()>.99
            overlap[name]=[len(u),int(matched.sum())]
        assert set(overlap)=={'BJ','SH','SZ'}
        b=bridge[bridge.trade_date.between(*GAP)]
        assert len(b)>85000 and b.trade_date.nunique()==16
        PINS['bridge']=dict(overlap=overlap,rows=len(b),first_no_ref=int(b.pre_close.isna().sum()),
             bj=int(b.ts_code.str.endswith('.BJ').sum()),pk=PK_SHA,snapshot=ADJ)
        x=pd.concat([x,b],ignore_index=True)
    x=x.sort_values(KEY).reset_index(drop=True)
    assert not x.duplicated(KEY).any() and x.trade_date.max()==end
    assert sorted(x.trade_date.unique())==[d for d in r.contract()['calendar'] if '20260105'<=d<=end]
    return x

def official(d):
    ref=ROOT['P']/'receipts/a_sync_authority/official_daily'/d/'input.json'
    j=read(ref)
    assert str(j['target_date'])==d and j['source_kind']=='TDX_OFFICIAL_G4DAY'
    pin=j['package']['sha256']
    if d>='20261101' and d in json.loads(frozen('source_hashes.json')):
        assert json.loads(frozen('source_hashes.json'))[d]==pin
    PINS[d]=pin
    rows=[]
    with zipfile.ZipFile(io.BytesIO(checked(j['package']['path'],pin))) as z:
        for ex in ('sh','sz','bj'):
            u=z.read(ex+d[2:]+'.cod')
            v=z.read(ex+d[2:]+'.md1')
            assert len(u)%150==len(v)%512==0
            for pos in range(0,len(u),150):
                code=u[pos:pos+6].decode('ascii','ignore')+'.'+ex.upper()
                if not re.fullmatch(PATTERN,code):
                    continue
                i=512*struct.unpack_from('<H',u,pos+32)[0]
                pc,o,hi,lo,cl=struct.unpack_from('<5d',v,i+4)
                vol=struct.unpack_from('<Q',v,i+56)[0]
                amt=struct.unpack_from('<d',v,i+72)[0]
                if min(pc,o,lo,cl,vol,amt)>0 and hi>=max(o,cl) and lo<=min(o,cl):
                    rows.append([d,code,o,hi,lo,cl,pc,vol,amt])
    q=pd.DataFrame(rows,columns=F)
    assert q.ts_code.is_unique and len(q)>5000
    return q
