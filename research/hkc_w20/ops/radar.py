"""HK032 research outbox. No manual date override, trading, Drive or scheduler calls."""
import csv, hashlib, io, json, os, re, sys, tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from html import unescape
from types import SimpleNamespace
ROOT = Path(__file__).resolve().parent
LIB = Path.home() / 'Library/Application Support'
APP = LIB / 'com.lexi.hk057.track-b'
STATE = LIB / 'com.lexi.v35.local/state'
CACHE = LIB / 'com.lexi.hk050.local/panels/HK050_ROLLING_CACHE_2026.parquet'
sys.path[:0] = [str(ROOT), str(ROOT/'vendor'), str(APP/'app'),
                str(Path.home()/'Desktop/学习/02_本地AI与助手/tools')]
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import hk032_features as f
import v5_hk_catalyst_sources as v5
from hk057_official_evidence import official_sfc
from hk_premarket_independent_merger import RADAR_HEADER, read_radar

def require(ok, message):
    if not ok:
        raise ValueError(message)

def sha(b):
    return hashlib.sha256(b).hexdigest()

# HK057 owns the securities session file. HK Connect eligibility is a separate check.
CALENDAR = APP/'app/hkex_sessions_2026_2027.json'
CAL_SHA = '2f6dc7cb1907dcd8a88352a637253d16bde0e5c33be6eb26fc3bd684823811fb'
FIRST = date(2026,12,15)
LAST = date(2027,12,31)

def sessions():
    require(CALENDAR.is_file() and not CALENDAR.is_symlink(),'no HK calendar')
    raw=CALENDAR.read_bytes()
    require(sha(raw)==CAL_SHA,'calendar differs from reviewed HK057 authority')
    data=json.loads(raw)
    days=[date.fromisoformat(x) for x in data['session_dates']]
    require(data['covered_through']==LAST.isoformat() and days==sorted(set(days))
            and days[-1]==LAST and all(d.weekday()<5 for d in days),'invalid session range')
    return days

def window(target):
    require(FIRST<=target<=LAST,'unsupported radar date')
    days=sessions()
    if target not in days:return None
    if target.year==2026:
        w=v5.window_for(target)
        require(w is None or w.previous==days[days.index(target)-1],'calendar mismatch')
        return w
    prev=days[days.index(target)-1]
    return v5.Window(target,prev,datetime.combine(prev,time(16),v5.HKT),
                     datetime.combine(target,time(8,30),v5.HKT),
                     datetime.combine(target,time(8,39),v5.HKT))

def southbound_event(target):
    from hk057_official_evidence import official_event_calendar
    event=official_event_calendar(target)
    require(event.get('status')=='VERIFIED' and event.get('target_date')==target.isoformat()
            and re.fullmatch('[0-9a-f]{64}',event.get('source_sha256','')) and
            isinstance(event.get('events'),list),'unverified HKEX date events')
    for e in event['events']:
        name=e['name'].lower()
        if 'southbound' in name or 'stock connect' in name:
            if 'trading is closed' in name:return 'CLOSED',event['source_sha256']
            if 'settlement' not in name:raise ValueError('ambiguous connect calendar event')
    # Not affirmative permission. Both official buy rosters must still carry the exact session.
    return 'CHECK_DATED_ROSTERS',event['source_sha256']

def snapshot(day, close, pins):
    stamp = day.strftime('%Y%m%d')
    require(date(2026,1,1) <= day <= LAST, 'year')
    path = STATE / (f'data/hkconnect_close_snapshots/{stamp}.json' if close else
                    f'research_panel_daily/receipts/hk-{stamp}.json')
    require(path.is_file() and not path.is_symlink(), 'no same-day receipt '+stamp)
    raw = path.read_bytes()
    pins[path.name] = sha(raw)
    doc = json.loads(raw)
    require(doc['status']=='READY', 'not ready')
    if close:
        require(doc['trade_date']==stamp and doc['coverage_ratio']==1, 'close coverage')
        source = 'FUTU_FULL_HKCONNECT_CLOSE_SNAPSHOT'
    else:
        require(doc['lane']=='HK' and doc['target_date']==stamp, 'HK date')
        source = 'FUTU_HKCONNECT_SNAPSHOT'
    result = {}
    for r in doc['rows']:
        k = r['code']
        require(re.fullmatch(r'HK[.][0-9]{5}',k) and k not in result and
                r['source']==source and r['trade_date']==stamp, 'bad receipt row')
        result[k] = r
    require(result, 'empty')
    return result

