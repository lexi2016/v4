"""Only the pinned HK Connect codes. Store no duplicate daily panel."""
import os,re,json,hashlib,time,sys,requests,concurrent.futures
from pathlib import Path
from decimal import Decimal
from datetime import datetime,timezone,timedelta
import numpy as np
def sha(b):return hashlib.sha256(b).hexdigest()
def pool():
    raw=Path(os.environ['POOL']).read_bytes()
    assert sha(raw)=='4d02c195349ea416094b8fe636598373df9c8b04e27d3e26ed57c4fd733e622a'
    d=json.loads(raw)
    assert d['pool_id']=='hkconnect_d1_top100' and d['target_date']=='20261214' and d['signal_date']=='20261211'
    rows=d['rows']
    assert len(rows)==len(set(x['code'] for x in rows))==100
    assert all(re.fullmatch('HK[.]\\d{5}',r['code']) and r['market']=='HK' for r in rows)
    return rows
def get(r,kind):
    code=r['code'][3:]
    assert r['market']=='HK' and re.fullmatch('[0-9]{5}',code)
    url='https://web.ifzq.gtimg.cn/appstock/app/'+('hkfqkline' if kind else 'fqkline')+'/get'
    for trial in range(3):
        try:
            x=requests.get(url,params={'param':f'hk{code},day,2026-03-01,2026-12-11,180,{kind}'},
                           timeout=(4,10),allow_redirects=False)
            x.raise_for_status()
            d=x.json()['data']['hk'+code]
            k=kind+'day' if kind+'day' in d else 'day'
            bars=[line[:6] for line in d[k]]
            days=[b[0] for b in bars]
            if not (days==sorted(set(days)) and 0<len(days)<=180 and '2026-01-01'<=days[0]<=days[-1]<='2026-12-11'):
                raise RuntimeError('date guard')
            return bars,k,sha(json.dumps(bars,separators=(',',':')).encode()),x.url
        except (ValueError,TypeError,KeyError,IndexError,requests.RequestException):
            if trial==2:raise
            time.sleep(1+trial)
