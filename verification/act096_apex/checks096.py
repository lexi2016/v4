"""Targeted ACT096 regime splice, caps, and promotion boundary fixtures."""
from collections import Counter
from types import SimpleNamespace

import numpy as np

from apex_rules import APEX, APEX_FB, AW, CUT, FAILED, FT, NEW, rank_by_regime, regimes, routed_plans
from canary import require, synthetic_checks
from evaluation import check
import rules095 as prior
import rules_evo as inherited


def promotion(pft, main, prior_aw_year, guard):
    annual = main["annual"]["2022"]
    g1 = dict(main=check(main["Calmar"],1.1586,">"),pft=check(pft["Calmar"],1.5597,">"))
    reach = dict(main=check(main["Calmar"],1.25,">="),pft=check(pft["Calmar"],1.60,">="))
    g2 = dict(pft_cagr=check(pft["account_CAGR"],.25,">="),
              main_maxdd=check(main["MaxDD"],.19,"<="))
    g3 = dict(pft_trim=check(pft["paired_excess_trim_top1"],.005,">="),
              annual_2022_cagr=check(annual["account_CAGR"],prior_aw_year["account_CAGR"]-.002,">="),
              annual_2022_excess=check(annual["paired_excess"],prior_aw_year["paired_excess"]-.002,">="))
    all_passed = lambda d:all(x["passed"] for x in d.values())
    statuses = dict(G1=all_passed(g1),G2=all_passed(g2),G3=all_passed(g3),G4=all(guard.values()))
    passed = all(statuses.values())
    return dict(status="PASS" if passed else "FAIL",
                label="V4.3-APEX-CHAMPION" if passed else "RESEARCH_ONLY",
                combined=statuses,G1=g1,G2=g2,G3=g3,G4=guard,calmar_aspirational=reach)


def fixtures():
    logs = synthetic_checks()
    n = 12
    b = np.array([.65,.65,.5,.5,.5,CUT,.5546,np.nextafter(CUT,0.),.6,.5,.5,.5])
    high,brake = regimes(b)
    require(np.flatnonzero(high).tolist()==[0,1,5,6,8]
            and np.flatnonzero(brake).tolist()==[5,6],
            "literal narrow regime cut and high-only negative B delta-5 brake",logs)
    ticker = ("A","B","C")
    facts = {c:dict(T10=((5,.03),(6,.03)),raw_T03=(),id20=np.full(n,-.1),**{FAILED:()}) for c in ticker}
    facts["A"]["raw_T03"] = ((5,.03),(6,.03))
    facts["A"]["id20"][:] = 1.
    facts["B"]["id20"][:] = -1.
    facts["B"][FAILED] = ((7,.04),)
    facts["C"][FAILED] = ((7,.01),)
    prices = {c:dict(amplitude=np.full(n,.03),big_yang20=np.zeros(n),
                     stabilized60=np.zeros(n),mature60=np.zeros(n)) for c in ticker}
    flags = 1 << inherited.act092.TACTICS.index("T03_SUPER_B1")
    incumbent = [[] for _ in b]
    incumbent[7] = [(7,"A",flags,.01),(7,"B",flags,.03)]
    veto = [set() for _ in b]
    promoted = [{"A","B"} for _ in b]
    frozen,_,_ = inherited.prepared(incumbent,prices,facts,b,veto,promoted)
    base,splice,new,got_high,got_brake,narrow = routed_plans(incumbent,prices,facts,b,veto,promoted,frozen)
    require(np.flatnonzero(narrow).tolist()==[5]
            and [(c,m,s) for _,c,m,s in base[5]]==[(c,m,s) for _,c,m,s in base[6]]
            and base[5]!=frozen[AW][5] and base[7]==frozen[FT][7],
            "narrow high eligibility inherits the mature AW high formula, normal shares FT",logs)
    rank = rank_by_regime(prices,b,promoted,facts,got_high)
    same_tactic = lambda d:[(d,"A",flags,.01),(d,"B",flags,.03)]
    require(sorted(same_tactic(5),key=rank)[0][1]=="A"
            and sorted(same_tactic(7),key=rank)[0][1]=="B",
            "same names and tactic, high never FIP while non-high FIP wins",logs)
    require(base[5]==splice[5] and base[6]==splice[6]
            and len(new[7])==2 and [o[1] for o in splice[7] if o[2]&NEW]==["C"],
            "no new FB in high, same-code incumbent owns shared low candidate",logs)
    mapping = {"A":"BANK","B":"TEL","C":"RAIL","D":"SHIP","E":"HOME"}
    held = {c:SimpleNamespace(d=0) for c in "BCDE"}
    def run_high(rows):
        trace = {0:([],{c:NEW if c=="C" else flags for c in held})}
        decision = prior.decorate(rank,mapping,trace,prior.K5,AW,facts,got_brake)
        return decision(rows,5,held,prices,mapping,{},True,False,Counter())
    require(run_high(base[5])==run_high(splice[5]) and len(run_high(splice[5]))==1,
            "same high eligible order under identical live-account state with carried FB and K5",logs)
    one = np.nextafter(1.1586,np.inf)
    two = np.nextafter(1.5597,np.inf)
    pft = dict(Calmar=two,account_CAGR=.25,paired_excess_trim_top1=.005)
    main = dict(Calmar=one,MaxDD=.19,annual={"2022":dict(account_CAGR=-.202,paired_excess=-.004)})
    ref = dict(account_CAGR=-.20,paired_excess=-.002)
    actual = promotion(pft,main,ref,{"zero":True})
    require(actual["status"]=="PASS" and not actual["calmar_aspirational"]["main"]["passed"]
            and promotion(dict(pft,Calmar=1.5597),main,ref,{"zero":True})["status"]=="FAIL"
            and promotion(pft,dict(main,MaxDD=np.nextafter(.19,np.inf)),ref,{"zero":True})["status"]=="FAIL"
            and promotion(pft,main,ref,{"zero":False})["status"]=="FAIL",
            "strict G1, inclusive G2 and G3, independent aspirational target and G4",logs)
    return logs