def exchange(body, day, active_codes):
    raw = body.decode('latin1')
    require('DATE: '+day.strftime('%d %b %Y (%A)').upper() in raw[:5000], 'HKEX date')
    q = re.search(r'(?is)<a name\s*=\s*"quotations"\s*>QUOTATIONS</a>(.*?)<a name\s*=\s*"sales_all"', raw)
    require(q, 'HKEX quotations')
    lines = unescape(re.sub(r'<[^>]+>', '', q.group(1))).splitlines()
    active = {}
    row_head = re.compile(r'^\s*[*#@+]?\s*(\d{1,5})\s+.+?\s+(HKD|USD|CNY|RMB)\s+(.+)$')
    for i, text in enumerate(lines[:-1]):
        match = row_head.fullmatch(text)
        if not match:
            continue
        raw_code, currency, data = match.groups()
        code = raw_code.zfill(5)
        if code not in active_codes:
            continue
        require(code not in active, 'duplicate HKEX row')
        entry = {'currency': currency, 'suspended': any(v in data for v in ('TRADING SUSPENDED', 'TRADING HALTED'))}
        if not entry['suspended']:
            fields = lines[i + 1].replace(',', '').split()
            amount = fields[-1] if len(fields) == 4 else None
            if amount and amount.isdigit() and re.fullmatch(r'\d+\.\d+|\d+', fields[0]):
                entry['close'] = float(fields[0])
                entry['amount'] = int(amount)
        active[code] = entry
    return active

def panel(w, roster, sf, pins, body):
    pins['hkex_close'] = sha(body)
    hkex = exchange(body,w.previous,roster)

    require(date(2026,12,9)<=w.previous<w.target<=LAST and sf['as_of_date']==w.target.isoformat()
            and sf['coverage_through']==sf['as_of_date'] and sf['notices'], 'wrong SFC vintage')
    codes = np.array(sorted('HK.'+k for k in roster))
    require(len(codes)>0 and all(re.fullmatch(r'HK[.][0-9]{5}', k) for k in codes),'scope')
    fields = ['open','high','low','close','volume','amount_hkd']
    require(not CACHE.is_symlink(), 'cache link')
    with CACHE.open('rb') as stream:
        pf = pq.ParquetFile(stream)
        j = pf.schema_arrow.names.index('date')
        for i in range(pf.num_row_groups):
            s = pf.metadata.row_group(i).column(j).statistics
            require(s and s.has_min_max and not s.null_count and
                    '2026-01-01'<=s.min<=s.max<=w.previous.isoformat(),'unbounded cache')
        df = pf.read(columns=['date','code',*fields]).to_pandas()
    require(df.code.str.fullmatch(r'HK[.][0-9]{5}').all(),'non-HK cache')
    df = df[df.code.isin(codes) & (df.date<='2026-12-08')]
    require(df.date.max()=='2026-12-08' and df.date.nunique()>=150,'short cache')
    pins['hk050_projection'] = sha(pd.util.hash_pandas_object(df,index=False).values.tobytes())
    daily = []
    day = date(2026,12,9)
    openings=set(sessions())
    while day<=w.previous:
        if day in openings:
            rows = snapshot(day,False,pins)
            for k in codes:
                if k in rows:
                    r = rows[k]
                    daily.append([day.isoformat(),k,*[r[x] for x in fields[:-1]],r['turnover']])
        day += timedelta(days=1)
    close = snapshot(w.previous,True,pins)
    active = {}
    for k in codes:
        if k in rows and k in close:
            a,b = rows[k],close[k]
            if a['volume']>0 and a['turnover']>0 and b['amount']>0 and b['name'].strip():
                require(abs(a['close']-b['close'])<.00051,'D1 disagreement '+k)
                quote = hkex.get(k[3:],{})
                if (quote.get('currency')=='HKD' and quote.get('suspended') is False
                        and quote.get('amount',0)>0 and quote['close']==b['close']
                        and abs(b['amount']-quote['amount'])<=max(2,quote['amount']*1e-6)
                        and abs(a['turnover']-quote['amount'])<=max(2,quote['amount']*1e-6)):
                    active[k] = b['name']
    require(len(active)>=.95*len(codes),'D1 coverage')
    df = pd.concat([df,pd.DataFrame(daily,columns=['date','code',*fields])],ignore_index=True)
    require(not df.duplicated(['date','code']).any(),'duplicate HK bar')
    days = np.array(sorted(df.date.unique()))
    require(days[-1]==w.previous.isoformat(),'missing D1')
    cube = np.stack([df.pivot(index='date',columns='code',values=x).reindex(index=days,columns=codes)
                     .to_numpy(dtype=np.float32) for x in fields])
    bars,_ = f.normalize_bars(cube)
    deny = f.deny_from_notices(days,codes,sf['notices'],w.target.isoformat())
    deny[-1] |= np.isin(codes,['HK.'+r['code'] for r in sf['notices']])
    return SimpleNamespace(bars=bars,days=days,codes=codes,valid=f.valid_trade_mask(*bars),
                           deny=deny,old=f,service=np.arange(len(days))),active

