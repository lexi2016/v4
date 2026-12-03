"""Decisive clock, one-price, K5 and same-original intersection fixtures."""
from datetime import date, timedelta

import numpy as np

from canary import require
from evaluate099 import account_pairs, cohort_summary, strict_less
from family099 import AW, FT, FT_FIP, K5, isolated_plans, raw_signed_pool, schedule_account
from retest099 import confirmed, prepare, raw_pairs
from routes098 import BIT, OLD_MASK


def fixtures():
    checks=[]
    n=28
    dates=[int((date(2019,1,2)+timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)]
    b=np.full(n,.42)
    q={c:dict(open=np.full(n,100.),close=np.full(n,103.),amplitude=np.full(n,.03),
              buy=np.ones(n,bool),good=np.ones(n,bool),sell=np.ones(n,bool),one_price_up=np.zeros(n,bool),
              mature60=np.ones(n),stabilized60=np.full(n,.5),big_yang20=np.zeros(n)) for c in "ABCDEF"}
    f={c:dict(low=np.full(n,101.),W=np.full(n,100.),Y=np.full(n,102.),day_ret=np.zeros(n),
              vr5=np.ones(n),one_direction=np.zeros(n,bool),bits=np.zeros(n,np.uint16),
              shape=np.full(n,.02),id20=np.zeros(n)) for c in q}
    f["A"]["low"][0]=98.
    f["A"]["low"][2]=99.
    f["A"]["day_ret"][1]=np.nan
    f["A"]["vr5"][1]=np.nan
    f["A"]["W"][1]=103.
    require(confirmed(q["A"],f["A"],0,1) is None and confirmed(q["A"],f["A"],0,2) is True,
            "known pullback, no-crash and strength tested tri-state with unknown kept",checks)
    original=[[] for _ in dates]
    original[0]=[(0,"A",1,.02),(0,"B",1,.02)]
    original[1]=[(1,"A",1,.02)]
    f["B"]["low"][0]=99.
    f["B"]["W"][0]=99.
    f["B"]["W"][1:4]=99.
    f["B"]["low"][1:4]=101.
    plan,orig,signals,proof=prepare(original,q,f,dates)
    require(orig[(2,"A")]==0 and proof["duplicate_confirmations_by_day"][2]==1
            and signals[(0,"B")]["strength"] is True,
            "first confirmation, earliest original D overlap, fully observed no-retest strength",checks)
    f["A"]["low"][8]=30.
    plan2,orig2,signals2,_=prepare(original,q,f,dates)
    require(plan2==plan and orig2==orig and signals2==signals,
            "bar after observation window cannot alter approval plans",checks)
    mp={c:c for c in q}
    ret,a= schedule_account(40,dates,b,plan,q,mp,11)
    direct,z=schedule_account(40,dates,b,original,q,mp,11)
    require(ret["fills"][0][:2]==(2,"A") and ret["journal"][0][4]==dates[13]
            and direct["journal"][0][4]==dates[11],
            "real dated account D+3 or D+1 opening and precisely E+10 maturities",checks)
    bm={"11":{"net_by_cost":{"40":[.01+a*.001 for a in range(n-11)]}}}
    market=account_pairs(ret,bm,40,orig)
    require(market[0][0]==0 and market[0][1]==2 and market[0][-1]==bm["11"]["net_by_cost"]["40"][2],
            "relative comparison is retest E−1 horizon 11, outcome attribution still original D",checks)
    report=cohort_summary(raw_pairs(signals,q,n),signals,dates,dates[0],
                          bm["11"]["net_by_cost"]["40"],40,{(r[0],r[2]) for r in market})
    require(report["same_batch"]["matched_pair_count"]==2
            and report["actual_retest_account_matched_direct_sensitivity"]["matched_pair_count"]==1
            and report["direct_strength_missed"]["trades"]==1,
            "same nominal original-key intersection, account subset and missed opportunity all independent",checks)
    high=b.copy()
    high[0]=.70; high[5]=.56
    test=[[] for _ in dates]
    test[5]=[(5,c,1,.02) for c in q]
    h,a=schedule_account(40,dates,high,test,q,mp,11,k5=True)
    require(len(h["fills"])==5 and a["brake_days"]==[dates[5]]
            and a["approvals"][0][1]==5,
            "K5 uses current confirmation decision day, never original past/future day",checks)
    f["A"]["one_direction"][1]=True
    f3book,e=schedule_account(40,dates,b,original,q,mp,10,direction_ones=f)
    require(e["approvals"][0][3]==[["A",1],["B",1]]
            and all((d,c)!=(0,"A") for d,c,_ in f3book["fills"]),
            "F3 keeps D approval even if the subsequent opening is one-price excluded",checks)
    masks=OLD_MASK["T01"]
    stem=[[] for _ in dates]; storm=[[] for _ in dates]
    stem[0]=[(0,"A",masks,.01)]
    storm[0]=[(0,"B",masks,.01)]
    actual={FT:stem,AW:storm}
    raw0,_=raw_signed_pool(FT_FIP,actual,q,f,b,[set() for _ in dates])
    raw5,_=raw_signed_pool(K5,actual,q,f,b,[set() for _ in dates])
    require(raw0==stem and raw5==storm,"signed controls resolve only existing FT/AW raw candidate keys",checks)
    f["B"]["bits"][:6]=BIT["T01"]
    f["C"]["bits"][:6]=BIT["T02"]|BIT["T01"]
    f["A"]["bits"][0]=BIT["FAILED_BREAKDOWN"]
    pp,fb,_=isolated_plans(f,q,b,[set() for _ in dates],np.r_[[1,2,3,4,5,2],np.full(n-6,3)])
    require(not pp[0] and not pp[3] and pp[4][0][1]=="C"
            and fb[0][0][1]=="A" and len(fb[0])==1 and all(not a for a in fb[1:]),
            "pure F3 R2/R3/R5 and T02 priority, pure extreme-only signed FB",checks)
    require(not strict_less(.70,.70)["passed"] and strict_less(np.nextafter(.70,-np.inf),.70)["passed"]
            and not strict_less(None,.70)["passed"],
            "strict <.70 correlation gate with equality or missing rejected",checks)
    return checks
