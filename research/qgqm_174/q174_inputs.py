"""Local, read-only projections for the fixed QGQM-174 intraday audit."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys

import pandas as pd


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def history(pool, interface, app):
    """Read only the required symbols and columns through the V4 logical reader."""
    sys.path.insert(0, str(app))
    from ops import research_panel_logical as reader
    pointer = interface / 'CURRENT_SELECTOR_READY_PANEL.txt'
    meta = json.loads(pointer.with_suffix('.json').read_bytes())
    path = Path(pointer.read_text().strip())
    check(str(path) == meta['selector_path'] and meta['selector_max_trade_date'] == '20261215'
          and meta['generation'].startswith('a343496bf329723d')
          and sha(path.read_bytes()) == meta['selector_sha256'] ==
          '84060020ec8a64329c64673c2a405a23b1c1a172d6f0b2d24aa194c914fde13a'
          and sha(Path(meta['source_manifest_path']).read_bytes()) == meta['source_manifest_sha256'],
          'changed historical anchor')
    cols = ['ts_code','trade_date','open','high','low','close','pre_close','pct_chg']
    bars = reader.parquet.ParquetFile(str(path)).read(
        columns=cols, filters=[('trade_date', '=', '20261215'), ('ts_code','in',pool.ts_code.tolist())])
    frame = bars.to_pandas(ignore_metadata=True)
    check(frame.ts_code.is_unique and frame.trade_date.eq('20261215').all(), 'historical keys')
    return frame, {k:meta[k] for k in ('generation','selector_max_trade_date','selector_sha256',
                   'selector_size','source_manifest_sha256','producer','cutoff')} | {
                   'mtime_ns':path.stat().st_mtime_ns, 'type':'V4 logical parquet', 'pointer_exists':True}


def original_pool(h, private):
    paths = [h/'QGQM_170_TODAY_POOL_20261215_FULL.csv', private/'plan_before.txt',
             private/'FUTU_20261216_01_CORE_WATCH_20.txt', private/'watch.txt']
    contents = [p.read_bytes() for p in paths]
    hashes = {p.name:sha(b) for p,b in zip(paths,contents)}
    check(list(hashes.values()) == [
        'b126e949617b812d4652dd9ad27c70c6cd6f9a77ad45e1f1d5d745374b47d80d',
        '30fa4a6922d6156e9a1f44a92c0263b318243f2c25d85865333583fec98b950b',
        'f878fa6831c12479d5a01c227acd263500f6c27e256df4a2610235dcfb1d778e',
        '724a79e7e9908c53465a679f8454ee92f4d79361d4fdd50e50fa790eea3abeb4'], 'baseline drift')
    pool = pd.read_csv(io.BytesIO(contents[0]),dtype={'code6':str})
    lines = [s.strip() for s in contents[1].decode('utf-8-sig').splitlines()]
    rows = []
    for i,line in enumerate(lines):
        heading = re.match(r'^[一二三四五六七八九十]+、([一二三四]档[A-C]?[12]?)｜',line)
        if heading:
            group = heading[1]
        if re.fullmatch(r'\d{6}\.(?:SH|SZ|BJ)',line):
            rows.append((line,group[:2] if group.startswith('四') else group,group,lines[i+12]))
    plan = pd.DataFrame(rows, columns=['ts_code','tier','subtier','plan'])
    check(len(plan)==len(pool)==334 and set(plan.ts_code)==set(pool.ts_code)
          and pool.code6.is_unique, 'universe')
    t = plan.merge(pool,on='ts_code',validate='1:1')
    check(t.tier.value_counts().to_dict()==dict(一档=20,二档A=16,二档B=3,三档A=17,三档B=21,四档=257),
          'tiers')
    check(t.code6[:20].tolist()==contents[2].decode().split()
          and set(t.code6[:77])==set(contents[3].decode().split()), 'watch mismatch')
    check(t.plan[:20].str.startswith(('09:25不低开','09:25平高开[0%,+3.5%]')).all()
          and t.plan[20:36].str.contains('且不低开').all(), 'gap conditions')
    return t, hashes


def verified(base, pointer, key, prefix, canonical=False):
    path = (base/pointer[key+'_relative']).resolve()
    check(path.is_relative_to((base/prefix).resolve()) and path.name==key+(
        '.csv' if canonical and key=='artifact' else '.json'), 'unbound stage artifact')
    raw = path.read_bytes()
    check(sha(raw.rstrip(b'\n') if canonical and key!='artifact' else raw)==pointer[key+'_sha256'],
          key+' SHA mismatch')
    return raw


def snapshot(state, pool):
    base = state/'stage/selection'
    prefix = 'snapshot_recovery/runs/20261216/STAGE_0925/A_SHARE'
    ptr = json.loads((base/'snapshot_recovery/current/20261216/STAGE_0925/A_SHARE.json').read_bytes())
    check(ptr['artifact_sha256']=='0aa3df8a54fea5076ec8d899e0b1a6c07286ff7446512ddb4f9077435fdd60d2',
          'different capture')
    a,m,r = [json.loads(verified(base,ptr,key,prefix)) for key in ('artifact','manifest','receipt')]
    check(a['observation_id']==m['observation_id']==r['observation_id']
          and r['manifest_sha256']==ptr['manifest_sha256']
          and m['artifact_sha256']==r['artifact_sha256']==ptr['artifact_sha256']
          and a['market']=='A_SHARE' and a['trade_date']==a['observed_trade_date']=='20261216'
          and a['after_original_cutoff'] and not a['original_stage_cutoff_safe']
          and a['mode']=='SNAPSHOT_RECOVERY_OBSERVATION', 'not the registered late observation')
    receipt = state/'data/stage_inputs/final_opening/20261216/STAGE_0925/receipt.json'
    raw = receipt.read_bytes()
    auction = json.loads(raw)
    check(auction['trade_date']=='20261216' and auction['market']=='A_SHARE'
          and auction['status']=='AUCTION_BLIND_FAIL_CLOSED', 'auction state changed')
    x = pd.DataFrame(a['rows'])
    check(len(x)==a['observed_rows'] and x.code.is_unique and x.code.str.fullmatch(r'A\.\d{6}').all(),
          'snapshot keys')
    x['code6'] = x.code.str[2:]
    x = x[x.code6.isin(pool.code6)].copy()
    check(x.original_trade_date.eq('20261216').all() and x.source_update_time.str.startswith(
          '2026-12-16T').all() and (pd.to_datetime(x.source_update_time)<=pd.Timestamp(a['captured_at'])).all(),
          'wrong source date')
    keys = ['code6','source_update_time','open_price','high_price','low_price','prev_close_price','last_price']
    return x[keys], dict(captured_at=a['captured_at'], auction=auction['status'],
                         reason=auction['reason'], auction_sha256=sha(raw), **ptr)


WINDOWS = [('0930_0935',5),('0935_0940',5),('0940_0945',5),('0945_1030',45),('1300_1315',15)]


def stages(state, pool):
    base = state/'stage/raw'
    entries = json.loads((base/'latest.json').read_bytes())['entries']
    frames, evidence = [], []
    for window, count in WINDOWS:
        key = 'STAGE_'+window
        ptr = entries['20261216/'+key+'/A_SHARE']
        prefix = 'runs/20261216/A_SHARE_1MIN_'+key
        raw,m,r = [verified(base,ptr,k,prefix,True) for k in ('artifact','manifest','receipt')]
        m,r = json.loads(m),json.loads(r)
        check(all(o['market']=='A_SHARE' and o['trade_date']=='20261216' and o['stage_id']==key and
                  o['run_id']==ptr['run_id'] and o['artifact_sha256']==sha(raw) for o in (ptr,m,r))
              and r['manifest_sha256']==ptr['manifest_sha256'], 'stage binding')
        x = pd.read_csv(io.BytesIO(raw),dtype={'trade_date':str})
        a,b = window.split('_')
        end = f'2026-12-16 {b[:2]}:{b[2:]}:00'
        start = f'2026-12-16 {a[:2]}:{int(a[2:])+1:02d}:00'
        check(len(x)==m['row_count'] and x.code.is_unique and x.trade_date.eq('20261216').all()
              and x.window_start.eq(start).all() and x.window_end.eq(end).all() and x.update_time.eq(end).all()
              and x.temporal_cutoff_safe.eq(True).all() and x.bar_count.eq(count).all(), 'window incomplete')
        x['ts_code'] = x.code.str[3:]+'.'+x.code.str[:2]
        frames.append(x.loc[x.ts_code.isin(pool.ts_code),['ts_code','open_price','high_price','low_price','last_price']])
        evidence.append({k:ptr[k] for k in ('stage_id','status','run_id','artifact_sha256',
                          'manifest_sha256','receipt_sha256')} | {'batch_safe':m['temporal_cutoff_safe']})
    frames = pd.concat(frames)
    g = frames.groupby('ts_code')
    check(g.size().eq(len(WINDOWS)).all(),'unmatched windows')
    return g.agg(open_price=('open_price','first'),high_price=('high_price','max'),
                 low_price=('low_price','min'),last_price=('last_price','last')).reset_index(), evidence
