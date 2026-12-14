"""Explicit HK QFQ projection only. No fallback to unconstrained or quota APIs."""
import os,json,re,csv,sys,time,requests,hashlib
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit,parse_qs
from quotes import pool
import numpy as np

HK=ZoneInfo('Asia/Hong_Kong')
START='2026-01-01'
END='2026-12-11'
CODES={r['code'][3:]:r for r in pool()}
def check(code,start_date,end_date):
    if not (code in CODES and start_date==START and end_date==END):
        raise ValueError('outside HK card mandate')
def dates(ts):
    return [datetime.fromtimestamp(int(t),HK).date().isoformat() for t in ts]
def request(code,start_date=START,end_date=END):
    check(code,start_date,end_date)
    symbol=f'{int(code):04d}.HK'
    stamp=lambda d:int(datetime.fromisoformat(d).replace(tzinfo=HK).timestamp())
    params=dict(period1=str(stamp(start_date)),period2=str(stamp(end_date)+86400),
                interval='1d',events='div,splits',includeAdjustedClose='true')
    req=requests.Request('GET','https://query1.finance.yahoo.com/v8/finance/chart/'+symbol,
                         params=params,headers={'User-Agent':'Mozilla/5.0'}).prepare()
    url=urlsplit(req.url)
    if (url.hostname!='query1.finance.yahoo.com' or not url.path.endswith('/'+symbol)
        or parse_qs(url.query)!={k:[v] for k,v in params.items()}
        or (params['period1'],params['period2'])!=('1767196800','1797004800')):
        raise ValueError('wire request')
    return symbol,req
def get(code,meta):
    symbol,req=request(code)
    meta.update(request=req.url,start_date=START,end_date=END,
        requested_at=datetime.now(HK).isoformat(),provider='Yahoo HK',market='HK',basis='D1_REBASED_ADJCLOSE')
    with requests.Session() as session:
        r=session.send(req,timeout=(4,14),allow_redirects=False)
    meta.update(http=r.status_code,bytes=len(r.content),sha256=hashlib.sha256(r.content).hexdigest())
    r.raise_for_status()
    doc=r.json()['chart']['result'][0]
    ds=dates(doc['timestamp'])
    events=doc.get('events',{})
    action=[(kind,dates([r['date']])[0]) for kind,o in events.items() for r in o.values()]
    all_dates=ds+[t for k,t in action]
    meta.update(first=min(ds),last=max(ds),count=len(ds),events=action,
                outside=sum(not START<=x<=END for x in all_dates),
                n2025=sum(x.startswith('2025') for x in all_dates))
    if meta['outside']:raise RuntimeError('response outside window')
    if not(ds==sorted(set(ds)) and ds[-1]==END and len(ds)<=234 and
           doc['meta']['symbol']==symbol and doc['meta']['currency']=='HKD'):
        raise ValueError('identity/endpoint')
    ind=doc['indicators']
    v=ind['quote'][0]
    m=np.array([v[k] for k in ['open','high','low','close','volume']],float)
    adj=np.array(ind['adjclose'][0]['adjclose'],float)
    if m.shape!=(5,len(ds)) or len(adj)!=len(ds):raise ValueError('length')
    with np.errstate(invalid='ignore',divide='ignore'):
        ratio=adj/m[3]
        ratio=ratio/ratio[-1]
    meta['nonidentity']=int(np.count_nonzero(abs(ratio-1)>1e-5))
    if not np.isfinite(m[3,-1]) or abs(m[3,-1]-float(CODES[code]['d1_close_hkd']))>.00051:
        raise ValueError('D1 mismatch')
    m[:4]*=ratio
    return ds,m,ratio
