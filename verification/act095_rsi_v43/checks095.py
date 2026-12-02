"""Small mechanical boundary evidence for the ACT095 run."""
from collections import Counter
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np

from canary import require
from evaluation import check, gates
from extension import CLOSE, OPEN, Exits, advance, make_engine, benchmark_for
from rules095 import AW, AW_FIP, K5, PAUSE, brake_days, decorate, fip_key, path_id


def fixtures():
    checks = []
    slots = np.arange(42)
    a = np.linspace(10., 20., len(slots))
    x = path_id(a, slots)
    gap = slots.copy()
    gap[5:] += 1
    require(np.isnan(x[19]) and x[20] == -1 and path_id(a[::-1], slots)[20] == -1
            and np.isnan(path_id(a, gap)[20]),
            "literal two-direction signed FIP and incomplete-window fallback", checks)
    values = {"a": {"id20": [-.5]}, "b": {"id20": [np.nan]}, "c": {"id20": [-1.]}}
    basekey = lambda r: (r[2] % 2, r[2]//2, r[1])
    key = fip_key(basekey, values, AW)
    rows = [(0,"a",0,0), (0,"b",0,0), (0,"c",2,0), (0,"c",1,0), (0,"c",0,0)]
    require(sorted(rows,key=key) == [rows[4],rows[0],rows[1],rows[2],rows[3]],
            "FIP never outranks original hot or tactic layer, valid before missing", checks)

    breadth = np.array([.60,.5546,.5546,.8,.9,.5546,.5546,.554599,.8,.90])
    brakes = brake_days(breadth)
    require(np.flatnonzero(brakes).tolist() == [5], "brake B boundary inclusive, delta strictly negative", checks)
    candidates = [(5,"A",1,.01),(5,"B",1,.01),(5,"C",1,.01)]
    codes = list("ABCDEFGH")
    price = {c: {"amplitude": np.full(42,.03)} for c in codes}
    mp = {c: c for c in codes}
    make = lambda variant: decorate(lambda r: (r[1],), mp, {}, variant, AW, {}, brakes)
    rejected = Counter()
    held = {c:SimpleNamespace(d=0) for c in "DEFG"}
    # The K5 rule reuses the ancestor held-position trace; initialize it through
    # standalone no-position orders first as it would be in an actual book.
    trace = {0: ([], {c:1 for c in "DEFGH"})}
    k5 = decorate(lambda r: (r[1],), mp, trace, K5, AW, {}, brakes)
    require(make(PAUSE)(candidates,5,held,price,mp,{},True,False,rejected) == []
            and k5(candidates,5,held,price,mp,{"A":0},True,False,rejected) == [candidates[1]]
            and k5(candidates,5,dict(held,H=SimpleNamespace(d=0)),price,mp,{},True,False,rejected) == []
            and len(held) == 4, "PAUSE/K5 limits and CD5, prior positions persist", checks)

    c = np.full(42,103.)
    w = np.full(42,102.)
    atr = np.full(42,3.)
    good = np.ones(42,bool)
    p = dict(open=np.full(42,100.),close=c,good=good,sell=good.copy(),buy=good.copy(),
             one_price_up=~good,amplitude=np.full(42,.03))
    for d in (13,):
        p["sell"][d] = False
    px = {"A":p, "B":p, "C":p}
    wc = w.copy()
    wc[12] = 104.
    c2 = c.copy()
    c2[9] = 102.
    px["C"] = dict(p,close=c2)
    features = {k: dict(white=wc if k == "A" else w, ATR14=atr) for k in px}
    s = Exits(features, px)
    run, _ = make_engine(lambda rows,*_: rows, s)
    days = [(date(2019,1,1)+timedelta(days=d)).isoformat() for d in range(42)]
    plans = [[(0,c,1,.01) for c in px]]+[[] for _ in days[1:]]
    book = run("V4.2-IND",40,days,np.zeros(42),plans,px,{c:c for c in px})
    journal = {r[1]:r for r in book["journal"]}
    require(journal["A"][3] == days[12] and journal["A"][4] == days[13]
            and journal["A"][7] == days[14] and journal["A"][-1] == "FORCED_SETTLEMENT",
            "D-close white loss schedules next open; blocked opening settles separately", checks)
    require(journal["B"][4] == days[30] and journal["B"][-1] == "NOMINAL_EXECUTED"
            and journal["C"][4] == days[10] and journal["C"][2] is False,
            "D+30 hard close and failed D+9 criterion retains D+10", checks)
    cf = c.copy()
    cf[10:] = 1.
    require(advance(c,w,atr,100.,0,9) == advance(cf,w,atr,100.,0,9)
            and advance(cf,w,atr,100.,0,9), "D+9 is causal, observed ATR and new high ties inclusive", checks)
    comp = benchmark_for([book["endpoints"]], px, {"fixture":"fixed"})
    require(comp[(30,CLOSE)][0][1] == 3 and np.isclose(comp[(30,CLOSE)][0][0], 1.03),
            "horizon-matched benchmark excludes non-nominal blocked exit", checks)
    eps = np.spacing(1.23)
    pft = dict(Calmar=1.23+eps, paired_excess=.012, paired_excess_trim_top1=.006011, account_CAGR=.2350)
    main = dict(Calmar=.8, paired_excess=.02, MaxDD=.2663)
    annual = dict(account_CAGR=-.123, paired_excess=-.004)
    same = gates(pft,main,annual,{"paired_excess":.011},{"paired_excess":.019},
                 {"account_CAGR":-.121,"paired_excess":-.002},{"zero":True})
    require(same["status"] == "PASS" and check(1.23,1.23,">")["passed"] is False
            and check(np.nextafter(.2663,np.inf),.2663,"<=")["passed"] is False
            and gates(dict(pft,Calmar=1.23), main, annual, {"paired_excess":.011},{"paired_excess":.019},
                      {"account_CAGR":-.121,"paired_excess":-.002},{"zero":True})["status"] == "FAIL",
            "strict Calmar and inclusive numeric hard gate boundaries", checks)
    return checks
