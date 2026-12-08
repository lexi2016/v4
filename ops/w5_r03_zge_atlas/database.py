"""Build partitioned event windows from the signed archive, with no trading effects."""
from collections import Counter
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from rules import FEATURES, TAG_NAMES, asset

QUOTE = ('open', 'high', 'low', 'close', 'volume', 'amount',
         'raw_open', 'raw_high', 'raw_low', 'raw_close', 'qfq_relative_factor')
DATE = pa.date32()
OFFSETS = np.arange(-20, 21)
MASK_ALL = (1 << len(TAG_NAMES)) - 1
ARCHIVE = 'ARCHIVE_2006_2007'
IS = 'IS_2008_2021'
DIAG = 'REVEALED_DIAGNOSTIC'
BRIDGE = 'DIAGNOSTIC_BOUNDARY_DISPLAY_ONLY'
BIG = 'TRUE_BIG_MEAT'
LEFT = 'ONE_DAY_LEFT_TAIL'
OTHER = 'OTHER'
UNOBSERVED = 'UNOBSERVED'
PATH_FIELDS = (
    ('date', DATE), ('offset', pa.int8()), ('bar_observed', pa.bool_()),
    *((key, pa.float64()) for key in ('open', 'high', 'low', 'close', 'raw_open', 'raw_high', 'raw_low', 'raw_close',
                                     'qfq_relative_factor', 'ret_1d')),
    ('volume', pa.uint32()), ('amount', pa.float32()), ('turnover_rate', pa.float32()),
    *((key, pa.float32()) for key in FEATURES if key != 'ret_1d'),
    ('tag_mask', pa.uint16()), ('tag_known_mask', pa.uint16()), ('upper_limit', pa.bool_()),
    ('one_price_bar', pa.bool_()), ('in_common_pool', pa.bool_()),
)
PATH_STRUCT = pa.struct(PATH_FIELDS)
OUTCOMES = ('h5_net', 'h10_net', 'h5_mfe', 'h5_mae', 'h10_mfe', 'h10_mae')
EVENT_FIELDS = (
    ('event_date', DATE), ('code', pa.string()), ('rank', pa.uint8()), ('event_ret_1d', pa.float64()),
    ('partition_scope', pa.string()), ('market_regime', pa.string()), ('in_common_pool', pa.bool_()),
    ('upper_limit', pa.bool_()), ('one_price_bar', pa.bool_()), ('one_price_upper_limit', pa.bool_()),
    ('t1_open_status', pa.string()), ('t1_buyable', pa.bool_()), ('t1_date', DATE),
    ('h5_status', pa.string()), ('h10_status', pa.string()), ('mfe_h5_status', pa.string()),
    ('mfe_h10_status', pa.string()), ('path_label', pa.string()),
    *((key, pa.float64()) for key in OUTCOMES),
    ('pre_amount20_pct', pa.float64()), ('pre_pos750', pa.float64()),
    ('pre_bars_observed', pa.uint8()), ('window_bars_observed', pa.uint8()),
    ('pre_tag_present_mask', pa.uint16()), ('pre_tag_assessable_mask', pa.uint16()),
    ('pre_tag_counts', pa.list_(pa.uint8(), len(TAG_NAMES))),
    ('pre_tag_known_days', pa.list_(pa.uint8(), len(TAG_NAMES))),
    ('path', pa.list_(PATH_STRUCT, 41)),
)
SCHEMA = pa.schema(EVENT_FIELDS, metadata={
    b'artifact': b'V4-W5-R03-TOP200-KLINE-ATLAS-ZGE',
    b'authority': b'SH_SZ_FULL_A_SIGNED_20Y',
    b'data_basis': b'OWNER_AUTHORIZED_PROPORTIONAL_QFQ_ASOF_20261204',
    b'pit_certified': b'false',
    b'turnover_rate': b'UNAVAILABLE_NO_SIGNED_PIT_FLOAT_SHARES',
    b'future_path': b'Post-event labels only; no labels in T<=0 features',
})


def digest(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream,'sha256').hexdigest()


