"""Read only frozen A-share research inputs. No production imports."""
import ast, hashlib, json, os, sys
from pathlib import Path as P
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

pa.set_cpu_count(2)
pa.set_io_thread_count(2)
HERE=P(__file__).resolve().parent
ROOT=HERE.parent
def one(pattern):
    p,=ROOT.glob(pattern)
    return p
def sha(p):
    with P(p).open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()
def read(p):
    return json.loads(P(p).read_bytes())
pins={}
def pin(p,digest):
    p=P(p)
    if not digest or sha(p)!=digest:
        raise ValueError('SHA mismatch '+p.name)
    pins[str(p)]=digest
    return p
def bundle(folder,h):
    m=pd.read_csv(pin(folder/'MANIFEST.tsv',h),sep='\t').set_index('absolute_path')
    return lambda key:pin(folder/key,m.loc[str(folder/key),'sha256'])
def extract(path,names,env):
    nodes=[n for n in ast.parse(path.read_text()).body if isinstance(n,ast.FunctionDef) and n.name in names]
    assert len(nodes)==len(names)
    exec(compile(ast.Module(nodes,type_ignores=[]),str(path),'exec'),env)
def dump(path,obj):
    with P(path).open('x') as f:
        json.dump(obj,f,ensure_ascii=False,indent=2,allow_nan=False,default=lambda o:o.item())
        f.write('\n')
def budget(x):
    if x.empty or not x.groupby(['date','leg']).size().eq(5).all():
        raise ValueError('incomplete leg')
    if not x[['S','W','K']].isin([0,1]).all().all():
        raise ValueError('score')
    score=x[['S','W','K']].sum(axis=1)
    rank=score.groupby([x.date,x.leg]).rank(method='average',ascending=False)
    return (1+(3-rank)*.2).round(8).where(x.leg.eq('B'),1.)
def factors(x,arm):
    if arm=='Base':
        return pd.Series(1.,index=x.index)
    w=budget(x)
    if arm=='B_only':
        return w
    flag={'A':x.false_floor,'B':x.no_shrink,'U':x.false_floor|x.no_shrink}[arm]
    hit=flag & x.leg.eq('B')
    raw=w.where(~hit,w*.7)
    return raw*5/raw.groupby([x.date,x.leg]).transform('sum')
if not __debug__ or not sys.dont_write_bytecode or P.cwd()!=HERE:
    raise RuntimeError('use run.zsh from the isolated research folder')
g=one('V4_W12_R09G_DUAL_STRUCTURE_*')/'corrected'
G=bundle(g,'5739f388f519e7c143066fed3d0ca3fc84f65dadbba5a21b8471b82e9d5d9584')
U=bundle(one('V4_W12_INDEPENDENT_THREE_CHALLENGERS_*'),'80ef17d80ca9cfacbaff3dcc4248167e97bbf668c45dc1f9aa915defacd97e65')
