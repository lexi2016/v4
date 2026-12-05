"""Run on self-generated fixtures inside the synthetic-only Seatbelt policy."""
import json
from fractions import Fraction
from math import isclose,log1p

from primitives_r02 import bounded_rows,linear_quantile,rank_scores
from rules_r02 import (DictionaryIncomplete,assemble,day_features,layer_order,
                       market_route,pair_overlap,stock_stage,veto)


def bar(day,**fields):
    return dict(dict(D=day,O=60,H=110,L=10,C=60,V=100,halt=False,amount=200_000_000),**fields)


def datum(symbol,**fields):
    return dict(dict(symbol=symbol,score=1,amt20=200_000_000,stock_stage="TREND_UP",
                     market_fact_valid=True,M03=False,M04=False,F4=False,state_admission=True),**fields)


def check_raises(operation,error):
    try:
        operation()
    except error:
        return
    raise AssertionError("invalid synthetic fixture was accepted")


def s1():
    rows=[bar(d) for d in range(1,22)]
    exact=veto(rows[:-1]+[bar(21,O=65)],21)
    assert exact["upper"]==Fraction(45,100) and exact["CLV"]==0 and exact["M03"] is True
    assert veto(rows[:-1]+[bar(21,O=65.01)],21)["M03"] is False
    assert veto(rows[:-1]+[bar(21,O=65,C=60.01)],21)["M03"] is False

    alternating=[bar(d,L=10+d%2*7,H=43+d%2*7,O=25,C=25) for d in range(17,22)]
    assert veto(rows[:16]+alternating,21)["M04_mean"]==Fraction(65,100)
    assert veto(rows[:16]+alternating,21)["M04"] is True
    altered=[dict(row,H=51,L=18) if row["D"]%2 else row for row in alternating]
    assert veto(rows[:16]+altered,21)["M04"] is False
    tiny=dict(L=1,H=1.0000000000001)
    assert pair_overlap(tiny,tiny)==Fraction(1,10)

    def f4(close=30,volume=151,opening=60):
        return veto(rows[:-1]+[bar(21,C=close,V=volume,O=opening)],21)["F4"]
    assert f4() is True
    assert f4(volume=150) is False
    assert f4(close=35) is False
    assert f4(opening=30) is False
    for fields in ({"V":0},{"halt":True},{"halt":None},{"H":60,"L":60}):
        assert veto(rows[:-1]+[bar(21,**fields)],21)["market_fact_valid"] is False
    assert veto([r for r in rows if r["D"]!=19],21)["M04"] is None
    assert veto([bar(0)]+[r for r in rows if r["D"]!=1],21)["F4"] is None
    return {"status":"PASS","checked":["M03 exact 0.45/0 and outside","M04 four IoUs exact 0.65/outside, floor, gap",
                                         "F4 inclusive/exclusive and prior-only median", "invalid or unknown candle"]}


def s2():
    assert [market_route(x,.8) for x in range(1,6)]==["BEAR","BEAR","RANGE","BULL","BULL"]
    assert all(market_route(x,c)=="UNKNOWN" for x,c in [(1,.799999),(None,1),(1,None),(True,.9),(9,1)])
    assert stock_stage(31,30,29,.1)=="TREND_UP"
    assert stock_stage(29,30,31,-.1)=="OVERSOLD_DEFENSE"
    assert stock_stage(30,30,31,-.1)=="RANGE_CHOP"
    assert stock_stage(31,30,None,.1)=="STAGE_UNKNOWN"
    rows=[datum("A",score=8),datum("B",score=7),datum("C",score=6,M03=True),
          datum("D",score=5,stock_stage="STAGE_UNKNOWN"),datum("E",score=4,amt20=149_999_999)]
    bear=assemble("BEAR",rows,rows,rows)["slate"]
    assert [(x["symbol"],x["tier_source"],x["route"]) for x in bear]==[
        ("A","T1","BEAR"),("B","T1","BEAR"),("C","T2","BEAR"),("D","T3","T3"),("E","T3","T3")]
    assert bear[3]["stock_stage"]=="STAGE_UNKNOWN"
    unknown=assemble("UNKNOWN",rows,rows,rows)["slate"]
    assert len(unknown)==5 and all(x["tier_source"]==x["route"]=="T3" and x["market_stage"]=="UNKNOWN" for x in unknown)
    incomplete=[datum("P",M03=None),datum("Q",market_fact_valid=False),datum("R",state_admission=None)]
    assert assemble("BEAR",incomplete,incomplete,incomplete)["slate"][0]["tier_source"]=="T3"
    assert all(x["tier_source"]=="T3" for x in assemble("BEAR",incomplete,incomplete,incomplete)["slate"])
    threshold=[datum("F",amt20=150_000_000,state_admission=False)]
    assert assemble("BULL",threshold,threshold,threshold)["slate"][0]["tier_source"]=="T2"
    return {"status":"PARTIAL","fixture_only":True,"BEAR_preannotated_tiers":[x["tier_source"] for x in bear],
            "UNKNOWN_preannotated_tiers":[x["tier_source"] for x in unknown],
            "missing":"Authoritative market-state rank populations and integrated scoring/routing."}