@dataclass
class Tape:
    days: np.ndarray
    codes: np.ndarray
    regimes: np.ndarray
    quotes: dict
    features: dict
    common: np.ndarray
    valid: np.ndarray
    tags: np.ndarray
    known: np.ndarray
    limit: np.ndarray
    one_price: np.ndarray
    entry_block: np.ndarray
    entry_unknown: np.ndarray
    exit_block: np.ndarray
    missing: np.ndarray
    begin: int


def _axes(df, days, codes):
    day = np.searchsorted(days, df['trade_date'].to_numpy(dtype='datetime64[D]'))
    sym = np.searchsorted(codes, df.ts_code.to_numpy(dtype=str))
    if (np.any(day >= len(days)) or np.any(sym >= len(codes))
            or np.any(days[day] != df['trade_date'].to_numpy(dtype='datetime64[D]'))
            or np.any(codes[sym] != df.ts_code.to_numpy(dtype=str))):
        raise ValueError('SIGNED_QUOTE_AXIS_MISMATCH')
    if df.duplicated(['trade_date', 'ts_code']).any():
        raise ValueError('SIGNED_DUPLICATE_QUOTE_KEY')
    return day, sym


def load_tape(entries, reader, *, last_date=None, progress=lambda *_: None):
    rules = [("trade_date", "<=", pd.Timestamp(last_date).date())] if last_date else None
    fields = ['trade_date', 'ts_code', *QUOTE]
    warm = pq.read_table(entries['warm'], columns=fields).to_pandas()
    main = pq.read_table(entries['quotes'], columns=fields, filters=rules, use_threads=False).to_pandas()
    pool = pq.read_table(entries['pool'], columns=fields[:2], filters=rules, use_threads=False).to_pandas()
    route = pd.read_csv(entries['calendar'], usecols=['trade_date','market_regime'], dtype=str)
    chron = route.trade_date.to_numpy(dtype='datetime64[D]')
    if last_date:
        selected = chron <= np.datetime64(last_date)
        route, chron = route.loc[selected], chron[selected]
    if (len(chron) != len(np.unique(chron)) or np.any(chron[1:] <= chron[:-1])
            or str(chron[0]) != '2006-01-04' or not route.market_regime.isin(['R1','R2','R3','R4','R5']).all()
            or np.datetime64(main.trade_date.max()) != chron[-1] or np.datetime64(pool.trade_date.max()) != chron[-1]
            or np.datetime64(warm.trade_date.max()) >= chron[0]):
        raise ValueError('CALENDAR_OR_WARMUP_BOUNDARY_INVALID')
    days = np.unique(np.r_[warm.trade_date.to_numpy(dtype='datetime64[D]'), chron])
    codes = np.unique(main.ts_code.to_numpy(dtype=str))
    if not np.all(np.char.endswith(codes, '.SZ') | np.char.endswith(codes, '.SH')):
        raise ValueError('NON_SH_SZ_QUOTE')
    warm = warm.loc[warm.ts_code.isin(codes)]
    xy = _axes(main, days, codes)
    wx = _axes(warm, days, codes)
    px = _axes(pool, days, codes)
    shape = (len(days),len(codes))
    q = {}
    for key in QUOTE:
        typ = np.uint32 if key=='volume' else np.float32 if key=='amount' else np.float64
        matrix = np.full(shape, 0 if key=='volume' else np.nan, dtype=typ)
        matrix[xy] = main[key].to_numpy(dtype=typ)
        matrix[wx] = warm[key].to_numpy(dtype=typ)
        q[key] = matrix
    common = np.zeros(shape,dtype=bool)
    common[px] = True
    del main,pool,warm
    first=int(np.searchsorted(days,chron[0]))
    regimes = np.r_[np.repeat('WARMUP',first),route.market_regime.to_numpy(dtype=str)]
    _, loader, label_module, _ = reader.source_modules()
    raw = {k:q['raw_'+k] for k in ('open','high','low','close')}
    raw['qfq_relative_factor'] = q['qfq_relative_factor']
    valid = (loader._bar_valid(*(q[key] for key in ('open','high','low','close')))
             & loader._bar_valid(*(raw[key] for key in ('open','high','low','close')))
             & (q['volume']>0))
    up_open, open_uncertain, exit_block, missing = reader.strict_open_flags(days,codes,valid,raw)
    limit = label_module.raw_limits(days,codes,valid,raw,raw['qfq_relative_factor'],
                                    loader._opening_flags, loader._nominal_bands, loader.REFORM,
                                    np.zeros(shape,dtype=bool)).limit_up_feature
    one_price = valid & (raw['open']==raw['high']) & (raw['high']==raw['low']) & (raw['low']==raw['close'])
    cols = {key:np.full(shape,np.nan,dtype=np.float64 if key=='ret_1d' else np.float32) for key in FEATURES}
    tags,known = np.zeros(shape,dtype=np.uint16),np.zeros(shape,dtype=np.uint16)
    for j in range(len(codes)):
        found=np.flatnonzero(valid[:,j])
        if not len(found):
            continue
        result = asset(found,*(q[key][found,j].astype(np.float64) for key in ('open','high','low','close','volume','amount')),
                       limit[found,j])
        for key,val in result.values.items():
            cols[key][found,j]=val
        tags[found,j],known[found,j]=result.mask,result.known
        if j and j % 1000 == 0:
            progress('ASSET_FEATURE_PROGRESS', j)
    cols['amount20_pct'] = pd.DataFrame(cols['amount20']).rank(axis=1,method='average',pct=True).to_numpy(dtype=np.float32)
    return Tape(days,codes,regimes,q,cols,common,valid,tags,known,limit,one_price,
                up_open,open_uncertain,exit_block,missing,first)


