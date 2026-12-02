"""Independent boundaries for no-lookahead events and all three maps."""
import numpy as np

from canary import require
from cohort097 import HIGH, CHAR, FIELDS, assign_temperature, flatten
from maps097 import corr, flag_stats, labels, lights, overlap, rhythm, tail_indices, trim


def fixtures():
    checks=[]
    breadth=np.array([.199,.20,.3491,.5,.5,.65,HIGH,.45,.5,.56,HIGH,.30])
    u,b=assign_temperature(breadth)
    require(u.tolist()==[1,2,3,3,3,4,4,3,3,4,5,2] and np.isnan(b[:5]).all(),
            "strict five regimes, sign splits high only, no invented preceding breadth",checks)
    a=np.array([True,False,True,False])
    c=np.array([True,True,False,False])
    j=overlap(a,c)
    require(j["intersection"]==1 and j["union"]==3 and j["P_B_given_A"]==.5 and j["Jaccard"]==1/3,
            "cohort intersection, union, both directional conditionals",checks)
    p=corr((np.array([1,3]),np.array([2.,4.])),(np.array([1,3]),np.array([.2,.1])))
    require(p["value"]<-.99 and p["status"]=="LOW_EVIDENCE_N2"
            and corr((np.array([1,3]),np.ones(2)),(np.array([1,3]),np.arange(2)))["value"] is None
            and labels(dict(Jaccard=.04,P_B_given_A=.7,P_A_given_B=.1),p)==dict(
                merge=True,orthogonal=True,display="MERGE"),
            "pairwise Pearson n=2, constant is missing, both badge flags preserved",checks)
    m,d=trim(np.array([2,1,3]),np.array([.20,.20,-.10]))
    require(d.tolist()==[1] and np.isclose(m,.05)
            and lights(dict(paired_trades=30,paired_excess=.006,top1_trimmed_excess=.001,ES05_net_daily=-.151),3)["tag"]=="RED",
            "Top 1% ceiling and D tie order, red overrides overlapping green",checks)
    m={"2":dict(trade_excess_IR=.3),"5":dict(trade_excess_IR=.5),
       "10":dict(trade_excess_IR=.1,paired_excess=.02),"20":dict(trade_excess_IR=-.2,paired_excess=.01)}
    require(rhythm(m)["label"]=="SHORT_PULSE"
            and rhythm(dict(m,**{"10":dict(trade_excess_IR=.5,paired_excess=.02)}))["label"]=="SWING_T10",
            "short decay and T10 peak tie rule",checks)
    top,bottom=tail_indices(np.zeros(10),np.arange(10),np.zeros(10))
    require(top.tolist()==[8,9] and bottom.tolist()==[0,1],"deterministic disjoint 20% tied returns",checks)
    statuses=np.array([1,0,-1,2,0,-1])
    nets=np.array([-.12,-.14,-.22,.20,.30,.15])
    f=flag_stats(statuses,np.array([.04,np.nan,np.nan,.02,np.nan,np.nan]),nets)
    require(f["Recall"]==f["False_Alarm"]==.5 and f["failures_unknown"]==f["bulls_unknown"]==1
            and np.isclose(f["mean_remaining_net_after_first_flag"],.03),
            "flag denominator separates unknown from all observed no-hit",checks)
    n=26
    q={key:np.ones(n,dtype=bool) for key in ("good","buy","sell")}
    q.update(open=np.full(n,100.),close=np.full(n,104.),amplitude=np.full(n,.038))
    f={key:np.full(n,1.) for key in FIELDS[:6]}
    f.update(W=np.full(n,103.),Y=np.full(n,103.),low=np.full(n,100.),
             bits=np.zeros(n,np.uint16),one_direction=np.zeros(n,bool))
    f["bits"][[0,6,12]]=CHAR[0]
    f["one_direction"][7]=True
    q["close"][1]=102.
    q["good"][2]=False
    f["W"][2]=105.
    market=np.full(n,.45)
    args=({"A":q},{"A":f},{"L":[np.ones(n),np.ones(n)]},{"A":"L"},market)
    x=flatten(*args)
    require(x["first_flag"][0,0]==-1 and x["first_flag"][0,1]==1
            and x["first_flag"][0,2]==1 and x["entry"].tolist()==[True,False,True]
            and np.isclose(x["remain_gross"][0,1],104/102),
            "only observed early hits or complete negatives, D+1 one-price excluded, remaining measured at flag close",checks)
    q["close"][4]=85.
    y=flatten(*args)
    require(np.array_equal(x["first_flag"][0],y["first_flag"][0])
            and np.array_equal(x["feature"][0],y["feature"][0])
            and np.array_equal(x["remain_gross"][0],y["remain_gross"][0],equal_nan=True),
            "changing post-D+3 bar does not alter D structure or early signal outcome",checks)
    return checks