def s3():
    rows=[datum(s) for s in ("E","A","X")]
    result=assemble("BEAR",rows,rows,rows)
    assert result["exception"]=="OBJECTIVE_POOL_LT5"
    assert [(x["rank"],x["symbol"]) for x in result["slate"]]==[(1,"A"),(2,"E"),(3,"X")]
    assert assemble("UNKNOWN",rows,[],rows[:2])["exception"]=="DATA_UNVERIFIABLE_ANOMALY"
    assert assemble("BEAR",rows+[datum("Q"),datum("Z")],rows,rows)["exception"]=="DATA_UNVERIFIABLE_ANOMALY"
    check_raises(lambda:assemble("BEAR",rows+[rows[0]],rows,rows),DictionaryIncomplete)
    return {"status":"PASS","exception":result["exception"],"ranks":[1,2,3],"unverifiable_not_objective":True}


def s4():
    rows=[datum("D",score=Fraction(1,2),amt20=500_000_000),datum("C",amt20=200_000_000),
          datum("B",amt20=300_000_000),datum("A",amt20=300_000_000)]
    result=assemble("BEAR",rows,rows,rows)["slate"]
    assert [x["symbol"] for x in result]==["A","B","C","D"]
    assert [x["rank"] for x in result]==[1,2,3,4]
    assert all(x["route"]=="BEAR" and x["stock_stage"]=="TREND_UP" and x["tier_source"]=="T1" for x in result)
    assert rank_scores({"A":2,"B":2,"C":1,"missing":None},True)=={"C":Fraction(1,6),"A":Fraction(2,3),"B":Fraction(2,3)}
    check_raises(lambda:layer_order([datum("A",score=None)]),DictionaryIncomplete)
    return {"status":"PASS","scores_preannotated":True,"symbol_order":["A","B","C","D"],"missing_score_refused":True}


def s5():
    rows=[bar(d,C=40+d/3,amount=200_000_000+d) for d in range(1,61)]
    original=day_features(rows,60)
    extreme=[bar(62,H=10**10,C=10**9,amount=10**16,V=10**10),bar(61,C=1,L=1),bar(62,C=100,V=0)]
    assert original==day_features(rows+extreme,60)
    assert original["rank_ret20"] is None
    assert isclose(original["ret20_log_stage"],log1p((60/(40+40/3))-1))
    assert isclose(original["amp20"],sum(100/(40+d/3.0) for d in range(40,60))/20)
    assert original["amt20"]==200_000_050.5 and original["vol20"]>0 and original["max20"]>0
    assert day_features([r for r in rows if r["D"]!=48],60)["ret20_log_stage"] is None
    check_raises(lambda:bounded_rows(rows+[rows[10]],60),ValueError)
    check_raises(lambda:bounded_rows(rows[:20]+[rows[21],rows[20]]+rows[22:],60),ValueError)
    return {"status":"PARTIAL","future_values_order_duplicates_invariant":True,
            "admitted_order_duplicates_rejected":True,"gapped_window_rejected":True,
            "missing":"Integrated D-slate equality needs authoritative rank, ret20 and RANGE tail policy."}


def witnesses():
    values={symbol:i for i,symbol in enumerate("ABCDEFG",1)}
    qualified={k:v for k,v in values.items() if k not in "AB"}
    implications={}
    for name,midpoint in (("midpoint",True),("ACT117_average_rank_over_n",False)):
        full=rank_scores(values,midpoint)["D"]
        reduced=rank_scores(qualified,midpoint)["D"]
        assert Fraction(1,2)<=full<=Fraction(85,100) and reduced<Fraction(1,2)
        implications[name]={"full_D_q":str(full),"liquid_D_q":str(reduced),"full_T1_eligible":True,"liquid_T1_eligible":False}
    simple=[.50/.10,.20/.043]
    logarithmic=[log1p(.50)/.10,log1p(.20)/.043]
    assert simple[0]>simple[1] and logarithmic[0]<logarithmic[1]
    lo,hi=(linear_quantile([0,1,2,3,4],p) for p in (.2,.8))
    assert isclose(lo,.8) and isclose(hi,3.2)
    clip=[min(hi,max(lo,x)) for x in range(5)]
    trim=[x for x in range(5) if lo<=x<=hi]
    assert len(clip)==5 and len(trim)==3
    return {"q_population":{"synthetic_ascending_ret20_symbols":list(values),"below_amount_threshold":["A","B"],
                             "D_at_otherwise_clean_BULL_tier":implications},
            "return_transform":{"A_simple_ratio":simple[0],"B_simple_ratio":simple[1],
                                "A_log_ratio":logarithmic[0],"B_log_ratio":logarithmic[1],"order_reverses":True},
            "range_tail":{"P20":lo,"P80":hi,"clip_count":len(clip),"trim_count":len(trim)}}


if __name__=="__main__":
    evidence={"S1":s1(),"S2":s2(),"S3":s3(),"S4":s4(),"S5":s5(),"witnesses":witnesses()}
    print(json.dumps(evidence,sort_keys=True,separators=(",",":"),allow_nan=False))
