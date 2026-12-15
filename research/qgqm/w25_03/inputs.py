"""Frozen W25-02A loader and W25-01B reference. Isolated research branch only."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import hashlib
import sys
import json
import numpy as np
import pandas as pd
from structure import segment

HERE=Path(__file__).resolve().parent
PRIOR=HERE.parent/'w25_02a'
DIGEST={'frozen.py':'f8457a6b480316993eeecbc474054c99d4d4f3f52fd1b1702e0b76986a962f54',
        'fixed.py':'e3812bf5d513016c0dbf3097569a3f80d0387f29e24662f7982d56ed027f0543',
        'pins.json':'36fd30d8fb2e41f4bc39b810cc9fb9028b5c5cc15c10c2b869a12ed7f57a4e6a',
        'portfolio.py':'20361721b1bdd88820e8619f83b74ab5c2796de12afb386c556f4d571523d5ea',
        'evidence.py':'b18a2bbf731c015c3c9600ab9afe7f39ca4aa0498443d7b1da06a02d38851ab7',
        'proxy_detail.py':'2ec54b8e4bae9a300544e4e43d627d5126ddad86e3838fb943c44d2f24ffce4d'}
for k,v in DIGEST.items():
    if hashlib.sha256((PRIOR/k).read_bytes()).hexdigest()!=v:
        raise ValueError(k)
sys.path.insert(0,str(PRIOR))
import frozen
from frozen import require,sha

CASES={'002390.SZ':'2015-02-04','300053.SZ':'2014-01-14','600355.SH':'2014-09-29','600422.SH':'2015-12-18'}


def dump(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False,
                               default=lambda v:v.item())+'\n')


def dataset(m,c):
    hf=m.hf[c]
    parts,jumps=m.new.split_causal_segments(hf,m.op)
    require(jumps==0,'unexpected price discontinuity')
    history=pd.concat([segment(m,s) for s in parts if len(s['dates'])>1])
    require(history.index.is_unique and history.index.is_monotonic_increasing,'not unique')
    z,_=m.new.build_sleeve_template(hf,m.cal,c,m.op,m.ledger)
    ref=m.new.route_dna2_sleeve(z,m.dna[c][1])
    base=m.new.route_dna2_sleeve(z,np.zeros((len(m.cal),4)))
    d=history.reindex(m.cal)
    require(np.all(d.ca.isna().to_numpy()==base.is_halt),'unexpected missing session')
    np.testing.assert_equal(d.ca.to_numpy(),base.close_adj)
    require(not d.unified.eq(True).to_numpy()[base.is_halt].any(),'suspension signal')
    native=replace(base,runner_ok=d.runner_ok.eq(True).to_numpy(),runner_break=d.runner_break.eq(True).to_numpy(),
                   white_break=d.ca.lt(d.wl).to_numpy())
    return SimpleNamespace(hist=history,frame=d,b1=base,w25=ref,native=native,
                           raw=d.kind.fillna('NONE').ne('NONE').to_numpy(),
                           common=d.unified.eq(True).to_numpy(),
                           kind=d.kind.fillna('NONE').to_numpy(object),anchor=d.anchor.to_numpy(float))


def sleeve(item,on):
    require((~on|item.raw).all() and np.all(item.anchor[on]>0),'invalid decision')
    return replace(item.native,entry_signal=on,entry_type=np.where(on,item.kind,'NONE'),
                   stop_anchor_px=np.where(on,item.anchor,np.nan))


def check_links(f):
    for d,r in f[f.b2_ok|f.b3_ok].iterrows():
        b1,b2=f.loc[r.b1],f.loc[r.b2]
        require(r.b1<r.b2 and b1.b1_ok and b2.b2_ok and b2.b1==r.b1,'orphan confirmation')
        require(1<=f.index.get_loc(r.b2)-f.index.get_loc(r.b1)<=3,'B2 clock')
        if r.b3_ok:
            require(r.b2<d and 1<=f.index.get_loc(d)-f.index.get_loc(r.b2)<=3,'B3 clock')
    require((f.loc[f.b1_ok,'fuel']!='').all(),'unanchored B1')


def canary(m,c,item):
    check_links(item.hist)
    # Recompute physical prefixes, including selected signal days and two other dates.
    checks=[]
    for d in (CASES[c],'2015-06-30','2016-11-15'):
        hf=m.hf[c]
        segs,_=m.new.split_causal_segments(hf[hf.date<=d].copy(),m.op)
        s=segs[-1]
        if len(s['dates'])<120:
            continue
        partial=segment(m,s)
        pd.testing.assert_frame_equal(partial.iloc[118:],item.hist.loc[partial.index[118:]],check_exact=True)
        checks.append(s['dates'][-1])
    require(CASES[c] in checks,'case unavailable')
    frozen.check_sleeve(m,item.w25,'25')
    return checks
