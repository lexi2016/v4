"""Read the historical A-share archive under the signed V4 and shared research contracts."""
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from binding import ROOT, checked, digest, read, save
from second_inputs import GEN, sources

Z = Path(os.environ['Z'])
START, END, LAST = '20260506', '20260616', '20260715'
LOCK = '343b1f2b5a7f8c5edb9ad41b0d95d21c4dd269d8aed4115314ddbecc02a854fc'
INDEX = 'ca8995598c4c52ebd33c84a277b01cba9b2af6227ce0dd7ce6f023d470dbbd28'
KEY = ['trade_date','ts_code']
OHL = ['open','high','low','close']
FIELDS = OHL + ['pre_close','vol','amount']
PATTERN = r'(?:(?:600|601|603|605|688|689)\d{3}\.SH|(?:000|001|002|003|300|301|302)\d{3}\.SZ|(?:920\d{3}|43\d{4}|8[378]\d{4})\.BJ)'


def bind():
    pa.set_cpu_count(2)
    pa.set_io_thread_count(2)
    checked('ARCHETYPES.md',LOCK)
    home = ROOT['ST'].parent
    assert digest(home/'evidence/read_pins.json') == INDEX
    for name,sha in [('reader','9768de7f793116ac712e88bbdd30e18eff875aee9decde989bb2d00fffca1899'),
                     ('symbols','7140192d2a1d5a6505f8e7d124a054014f59c9531a83d4f35157c3a760858768')]:
        assert digest(home/'src'/(name+'.py'))==sha
    sys.path.insert(0,str(home/'src'))
    import reader
    assert Path(reader.__file__).resolve()==home/'src/reader.py'
    cfg=reader.contract()
    days, pin, _ = sources()
    pointer = read(pin('/CURRENT_SELECTOR_READY_PANEL.json'))
    assert pointer['generation_id']==read(pin('candidate_receipt.json'))['generation_id']==GEN
    assert digest(Path(os.environ['I'])/'src/rank.py')=='7ffac721f4d0497183a6bc5cfa6fdd0d7fb0256c330350bed2fdf494c4a44184'
    study = [d for d in days if START<=d<=LAST]
    assert study == [d for d in cfg['calendar'] if START<=d<=LAST]
    assert len(study)==50 and study[29]==END and study[-1]<'20261113'
    assert all(set(study)<=set(cfg['days'][k]) for k in ['st','trade','quotes','industry'])
    return reader,study


def archive(r, kind, fields, lo, hi, codes=None):
    z=r.stack(r.archive(kind,fields,lo,hi,codes),KEY+fields)
    assert not z.duplicated(KEY).any() and z.trade_date.between(lo,hi).all()
    return z[z.ts_code.str.fullmatch(PATTERN)].copy()


def daily(r,lo,hi,bj=False):
    x=archive(r,'daily',FIELDS,lo,hi)
    if not bj:
        x=x[~x.ts_code.str.endswith('.BJ')].copy()
    val=x[FIELDS].to_numpy(float)
    ok=np.isfinite(val).all(axis=1)&(val>0).all(axis=1)
    ok &= x.low.le(x[['close','open']].min(axis=1)) & x.high.ge(x[['close','open']].max(axis=1))
    x=x.loc[ok].copy()
    # daily volume in lots and turnover in CNY thousands
    x['vol']*=100.
    x['amount']*=1000.
    assert .9<(x.amount/(x.vol*x.close)).median()<1.1
    return x


def history(r,study,small=False):
    # 2025 is warm-up only. No terminal adjustment or latest-day roster is used.
    lo='20251009' if small else '20250701'
    hi=START if small else END
    days=[d for d in r.contract()['calendar'] if lo<=d<=hi]
    assert set(days)<=set(r.contract()['days']['quotes'])
    x=daily(r,lo,hi)
    if small:
        x=x[x.ts_code.isin(['000001.SZ','600000.SH','300750.SZ','688981.SH'])].copy()
    fac=archive(r,'adj_factor',['adj_factor'],lo,hi)
    x=x.merge(fac,on=KEY,how='left',validate='1:1')
    assert set(x.trade_date)==set(days)
    names=archive(r,'bak_basic',['name'],START,hi)
    stat=r.table(r.DATA/'status/2026.parquet',KEY+['st_flag','trade_status'],START,hi,None)
    names=names.merge(stat,on=KEY,how='outer',validate='1:1')
    names=names[names.ts_code.str.endswith(('.SH','.SZ'))].copy()
    assert set(names.trade_date)==set(study[:1] if small else study[:30])
    return days,x,names


def raw_witness(x):
    """Cross-check the raw V4 price and volume units on signal dates, never select by this audit."""
    m=json.loads(checked(ROOT['PK']/'PK20Y_PROP_QFQ_POOL_MANIFEST.json',
        'b3900c17d07b52c9e71868a907d424c485792ef026dd8ae2be46771e9639512b'))
    p=ROOT['PK']/'PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet'
    sha=m['files'][p.name]['sha256']
    assert digest(p)==sha
    cols=['raw_'+col for col in OHL]+['volume','amount']
    rows=pq.read_table(p,columns=KEY+cols,filters=[('trade_date','>=',pd.Timestamp(START).date()),
                         ('trade_date','<=',pd.Timestamp(END).date())],use_threads=False).to_pandas()
    rows.trade_date=pd.to_datetime(rows.trade_date).dt.strftime('%Y%m%d')
    sample=x.loc[x.trade_date.between(START,END)]
    rows=rows.rename(columns={'amount':'amt_check'})
    j=sample.merge(rows,on=KEY,how='left',validate='1:1')
    ok=j.raw_close.notna()
    diff=np.isclose(j.loc[ok,OHL],j.loc[ok,cols[:4]],atol=1e-5,rtol=0).all(axis=1)
    return dict(v4_sha=sha,raw_count=len(j),paired=int(ok.sum()),ohlc_equal=int(diff.sum()),
                volume_within_lot=int((abs(j.vol-j.volume)<=100).sum()),
                amount_within_1k=int((abs(j.amount-j.amt_check)<=1000).sum()))
