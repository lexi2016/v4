"""Only synthetic economic evidence can execute in the pre-open phase."""
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from types import SimpleNamespace
import gzip
import json

import numpy as np

import authority117 as src
import eval117 as ev
import market117 as market
import report117 as rep
import signals117 as sig


def worker_check():
    return int(market.CTX["dates"][0]),market.CTX["k"].CUT


def panel():
    dates=np.array([y*10000+100+j for y in (2015,2016,2017,2018,2019,2020,2021,2022,2023,2024,2025)
                    for j in range(5,18)]+[20251230,20251231],dtype=np.int32)
    n=len(dates)
    k=5
    m=10.+.025*np.tile(np.arange(n,dtype=float),(k,1))
    v=np.ones((k,n),bool)
    allow_sell=v.copy()
    allow_sell[0,11:13]=False
    allow_sell[0,-4:]=False
    v[1,7]=False
    locked=np.zeros_like(v)
    locked[2,7]=True
    y=SimpleNamespace(size=k,n=n,dates=dates,codes=np.array(["000001.SZ","300750.SZ","688981.SH","920000.BJ","600001.SH"]),
         vol=m*1.e7,volume=m*1.e7,amount=np.full(m.shape,200_000_000.),
         op=m,cl=m+.10,hi=m+.15,low=m-.20,age=np.full(m.shape,90),valid=v,
         board=np.array([0,1,2,3,0]),locked_up=locked,locked_down=np.zeros_like(v),
         unknown_one_limit=np.zeros_like(v),lu_touch=np.zeros_like(v),lu_close_exact=np.zeros_like(v),limit_known=v)
    y.next_sell=np.minimum.accumulate(np.where(allow_sell,np.arange(n),n)[:,::-1],axis=1)[:,::-1]
    return y


