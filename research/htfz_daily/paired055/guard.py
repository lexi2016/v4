"""HTFZ-055. Python-only opens + in-memory Arrow projections, no external sources."""
import sys,os,io,hashlib,json,atexit,re
from datetime import datetime
from pathlib import Path
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
pa.set_cpu_count(2)
pa.set_io_thread_count(1)
Z=Path(os.environ['Z']).resolve(strict=True)
BASE=Path(os.environ['DATA']).resolve(strict=True)
SRC=Path(__file__).resolve().parent
CORE=Path(os.environ['CORE']).resolve(strict=True)
H=Z.parents[1]
assert H.name=='HTFZ' and H in BASE.parents and H in CORE.parents
assert BASE.name=='pure_year_data' and Z.parent.name=='03_ISOLATED_STAGING'
assert CORE.name=='HTFZ_041_CORE_198.csv' and Z!=BASE
stage=Path(sys.argv[0]).stem
keys=['quotes','market_value','status','names']
pins=['e84e949fb0d4639da247e6ecbf8e11a877226bc439c666d1594a2411ebb772da',
      '51d33fd55a93f72bf1cbaa058f994e4b16e2a7e6db913274ff966299d69ea0d9',
      '6c1d1d231f377c95e06fde9e1d168e9263f55216707a44fb89b72f6af771c005',
      'cfdd3730f44a0168aac5c7c427f9e81b11a1234759317560764fc26d3bb2bb50']
inputs={BASE/(k+'_2026.parquet'):sha for k,sha in zip(keys,pins)}
if stage=='evaluate':
    inputs[CORE]='9aabd24020bae1c730a49fe6909a677aaf4b37794c26f5fa408cf9e2ff9e9d1d'
audit=dict(stage=stage,files={},denied=[],synthetic=[],started=datetime.now().astimezone().isoformat())
runtime=[Path(p).resolve() for p in (sys.prefix,sys.base_prefix,'/usr/lib','/usr/share','/System/Library')]
def hook(event,args):
    if event in {'socket.connect','subprocess.Popen','os.system','os.spawn','os.posix_spawn'}:
        audit['denied'].append(event)
        raise PermissionError(event)
    if event!='open':
        return
    f,mode,flags=args
    if isinstance(f,int):
        return
    p=Path(os.path.realpath(os.fsdecode(f)))
    if p.parent==Z:
        return
    if not flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC):
        if p in inputs:
            audit['files'].setdefault(p.name,dict(opens=0))['opens']+=1
            return
        if p.parent==SRC and p.suffix in ('.py','.md'):
            return
        if any(v in p.parents for v in runtime) or str(p) in ('/dev/null','/private/etc/localtime','/usr/share/zoneinfo/Asia/Shanghai'):
            return
    if p.parent==Z/'fictitious' and p.name in {'SLICE_LE_2021_3523','year_2022','year_2023','year_2024','year_2025','VAL12','VAULT','V4','QGQM','HKC'}:
        audit['synthetic'].append(p.name)
    else:
        audit['denied'].append(p.name)
    raise PermissionError('outside 055 whitelist: '+p.name)
sys.addaudithook(hook)

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def write(name,data):
    with (Z/name).open('x') as f:
        json.dump(data,f,ensure_ascii=False,allow_nan=False,indent=2)

def csv(name,frame):
    frame.to_csv(Z/(name+'.csv'),index=False,encoding='utf-8-sig',mode='x')

def finish():
    audit['finished']=datetime.now().astimezone().isoformat()
    audit['forbidden_source_opens']=0
    audit['forbidden_source_bytes']=0
    write('audit_'+stage+'_'+str(os.getpid())+'.json',audit)

atexit.register(finish)
for n in ('SLICE_LE_2021_3523','year_2022','year_2023','year_2024','year_2025','VAL12','VAULT','V4','QGQM','HKC'):
    try:
        open(Z/'fictitious'/n,'rb')
    except PermissionError:
        continue
    raise AssertionError('guard failed')
assert len(audit['synthetic'])==10

def verified(p):
    assert p in inputs and not p.is_symlink() and p.stat().st_nlink==1
    data=p.read_bytes()
    sig=hashlib.sha256(data).hexdigest()
    assert sig==inputs[p],p.name
    audit['files'][p.name].update(bytes=len(data),sha256=sig)
    return io.BytesIO(data)

def table(k,columns):
    p=BASE/(k+'_2026.parquet')
    data=verified(p)
    t=pq.ParquetFile(data).read(columns=columns,use_threads=False).to_pandas()
    assert list(t.columns)==columns
    if 'trade_date' in t:
        t.trade_date=t.trade_date.astype(str)
        assert t.trade_date.between('20260105','20261215').all()
    audit['files'][p.name].update(rows=len(t),columns=columns)
    return t

if __name__=='__main__':
    for p in inputs:
        f=pq.ParquetFile(verified(p))
        print(p.name,f.metadata.num_rows,f.schema.names)
    print('canary',len(audit['synthetic']),audit['denied'])
