"""Targeted entry-identity, temporal exit and pre-registration checks."""
from datetime import date, timedelta

import numpy as np

from canary import require
from cash098 import joint_plan, simulate_joint, simulate_locked
from evaluate098 import counterfactual, h1_gate, h2_gate
from extension import benchmark_for
from routes098 import AW, BIT, OLD_MASK, routes


def fixtures():
    checks=[]
    n=32
    days=[int((date(2019,1,2)+timedelta(days=i)).strftime("%Y%m%d")) for i in range(n)]
    b=np.zeros(n)
    prices={c:dict(open=np.full(n,100.),close=np.full(n,103.),buy=np.ones(n,bool),
                   good=np.ones(n,bool),sell=np.ones(n,bool),one_price_up=np.zeros(n,bool)) for c in "ABC"}
    facts={c:dict(low=np.full(n,99.),Y=np.full(n,94.),day_ret=np.zeros(n),vr5=np.ones(n)) for c in prices}
    prices["A"]["close"][1]=95.
    prices["A"]["sell"][2]=False
    prices["B"]["close"][4]=94.
    facts["B"]["day_ret"][4]=-.05
    facts["B"]["vr5"][4]=1.5
    mapping={c:c for c in prices}
    p=[[] for _ in days]
    tag=[{} for _ in days]
    for d,c,tactic in ((0,"A","FB"),(3,"B","T02"),(6,"A","T06")):
        p[d].append((d,c,1,.01))
        tag[d][c]=tactic
    t=np.ones(n,dtype=int)
    left,right,proof=simulate_joint(40,days,b,p,tag,t,prices,mapping)
    require(left["fills"]==right["fills"] and [(s,c) for s,c,_ in left["fills"]]==[(0,"A"),(3,"B")]
            and proof["approved_all_D"][6][2]==["B"] and proof["approved_all_D"][6][3]==["A","B"]
            and proof["approved_all_D"][6][5]["HELD_IN_AT_LEAST_ONE"]==1,
            "H1 same actual buys under different carried holdings",checks)
    require(left["journal"][0][5]==2 and left["journal"][0][-1]=="FORCED_SETTLEMENT"
            and left["journal"][1][5]==20 and right["journal"][0][5]==10
            and right["journal"][1][5]==10,
            "fixed class-specific exit clock, unavailable nominal close only forces ledger retry",checks)
    signed=dict(decision_trace=[[x[0],[],[[c,m] for c,m,_ in x[4]]] for x in proof["approved_all_D"] if x[4]])
    a,stop,_=simulate_locked(40,days,b,prices,facts,mapping,right,p,signed,"FAIL_LOW")
    cf=counterfactual(a,stop,prices,days,40)
    require(a["fills"]==right["fills"] and a["journal"][0][3]==days[1]
            and a["journal"][0][4]==days[2] and a["journal"][0][7]==days[3]
            and a["journal"][0][-1]=="FORCED_SETTLEMENT" and cf["matched_with_forced_open_retry"]==1,
            "immutable H2 entry, first close flags next open, forced opening retry only in NAV but observed CF",checks)
    alt,_,_=simulate_locked(40,days,b,prices,facts,mapping,right,p,signed,"FAIL_Y_VOL")
    require(alt["journal"][1][3]==days[4] and alt["journal"][1][4]==days[5]
            and alt["journal"][1][-1]=="NOMINAL_EXECUTED","Y/VOL OR uses D+1 close and inclusive VR5",checks)
    bm=benchmark_for([left["endpoints"],alt["endpoints"]],prices,{})
    require((20,"close") in bm and (2,"open") in bm and bm[(2,"open")][3][1]==3
            and bm[(20,"close")][3][1]==3,
            "same signal D, nominal offset, and open/close benchmark matching",checks)
    plan,_=joint_plan([(5,c,1,.01) for c in "ABC"],
                     ["I","J","K","M"],["I","J","K"],{**mapping,"I":"A","J":"A","K":"A"}, {},5,5)
    require([c for _,c,_,_ in plan]==["B"],"existing L2 saturation and K5 joint incremental slots",checks)

    bt=np.array([.1,.30,.5,.554590,.57,.557])
    temp=np.array([1,2,3,4,4,5])
    hot=[[],[],[],[],[(4,"A",OLD_MASK["T03"],.01)],[(5,"A",OLD_MASK["T03"],.01)]]
    p={AW:hot}
    bench={c:dict(amplitude=np.full(6,.03),big_yang20=np.zeros(6),mature60=np.zeros(6),
                          stabilized60=np.zeros(6)) for c in "AB"}
    bits=np.array([BIT["FAILED_BREAKDOWN"],BIT["T01"]|BIT["T02"],BIT["T06"]|BIT["T01"],
                   BIT["T03"],BIT["T03"],BIT["T06"]|BIT["T01"]],dtype=np.uint16)
    facts2={"A":dict(bits=bits,shape=np.full(6,.02)),"B":dict(bits=bits,shape=np.full(6,.03))}
    _,primary=routes(p,bench,facts2,bt,[{"A"}]*6,temp)
    require(primary[0]=={"A":"FB","B":"FB"} and primary[1]=={"A":"T02","B":"T02"}
            and primary[2]=={"A":"T06","B":"T06"} and not primary[3] and primary[4]=={"A":"HOT"}
            and primary[5]=={"A":"HOT","B":"T06"},
            "all five regime toys, signed narrow HOT cutoff and overlapping primary tag priorities",checks)
    x=dict(Calmar=1.,paired_excess=.01,MaxDD=.22,account_CAGR=.20,
           ES05_paired_nominal_daily=-.10,annual={"2022":dict(account_CAGR=-.01)})
    better=dict(x,Calmar=1.1)
    gate=h1_gate(dict(main=better,pft=better),dict(main=x,pft=x),
                 dict(annual={"2022":dict(account_CAGR=-.005)}))
    require(gate["strict_screen_pass"] and gate["materiality_threshold"] is None,
            "H1 mechanical dual-window check does not invent substantive floor",checks)
    base=dict(x,MaxDD=.25,account_CAGR=.2,ES05_paired_nominal_daily=-.11)
    inc=dict(better,MaxDD=.25-.02,account_CAGR=.2-.015)
    cf=dict(mean_early_minus_T10=.001,positive_years=4)
    h=h2_gate(dict(main=inc,pft=inc),dict(main=base,pft=base),cf)
    require(h["status"]=="PASS"
            and h2_gate(dict(main=inc,pft=inc),dict(main=base,pft=base),dict(cf,positive_years=3))["status"]=="FAIL",
            "H2 inclusive DD and CAGR deltas, four observed net-positive annual contributions",checks)
    return checks
