"""Immutable primary sources, A-only column projections, no strategy writes."""
from evidence import *
import pyarrow.parquet as pq
import pandas as pd

ENTRY="gold_brick_context brick_resonance_context brick_buy brick_buy1_low_absorb brick_buy2_attack primary_buy_signal secondary_buy_signal".split()
def iso(k):return dt.date.fromisoformat(k).isoformat()
def datekey(x):return str(x).replace('-','')
def calendar(cfg,p):
    f=Path(cfg['calendar'])
    p['calendar']=checked(f,dict(sha256=cfg['calendar_sha']))
    doc=read(f);need(doc['market']=='A','CALENDAR_MARKET')
    days=list(map(datekey,doc['sessions']))
    need(sorted(set(days))==days,'CALENDAR_ORDER')
    return days
def pins(f,proof,n):
    proof[n]=ref(f)
    return read(f)
def pools(cfg,day,d1,p):
    j=Path(cfg['state'])/'data';v=j/'preselection_pools'/day
    r=pins(v/'receipts/a_d1_premarket_pool.json',p,'v_receipt')
    f=v/'a_d1_premarket_pool.json';p['v']=checked(f,dict(sha256=r['artifact_sha256']))
    x=read(f);clean(x)
    need(datekey(r['trade_date'])==datekey(x['trade_date'])==day and datekey(x['signal_date'])==d1,'V_DATE')
    vs={code(a['ts_code']) for a in x['rows']}
    need(len(vs)==len(x['rows'])==r['source_row_count'],'V_COUNT')
    br=pins(v/'receipts/B1-60.json',p,'b_receipt');clean(br)
    f=v/'B1-60.csv';p['b']=checked(f,dict(bytes=br['artifact_bytes'],sha256=br['artifact_sha256']))
    bs={code(a['ts_code']) for a in rows(f)}
    need(len(bs)==br['row_count'] and datekey(br['target_trade_date'])==day and datekey(br['signal_date'])==d1,'B_DATE_COUNT')
    base=j/'dualcore_freeze'/day
    f=base/'b1_60_scores.csv';p['scores']=checked(f,dict(sha256=br['scores_sha256']))
    score=rows(f);scores={code(t['ts_code']):t for t in score}
    need(len(score)==len(scores) and all(datekey(t['signal_date'])==d1 for t in score),'SCORE_SOURCE')
    need(bs=={k for k,t in scores.items() if t['rank'] and float(t['rank'])<=len(bs)},'B_RANK')
    p['freeze']=checked(base/'inputs.json',dict(sha256=br['inputs_sha256']))
    source=read(base/'inputs.json')
    pool=source['increments'][-1];need(datekey(pool['date'])==d1,'FREEZE_DATE')
    receipt=pool['files']['receipt']
    p['increment']=checked(receipt['path'],receipt)
    increment=read(receipt['path']);clean(increment)
    need(increment['source_verified'] is True and datekey(increment['date'])==d1,'SIGNAL_BUNDLE')
    meta=increment['files']['pool']
    need(all(meta[n]==pool['files']['pool'][n] for n in ('path','sha256')) and
         Path(meta['path'])==Path(receipt['path']).parent/'pool.parquet','COMMON_CONTRACT')
    p['common']=checked(meta['path'],meta)
    common=set(pq.read_table(meta['path'],columns=['ts_code'])['ts_code'].to_pylist())
    ht=Path(cfg['htfz']);pre='HTFZ_SELECT_'+day
    h=pins(ht/(pre+'_RECEIPT.json'),p,'ht_receipt')
    need(datekey(h['signal_date'])==d1 and datekey(h['observation_date'])==day,'HT_DATE')
    f=ht/(pre+'_LIVE.csv')
    p['ht']=checked(f,next(t for t in h['verified_drive_deliverables'] if t['file']==f.name))
    live=rows(f);hs=[code(t['ts_code']) for t in live]
    need(hs==h['track_a_live']['top10_codes'] and len(set(hs))==len(hs),'HT_RANK')
    clean(h['redlines'])
    p['ht_engine_receipt_sha256']=h['engine']['sha256']
    need(re.fullmatch('[a-f0-9]{64}',h['engine']['sha256']),'HT_ENGINE_RECEIPT')
    p['ht_cutoff']=float(live[-1]['live_score']) if live else None
    return vs,bs,set(hs),scores,common,h
