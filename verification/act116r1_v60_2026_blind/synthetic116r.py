"""No real economic input. Check exact owner codec and full formal result shape."""
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from datetime import date,timedelta
from io import BytesIO
from struct import pack_into
from types import SimpleNamespace
from zipfile import ZipFile
import gzip
import json

import numpy as np

import authority116r as src
import eval116r as ev
import market116r as market
import report116r as rep


def g4_example():
    d=20261027
    z=BytesIO()
    with ZipFile(z,"w") as archive:
        for m,sym in (("sh","600001"),("sz","301139"),("bj","920000")):
            code=bytearray(150)
            code[:6]=sym.encode("ascii")
            code[40:44]=b"TEST"
            row=bytearray(512)
            pack_into("<d",row,4,10.)
            pack_into("<4d",row,12,10.,11.,9.,10.25)
            pack_into("<Q",row,56,1000)
            pack_into("<d",row,72,10250.)
            archive.writestr(f"{m}261027.cod",code)
            archive.writestr(f"{m}261027.md1",row)
    parse=market.owner_g4_parser(src.G4_CODE.read_bytes())
    found,info=parse(z.getvalue(),d)
    assert sorted(found)==[(0,"301139"),(1,"600001"),(2,"920000")]
    assert len(info["members"])==6 and info["priced_counts"]=={"sh":1,"sz":1,"bj":1}
    for raw,lineage,vol in found.values():
        row=market.g4_codec(raw,d,vol)
        assert market.FORMAT.unpack(row)==(d,1000,1100,900,1025,10250.,1000,0)
        assert lineage["source_kind"]=="TDX_OFFICIAL_G4DAY" and lineage["target_date"]==d
        assert market.g4_codec(raw,d+1,vol) is None and market.g4_codec(dict(raw,low=12.),d,vol) is None
    return len(found)


def causal_example():
    _,k,_=src.old.past.parser()
    count=812
    calendar=[date(2018,1,2)+timedelta(days=i) for i in range(1300)]
    dates=np.array([int(d.strftime("%Y%m%d")) for d in calendar if d.weekday()<5][:count],dtype=np.int32)
    assert len(dates)==count
    rows=[]
    for i,d in enumerate(dates):
        close=1000+i%11+i//9
        rows.append(market.FORMAT.pack(int(d),close-3,close+12,close-13,close,1.e8+i*1.e5,100000+i,0))
    raw=np.frombuffer(b"".join(rows),dtype=k.NATIVE)
    alt=raw.copy()
    alt["close"][-1]+=8
    alt["amount"][-1]*=3.
    alt["volume"][-1]*=3
    e={"code":"000001.SZ","board":"MAIN"}
    args=(k,dates,np.array([d.toordinal() for d in calendar if d.weekday()<5][:count]),())
    market.frozen.CTX.update(src=k,dates=dates,ordinals=args[2],actions={})
    a,b=(market.features(e,v,*args) for v in (raw,alt))
    for key in a[1]:
        np.testing.assert_array_equal(a[1][key][:-1],b[1][key][:-1])
    for key in a[2]:
        np.testing.assert_array_equal(a[2][key][:-1],b[2][key][:-1])
    assert [x for x in a[3] if x[0]<count-1]==[x for x in b[3] if x[0]<count-1]
    np.testing.assert_array_equal(a[4][:-1],b[4][:-1])
    assert a[1]["close"][-1]!=b[1]["close"][-1]
    return count-1


def trade_example():
    dates=np.array([20260000+m*100+d for m in range(1,12) for d in range(5,13)]+
                    [20261127,20261130,20261201,20261202,20261203])
    n=len(dates)
    k=5
    mat=np.full((k,n),10.)
    op=mat.copy()
    op[:,5]=[9.,10.2,10.3,10.,10.]
    hi=np.maximum(mat,op)+.15
    lo=np.minimum(mat,op)-.15
    close=mat+.001*np.arange(n)
    close[:,4]=10.
    ok=np.ones((k,n),bool)
    missing=np.zeros((k,n),bool)
    missing[4,[5,n-2]]=True
    ok[missing]=False
    one=np.zeros_like(ok)
    sell=ok.copy()
    sell[4,n-5:]=False
    t=SimpleNamespace(op=op,hi=hi,low=lo,cl=close,valid=ok,n=n,size=k,
         board=np.arange(k),codes=np.array(["000001.SZ","300750.SZ","688981.SH","920000.BJ","777777.SZ"]),
         dates=dates,locked_up=one,unknown_one_limit=one,
         next_sell=np.minimum.accumulate(np.where(sell,np.arange(n),n)[:,::-1],axis=1)[:,::-1])
    ratio=ev.fixed.opening_ratio(t)
    buck=ev.fixed.gap_bucket(ratio)
    assert buck[:,4].tolist()==[0,3,4,3,-1]
    raw=ev.market_states(t,3,missing)
    assert ev.gate(raw,buck,"CAP")[0][:,4].tolist()==[0,0,7,0,9]
    assert ev.gate(raw,buck,"NO_CHASE")[0][:,4].tolist()==[6,0,7,0,9]
    assert raw[0][4,n-5]==10 and raw[0][4,n-4]==5 and raw[0][4,n-1]==4
    picks={d:(np.arange(k),-1.-np.arange(k,dtype=float)) for d in range(n)}
    z=ev.evaluate(t,{key:picks for key in ev.ARM},picks,np.tile(np.arange(1,6),n)[:n],0,missing)
    assert len(z["cells"]["40"])==len(z["cells"]["0"])==54
    assert len(rep.rows(z))==12 and z["same_day_buy_sell_count"]==0
    assert z["G2_tail_top5"][ev.ARM[0]][20261203][-1]["entry_and_H5_state"]=="RIGHT_CENSORED_ENTRY"
    stress=next(c["A2_worst_case"] for c in z["cells"]["40"] if c["H"]==3 and c["pool"]=="ALL")
    assert stress["affected_entered_censored"]>0 and np.isclose(stress["entered_censored_shock_max"],.30)
    count=dict(roster=5,BJ=1,CAS_DEC3=2,CAS_EARLIER=1,A1_valid_bars=1,A1_known_zero_volume=0,A2_symbol_dates=2)
    z.update(coverage=count,G0="SYNTHETIC",date_index=dates.tolist(),
      unmatured=dict(overlapping_40bp_cell_sum=1,ALL_40bp_across_arm_and_H=1,
                     ALL_40bp_target_beyond=1,ALL_40bp_due_unsettled=0))
    packed,md=rep.pack(z)
    assert json.loads(gzip.decompress(packed))["coverage"]==count and "SYNTHETIC" in md.decode()
    assert rep.pack(json.loads(gzip.decompress(packed)))==(packed,md)
    return dict(complete_grid_40_and_0=108,recovery_pack_bytes=len(packed),rollforward_a2_stress=True)


def worker_probe():
    return [int(market.CTX["dates"][0]),market.CTX["k"].CUT,len(market.CTX["events"])]


def exercise(allowed):
    with ProcessPoolExecutor(max_workers=1,mp_context=get_context("spawn"),
                             initializer=market.init,initargs=([20180102],{},{},allowed,set(),True)) as pool:
        assert pool.submit(worker_probe).result(timeout=25)==[20180102,src.CUT,0]
    return dict(guarded_spawn_worker=True,owner_G4_real_parser_priced_markets=g4_example(),frozen_prefix_days=causal_example(),**trade_example())