def order(ret, codes):
    indices = np.flatnonzero(np.isfinite(ret))
    return indices[np.lexsort((codes[indices],-ret[indices]))[:200]]


def excursions(tape, d, picks):
    n=len(picks)
    last=len(tape.days)
    ent=d+1
    if ent>=last:
        state=np.repeat('NOT_MATURE',n)
        return dict(t1_open_status=state,t1_buyable=[None]*n,t1_date=[None]*n,
                    h5_status=state,h10_status=state,mfe_h5_status=state,mfe_h10_status=state,
                    path_label=np.repeat(UNOBSERVED,n),**{name:np.full(n,np.nan) for name in OUTCOMES})
    buy=np.select([tape.missing[ent,picks],tape.entry_block[ent,picks],tape.entry_unknown[ent,picks]],
                  ['MISSING_OR_SUSPENDED','UP_LIMIT','UNKNOWN_BASE'],default='BUYABLE')
    ok=buy=='BUYABLE'
    result=dict(t1_open_status=buy,t1_buyable=ok.tolist(),t1_date=np.repeat(tape.days[ent],n))
    entry=tape.quotes['open'][ent,picks]
    for hold in (5,10):
        end=ent+hold
        if end>=last:
            state=np.where(ok,'NOT_MATURE','ENTRY_REJECTED')
            result.update({f'h{hold}_status':state, f'mfe_h{hold}_status':state,
                           **{f'h{hold}_{k}':np.full(n,np.nan) for k in ('net','mfe','mae')}})
            continue
        openpx=tape.quotes['open'][end,picks]
        exit_bad=tape.exit_block[end,picks]
        observed=ok & ~exit_bad
        bar_ok=np.all(tape.valid[ent:end,picks],axis=0)
        path_ok=observed & bar_ok
        state=np.select([~ok,exit_bad],['ENTRY_REJECTED','STRICT_EXIT_BLOCKED_OR_UNKNOWN'],default='OBSERVED')
        mstate=np.where(observed & ~bar_ok,'PATH_BAR_MISSING',state)
        h=np.vstack([tape.quotes['high'][ent:end,picks],openpx]).max(axis=0)
        l=np.vstack([tape.quotes['low'][ent:end,picks],openpx]).min(axis=0)
        net=lambda price,mask: np.divide(price*.997,entry*1.003,out=np.full(n,np.nan),where=mask)-1
        result.update({f'h{hold}_status':state, f'mfe_h{hold}_status':mstate,
                       f'h{hold}_net':net(openpx,observed), f'h{hold}_mfe':net(h,path_ok),f'h{hold}_mae':net(l,path_ok)})
    h10,mae=result['h10_net'],result['h10_mae']
    result['path_label']=np.select([
        ~np.isfinite(h10)|~np.isfinite(mae),(h10>=.10)&(mae>-.08),(h10<=-.10)|(mae<=-.15)],
        [UNOBSERVED,BIG,LEFT],default=OTHER)
    return result