def dot_sources(cfg,day,d1,p):
    m=Path(cfg['hub'])
    f=m/'prescreen/days'/iso(day)/'targets'/('TOP200_DOT_TARGETS_'+day+'.json')
    p['target']=checked(f,read(f.parent/'published.json'));t=read(f);clean(t)
    scope=set(map(code,t['codes']))
    need(len(scope)==t['count'] and datekey(t['trade_date'])==day,'TARGET')
    f=m/'v5-209/primary'/day/'0827'/f'MAC_RESEARCH_ANN_{day}_0827.json'
    e=m/'v5-216/runs'/d1/'1900'/f'V5_EVENING_1900_RISK_SWEEP_{day}.json'
    for path,n in [(f,'morning'),(e,'evening')]:
        receipt=pins(path.with_suffix('.receipt.json'),p,n+'_receipt')
        p[n]=checked(path,next(a for a in receipt['files'] if a['file_name']==path.name))
        obj=read(path);clean(obj);need(datekey(obj['trade_date'])==day,n+'_DATE')
    x=read(f);g=f.parent/'ann_research.json'
    p['ann']=checked(g,dict(bytes=x['original_bytes'],sha256=x['original_sha256']))
    ann=read(g);clean(ann);need(datekey(ann['trade_date'])==day,'ORIGINAL_DATE')
    p['scope_gaps']=list(t.get('unavailable',{}))
    return scope,ann,read(e)

def flywheel(cfg,p):
    index=Path(cfg['index_root'])/'catalysts.json'
    p['catalyst_index']=checked(index,cfg['catalyst_pin'])
    rec=read(index)
    p['isolated_flywheel']=rec['stats']
    need(len(rec['counts'])==rec['stats']['stocks'] and sum(rec['counts'].values())==rec['stats']['rows'],'INDEX_DRIFT')
    return rec

def annual_market_values(cfg,year,p):
    # BASE-01 is a persistent, signed, read-only registry. No loose parquet fallback.
    root=Path(cfg['base_owner'])
    manifest=root/'delivery_local_manifest.json'
    p['registry_manifest']=checked(manifest,cfg['registry_pin'])
    releases=[(n,x) for n,x in read(manifest).items() if re.fullmatch('SHARED_A_SHARE_PIT_BASE_REGISTRY_[0-9]{8}[.]json',n)]
    need(len(releases)==1,'BASE_RELEASE')
    name,pin=releases[0];registry=root/'deliver'/name
    p['registry']=checked(registry,pin)
    a=read(registry)
    need(a['task']=='SHARED-PIT-BASE-01' and Path(a['read_only_release']['root']).resolve()==(root/'data').resolve(),'BASE_AUTHORITY')
    path=root/'data/market_value'/(year+'.parquet')
    need(path.stat().st_mode & 0o222==0,'BASE_NOT_SEALED')
    p['base_mv']=checked(path,a['annual_market_values'][year])
    return path

def panel(cfg,d1,codes,p):
    f=Path(cfg['state'])/'research_panel_daily/receipts'/('a-'+d1+'.json')
    y=pins(f,p,'panel');basis=y['formula']['market_basis']['A']
    need(str(basis['asof_date'])==d1 and basis['price_basis']=='QFQ_ASOF','BASIS')
    p['panel_status']=y['status']
    out={}
    for n,fields in [('selector',['close','J','zge_white_line','zge_yellow_line','amplitude_pct']+ENTRY),
                     ('backtest',['vol','vol_ma5','vol_ma20','bars_since_list'])]:
        path=Path(y[n]);p[n]=checked(path,dict(sha256=y[n+'_sha256']))
        blocks=json.loads(path.read_bytes().split(b'\n',1)[1])['blocks'][1:]
        used=[];part={}
        for b in blocks:
            if '_to_'+d1 not in b['path'] or not set(b['symbols'])&codes:continue
            need(all(re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',s) for s in b['symbols']),'MIXED_BLOCK')
            used.append(checked(b['path'],b)['sha256'])
            for a in pq.read_table(b['path'],columns=['ts_code','trade_date',*fields],
                    filters=[('ts_code','in',list(codes)),('trade_date','=',d1 if n=='selector' else int(d1))]).to_pylist():
                part[a['ts_code']]=a
        need(part,'NO_D1_BLOCK')
        p[n+'_projection']=dict(rows=len(part),blocks=len(used),sha256=sha(wire(used)))
        for k,a in part.items():out.setdefault(k,{}).update(a)
    return out
