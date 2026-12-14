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
    raise RuntimeError("R01 acquisition retired in R02. Use the pool-bound bounded.request interface.")