def _arrow(value, typ):
    if isinstance(value,np.ndarray) and value.dtype.kind=='f':
        return pa.array(value,type=typ,mask=~np.isfinite(value))
    return pa.array(value,type=typ)


def event_table(tape,d,picks,scope):
    size=len(picks)
    days=d+OFFSETS
    usable=(days>=0)&(days<len(tape.days))
    k=days.clip(0,len(tape.days)-1)
    ix=np.ix_(k,picks)
    avail=tape.valid[ix] & usable[:,None]
    dates=tape.days[k].copy()
    dates[~usable]=np.datetime64('NaT')
    path=dict(date=np.broadcast_to(dates[:,None],avail.shape),offset=np.broadcast_to(OFFSETS[:,None],avail.shape),
              bar_observed=avail,**{field:np.where(avail,mat[ix],np.nan) for field,mat in tape.quotes.items()},
              **{field:np.where(avail,mat[ix],np.nan) for field,mat in tape.features.items()},
              tag_mask=np.where(avail,tape.tags[ix],np.nan),tag_known_mask=np.where(avail,tape.known[ix],np.nan),
              upper_limit=np.where(avail,tape.limit[ix],np.nan),one_price_bar=np.where(avail,tape.one_price[ix],np.nan),
              in_common_pool=np.where(usable[:,None],tape.common[ix],np.nan))
    # Flatten by event so list slot 20 always denotes the signal date.
    arrays=[]
    for name,typ in PATH_FIELDS:
        if name=='turnover_rate':
            arrays.append(pa.nulls(size*41,type=typ))
            continue
        raw=path[name].T.reshape(-1)
        if pa.types.is_boolean(typ) and raw.dtype.kind=='f':
            arrays.append(pa.array(raw==1,type=typ,mask=~np.isfinite(raw)))
        elif pa.types.is_integer(typ) and raw.dtype.kind=='f':
            arrays.append(pa.array(np.nan_to_num(raw,nan=0).astype(typ.to_pandas_dtype()),type=typ,mask=~np.isfinite(raw)))
        else:
            arrays.append(_arrow(raw,typ))
    day_tags=np.where(avail[:20],tape.tags[ix][:20],0)
    day_known=np.where(avail[:20],tape.known[ix][:20],0)
    tags_before=np.bitwise_or.reduce(day_tags,axis=0)
    known_before=np.bitwise_and.reduce(day_known,axis=0)
    shifts=np.arange(len(TAG_NAMES),dtype=np.uint16)
    counts=((day_tags[:,:,None] >> shifts)&1).sum(axis=0,dtype=np.uint8)
    known_counts=((day_known[:,:,None] >> shifts)&1).sum(axis=0,dtype=np.uint8)
    def prior_most_recent(name):
        mat=path[name][:20]
        last=np.argmax(np.where(np.isfinite(mat),np.arange(1,21)[:,None],0),axis=0)
        return mat[last,np.arange(size)].astype(float)
    limit=tape.limit[d,picks]
    flat=tape.one_price[d,picks]
    fields=dict(event_date=np.repeat(tape.days[d],size),code=tape.codes[picks],
                rank=np.arange(1,size+1,dtype=np.uint8),event_ret_1d=tape.features['ret_1d'][d,picks],
                partition_scope=np.repeat(scope,size),market_regime=np.repeat(tape.regimes[d],size),
                in_common_pool=tape.common[d,picks],upper_limit=[bool(x) if np.isfinite(x) else None for x in limit],
                one_price_bar=flat,one_price_upper_limit=[bool(x and y==1) if np.isfinite(y) or not x else None
                                                        for x,y in zip(flat,limit,strict=True)],
                **excursions(tape,d,picks),pre_amount20_pct=prior_most_recent('amount20_pct'),
                pre_pos750=prior_most_recent('pos750'),pre_bars_observed=avail[:20].sum(axis=0).astype(np.uint8),
                window_bars_observed=avail.sum(axis=0).astype(np.uint8),pre_tag_present_mask=tags_before,
                pre_tag_assessable_mask=(known_before|tags_before))
    flatlist=lambda x: pa.FixedSizeListArray.from_arrays(pa.array(x.reshape(-1),type=pa.uint8()),len(TAG_NAMES))
    fields['pre_tag_counts'],fields['pre_tag_known_days']=flatlist(counts),flatlist(known_counts)
    fields['path']=pa.FixedSizeListArray.from_arrays(pa.StructArray.from_arrays(arrays,fields=list(PATH_STRUCT)),41)
    return pa.Table.from_arrays([fields[name] if isinstance(fields[name],pa.Array) else _arrow(fields[name],typ)
                                for name,typ in EVENT_FIELDS],schema=SCHEMA)