def score(p, active, weights):
    import lightgbm as lgb
    model = json.loads((ROOT/'model.json').read_bytes())
    q = f.build(p,f,exact_date_codes=set(active))
    ix = np.arange(q.starts[-2],q.starts[-1])
    columns = [k+'_'+suffix for suffix in ('rank_pct','zscore') for k in f.RAW]
    keep = [i for i in range(len(columns)) if f.RAW[i%len(f.RAW)] not in ('market_breadth','market_index_ma60')]
    require([columns[i] for i in keep]==model['feature_names'] and len(keep)==80,'feature order')
    x = np.ascontiguousarray(q.x[ix][:,keep])
    def probability(head):
        prob = []
        for seed in (17,42,2026):
            key = f'FULL_DEV_{head}_{seed}.lgb'
            raw = (weights/key).read_bytes()
            require(sha(raw)==model['weights_sha256'][key],'weight SHA')
            booster = lgb.Booster(model_str=raw.decode())
            require(booster.num_feature()==80,'feature count')
            prob.append(booster.predict(x,num_threads=2))
        return np.mean(prob,axis=0)
    scores = probability('SURGE')*np.maximum(0,1-1.5*probability('NUKE'))
    require(np.isfinite(scores).all() and np.all((scores>=0)&(scores<=1)), 'invalid probabilities')
    picks = []
    for i,s in zip(ix,scores):
        k = p.codes[q.cs[i]]
        if q.pools[i,0] and q.close_t[i]>=2 and s>0 and k in active and not p.deny[-1,q.cs[i]]:
            picks.append((float(s),str(k),active[k]))
    require(len(picks)>=5,'insufficient radar')
    return sorted(picks,key=lambda r:(-r[0],r[1]))[:5]

def allowed(now):
    return FIRST<=now.date()<=LAST and time(8,31)<=now.time()<time(8,39)

def render(picks, now, w):
    require(now.date()==w.target and w.cutoff<=now<w.deadline, 'radar time')
    out = io.StringIO()
    writer = csv.writer(out,lineterminator='\n')
    writer.writerow(RADAR_HEADER)
    for score_,k,name in picks:
        writer.writerow([k[3:]+'.HK',name,'HK_PFT_V4','HK032_MONSTER_RADAR',f'{score_:.6f}',now.isoformat()])
    data = out.getvalue().encode()
    require(len(read_radar(data,w.deadline))==5, 'radar shape')
    return data

def publish(directory,w,data,clock):
    require(directory.is_dir() and not directory.is_symlink(),'unsafe directory')
    target = directory/f'LINE_HK_PREMARKET_{w.stamp}.csv'
    with tempfile.NamedTemporaryFile(dir=directory) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        now = clock()
        require(now.date()==w.target and allowed(now) and now<w.deadline,'late radar')
        os.link(tmp.name,target)
    return target

def now_hkt():
    return datetime.now(v5.HKT)

def main():
    now = now_hkt()
    if not allowed(now):
        print('OUTSIDE_WINDOW')
        return
    w = window(now.date())
    if not w:
        print('CLOSED')
        return
    event_pin=None
    if w.target.year==2027:
        decision,event_pin=southbound_event(w.target)
        if decision=='CLOSED':
            print('SOUTHBOUND_CLOSED',w.stamp,event_pin,flush=True)
            return
    deadline = w.deadline-timedelta(seconds=30)
    raw = v5._sse(deadline)
    pages,diag = v5._szse(w.target,deadline)
    roster,proof = v5.roster(raw,pages,w.target)
    sf = official_sfc(w.target)
    pins = {}
    url = f'https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{w.previous:%y%m%d}e.htm'
    body = v5.get_bytes(url,referer='https://www.hkex.com.hk/',limit=48000000,deadline=deadline)
    p, active = panel(w,roster,sf,pins,body)
    picks = score(p,active,ROOT/'weights')
    data = render(picks,now_hkt(),w)
    receipt = dict(calendar=CAL_SHA,connect_event=event_pin,target=w.stamp,previous=str(w.previous),source=proof,pages=diag,
                   sfc=sf['source_sha256'],pins=pins,eligible=len(active),sha256=sha(data),
                   RESEARCH_ONLY=True,production_allowed=False,orders_sent=False,FIT=0)
    path = publish(APP/'upstream',w,data,now_hkt)
    print(json.dumps(dict(receipt,filename=path.name,arrival=now_hkt().isoformat())),flush=True)

if __name__=='__main__':
    main()