def exercise(allowed):
    with ProcessPoolExecutor(max_workers=1,mp_context=get_context("spawn"),initializer=market.init,
                             initargs=([src.WARM],{},allowed,set())) as p:
        assert p.submit(worker_check).result(timeout=25)==(src.WARM,src.CUT)
    t=panel()
    # R01 starts H at the entry date, while delayed sell still uses actual H.
    s,x,g=ev.settlement(t,3)
    assert s[0,8]==0 and x[0,8]==13 and x[0,8]-8==5
    assert s[0,7]==0 and x[0,7]==10
    assert s[0,-4]==6 and s[0,-3]==5 and s[0,-1]==4
    assert s[1,6]==1 and s[2,6]==2
    assert abs(ev.fractional_es(np.arange(21.))-1/21.)<1e-10
    # A previous-ten bar at the same fixed prior high forbids M3, even
    # though an alternative non-overlapping lookback makes it look untouched.
    assert sig.anchor_break(np.array([97,101,100]),np.array([95,95,100]),np.array([95,100,100])).tolist()==[False,True,False]
    for num,den,edge in ((107,100,1.07),(105,100,1.05),(96,100,.96),(85,100,.85),(147,98,1.5),(45,10,4.5)):
        f=(num*.01*1.01)/(den*.01*1.01)
        epsilon=np.spacing(edge)
        snap=sig.snap_ratio(np.array([f,edge+epsilon,edge-epsilon,edge+5*epsilon,edge-5*epsilon]),edge)
        assert snap[:3].tolist()==[edge,edge,edge]
        assert snap[3]>edge and snap[4]<edge
    assert sig.snap_ratio(np.array([96/100,95.99/100]),.96).tolist()==[.96,.9599]
    z=np.array([[1.,2.,np.nan,4.,5.,6.]])
    np.testing.assert_allclose(sig.extreme(z,3,"max"),[[np.nan,np.nan,np.nan,np.nan,np.nan,6.]],equal_nan=True)
    t.amount[0,:]=148_000_000.
    groups=sig.base_groups(t)
    assert not groups["AMOUNT_150M"][1][0,-1] and groups["NO_AMOUNT"][1][0,-1]
    assert groups["AMOUNT_150M"][0][2,-1] and not groups["AMOUNT_150M"][1][2,-1]
    f=sig.features(t)
    sample=sig.select(t,f,{30:np.array([0,3,4])},groups,20)
    assert sample["AMOUNT_150M"][sig.ARMS[0]][30].tolist()==[3,4]
    assert sample["NO_AMOUNT"][sig.ARMS[0]][30].tolist()==[0,3,4]
    selection={a:{d:np.array([0,1,3,4]) for d in range(t.n)} for a in sig.ARMS}
    plans={lane:selection for lane in groups}
    totals={}
    def audit(lane,b,arm,H,d,i,state,x):
        assert len(d)==len(i)==len(state)==len(x)
        key=(lane,b,arm,H)
        assert key not in totals
        totals[key]=len(d)
    temp=np.resize([1,1,2,0,3,3,0,4,4,5],t.n)
    res=ev.evaluate(t,plans,groups,temp,0,audit)
    assert all(len(cs)==162 for p in res["cells"].values() for cs in p.values())
    assert all(len(cs)==54 for cs in res["supplemental_B2_cap"].values())
    assert len(totals)==2*3*7*3
    assert all(r["FDR_family_size"]==18 for r in res["cells"]["AMOUNT_150M"]["40"])
    assert all(r["orthogonality"]["candidate_share"]==1 for r in res["cells"]["AMOUNT_150M"]["40"] if r["G1_eligible"])
    assert all(not x for x in res["verdict"]["bucket_top2"].values())
    observed={code:np.arange(t.n,dtype=np.uint16) for code in t.codes}
    observed[t.codes[0]]=np.delete(observed[t.codes[0]],7)
    t.valid[0,7]=False
    t.valid[1,8]=False
    t.valid[2,9]=False
    zeros={code:np.empty(0,dtype=np.uint16) for code in t.codes}
    zeros[t.codes[2]]=np.array([9],dtype=np.uint16)
    cover=market.coverage(t,observed,zeros,{t.codes[1]:[int(t.dates[8])]},0,ev.ERAS)
    assert cover["rows"][0][3]==[[1,7,7]]
    assert [x for x in cover["rows"][1][3] if x[0]==2]==[[2,8,8]]
    assert cover["rows"][2][3]==[[3,9,9]]
    r=np.random.Generator(np.random.PCG64(117))
    projection=[[0,3643,[[971,1950,940],[1951,2930,940],[2931,3643,700]],
        [[int(k),int(a),int(a+w)] for k,a,w in zip(r.integers(1,5,64),
           np.sort(r.integers(971,3630,64)),r.integers(0,14,64),strict=True)]] for _ in range(5256)]
    projection_size=len(gzip.compress(src.encode(projection),compresslevel=8,mtime=0))
    assert projection_size<4_000_000
    res.update(G0="SYNTHETIC",history_coverage=cover,calendar=t.dates.tolist(),data_authority=dict(roster=5,BJ=1,warm_start=src.WARM,
      native_physical={},GBBQ=dict(counts=dict(post_cutoff_date_only_records=0))),
      canary=dict(CAS_date_word_bytes=36),unmatured=dict(main_all_arm_bucket_H_total=1,main_all_target_beyond=1,
       main_all_due_unsettled=0,main_all_mature_delayed=1))
    packed,page=rep.pack(res)
    decoded=json.loads(gzip.decompress(packed))
    assert rep.pack(decoded)==(packed,page)
    return dict(worker_spawn=True,full_primary_matrix=486,full_no_amount_matrix=486,B2_cap_matrix=162,
                source_prices_used=0,causal_M3_single_anchor_boundary=True,decimal_ratio_edges=True,entry_day_one_H_delays=True,
                genuine_no_amount_and_benchmark_board_scope=True,coverage_status_boundary=True,
                synthetic_5256_name_64_runs_each_coverage_gzip_bytes=projection_size,rendered_gz_bytes=len(packed))