def build(tape,out,phase,progress):
    out=Path(out)
    months={}
    days_evidence=[]
    shards=[]
    for d in range(tape.begin,len(tape.days)):
        label=str(tape.days[d])
        if phase=='is':
            scope=ARCHIVE if label<'2008' else IS
        elif label<'2022':
            continue
        else:
            scope=DIAG
        picks=order(tape.features['ret_1d'][d],tape.codes)
        if not len(picks):
            raise ValueError(f'NO_TOP200_SOURCE {label}')
        month=label[:7]
        key=(scope,month)
        if key not in months and months:
            shards.append(flush(out,*next(iter(months.items()))))
            months.clear()
        months.setdefault(key,[]).append(event_table(tape,d,picks,scope))
        days_evidence.append(dict(date=label,scope=scope,qualified=int(np.isfinite(tape.features['ret_1d'][d]).sum()),
                                  top200=len(picks)))
        if label.endswith('-02') and label[5:7]=='01':
            progress('PARTITION_PROGRESS',label)
    if months:
        shards.append(flush(out,*next(iter(months.items()))))
    return days_evidence,shards


def flush(out,key,batches):
    scope,month=key
    folder=out/scope
    folder.mkdir(exist_ok=True)
    file=folder/f'{month}.parquet'
    result=pa.concat_tables(batches)
    if file.exists():
        saved=pq.read_table(file)
        if saved.schema.metadata!=result.schema.metadata or not saved.equals(result):
            raise ValueError(f'RESUME_SHARD_CONTENT_MISMATCH {file}')
    else:
        pq.write_table(result,file,compression='zstd',compression_level=5,
                       row_group_size=200,write_statistics=['event_date','code','rank','path_label','market_regime'])
    flags=Counter(result['path_label'].to_pylist())
    return dict(path=str(file.relative_to(out)),scope=scope,rows=result.num_rows,
                sha256=digest(file),bytes=file.stat().st_size,
                first=str(result['event_date'][0].as_py()),last=str(result['event_date'][-1].as_py()),labels=dict(flags))


def bridge(tape,out,is_dir):
    """Separate display extension for 2021 events whose right flank reaches 2022."""
    terminal=int(np.searchsorted(tape.days,np.datetime64('2022-01-01')))
    tables={}
    for d in range(terminal-20,terminal):
        label=str(tape.days[d])
        ym=label[:7]
        reference=pq.read_table(is_dir/IS/f'{ym}.parquet',columns=['code','rank'],
                                filters=[('event_date','=',pd.Timestamp(label).date())])
        picks=order(tape.features['ret_1d'][d],tape.codes)
        expected=tape.codes[picks].tolist()
        if reference['code'].to_pylist()!=expected or reference['rank'].to_pylist()!=list(range(1,1+len(picks))):
            raise ValueError(f'BRIDGE_IS_RANK_MISMATCH {label}')
        tables.setdefault(ym,[]).append(event_table(tape,d,picks,BRIDGE))
    return [flush(out,(BRIDGE,ym),batches) for ym,batches in tables.items()]
