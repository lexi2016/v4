"""The five affected REV1 gates on the actual V1.1 scoring and slate formulas."""
from fractions import Fraction
from math import exp,isclose,isnan,log1p,sqrt
import json

from qa_r02 import bar
from rules_rev1 import range_rank,select_at_close

D=60
PASS="PASS"


def series(total=.1,vol=.018,amount=200_000_000):
    closes=[100.0]*40
    for i in range(20):
        shock=sqrt(19/20)*vol*(-1 if i%2==0 else 1)
        closes.append(closes[-1]*exp(log1p(total)/20+shock))
    rows=[]
    for day,close in enumerate(closes,1):
        prior=closes[day-2] if day>1 else close
        width=prior/1000
        rows.append(bar(day,C=close,O=close,H=close+width,L=close-2*width,amount=amount))
    return rows


def select(state,rows,market_rows=None):
    return select_at_close(D,list(rows),rows,[dict(D=D,state=state,coverage=.8)] if market_rows is None else market_rows)


def close(a,b):
    return isclose(a,b,rel_tol=1e-11,abs_tol=1e-13)


def revise(rows,index,**fields):
    return [*rows[:index],{**rows[index],**fields},*rows[index+1:]] if index>=0 else revise(rows,len(rows)+index,**fields)


def c1():
    rows={symbol:series(.07+.02*i,amount=149_999_999 if i<2 else 150_000_000)
          for i,symbol in enumerate("ABCDEFG")}
    result=select(4,rows)
    assert result["U_liq"]==tuple("CDEFG")
    info=result["rank_audit"]["D"]
    pick=next(x for x in result["slate"] if x["symbol"]=="D")
    assert info["q"]["ret20"]==pick["q"]["ret20"]==Fraction(3,10)
    assert info["score"]==pick["score"]
    assert info["state_admission"] is False and info["T1_eligible"] is False and pick["tier_source"]=="T2"
    assert not any(result["features"]["D"][k] for k in ("M03","M04","F4"))

    edges=[]
    for current,eligible in [(109.499999,True),(109.5,False),(109.500001,False)]:
        tail=series(.15)
        tail=revise(tail,-2,C=100,O=100,H=100.1,L=99.9)
        tail=revise(tail,-1,C=current,O=current,H=current+.1,L=current-.1)
        proof=select(5,{"LOW":series(0),"HIGH":tail})
        assert proof["rank_audit"]["HIGH"]["q"]["ret20"]==Fraction(3,4)
        assert proof["rank_audit"]["HIGH"]["state_admission"] is eligible
        edges.append(str(proof["features"]["HIGH"]["max20_exact"]))

    return dict(status=PASS,U_liq=list(result["U_liq"]),D_q="3/10",D_T1_eligible=False,D_tier_source="T2",
                exact_9_5_percent_edges=edges)


def c2():
    result=select(3,{"A":series(.5,.10),"B":series(.20,.043)})
    raw=result["cross_section"]["range"]["rv"]
    assert close(result["features"]["A"]["ret20"],log1p(.50))
    assert close(result["features"]["B"]["ret20"],log1p(.20))
    assert all(close(raw[k],v) for k,v in (("A",4.054651081081643),("B",4.240036204510574)))
    assert raw["B"]>raw["A"]
    rank=result["cross_section"]["range"]["q"]
    assert rank=={"A":Fraction(1,4),"B":Fraction(3,4)}
    return dict(status=PASS,RANGE_rv=raw,B_above_A=True,actual_HLCV_entrypoint=True)


def c3():
    original={str(i):i for i in range(5)}
    result=range_rank(original)
    assert close(result["p20"],.8) and close(result["p80"],3.2)
    assert len(result["clipped"])==5
    ranks=[result["q"][str(i)] for i in range(5)]
    assert ranks==[Fraction(2*i+1,10) for i in range(5)]
    details=range_rank({"one":4,"missing":None,"nan":float("nan")})
    assert details["p20"]==details["p80"]==4 and details["q"]=={"one":Fraction(1,2)}
    ties=range_rank({"A":1,"B":1})
    assert ties["p20"]==ties["p80"]==1 and all(x==Fraction(1,2) for x in ties["q"].values())
    endpoints=range_rank({str(i):i for i in range(11)})
    assert all(endpoints["q"][str(i)]==Fraction(3,22) for i in (0,1,2))
    assert all(endpoints["q"][str(i)]==Fraction(19,22) for i in (8,9,10))
    missing=range_rank({"missing":None})
    assert missing["p20"] is None and missing["p80"] is None and missing["q"]=={}
    return dict(status=PASS,P20=result["p20"],P80=result["p80"],kept=5,q=[float(x) for x in ranks],
                single_all_equal_empty_endpoint_ties=True,uses_production_range_kernel=True)


def bear_rows():
    rows={"A":series(.15,.013),"B":series(.12,.02),"C":series(.11,.021),
          "D":series(.1,.007,149_000_000),"E":series(.09,.031,130_000_000),
          "F":series(.13,.026,0)}
    rows["D"]=revise(rows["D"],9,C=None)
    now=rows["C"][-1]["C"]
    rows["C"]=revise(rows["C"],-1,O=now,H=now+1,L=now-.01)
    return rows


def s2():
    rows=bear_rows()
    reports={name:select(code,rows) for name,code in (("BEAR",1),("RANGE",3),("BULL",4),("UNKNOWN",None))}
    assert all(result["market_stage"]==name for name,result in reports.items())
    result=reports["BEAR"]
    assert len(result["slate"])==5 and result["exception"] is None
    assert [x["tier_source"] for x in result["slate"]]==["T1","T1","T2","T3","T3"]
    assert set(result["T3_residual"])=={"D","E"}
    assert result["T3_residual"]["D"]["q"]=={"amt20":Fraction(3,4),"neg_vol20":Fraction(3,4)}
    assert next(x for x in result["slate"] if x["symbol"]=="D")["stock_stage"]=="STAGE_UNKNOWN"
    assert all(len(reports[route]["slate"])==5 and reports[route]["rank_audit"] for route in ("RANGE","BULL"))
    assert not reports["UNKNOWN"]["rank_audit"] and len(reports["UNKNOWN"]["slate"])==5
    assert all(x["tier_source"]=="T3" for x in reports["UNKNOWN"]["slate"])
    assert reports["UNKNOWN"]["T3_residual"]["D"]["q"]["amt20"]==Fraction(3,10)

    incomplete=dict(rows,E=revise(rows["E"],-1,amount=None))
    anomaly=select(1,incomplete)
    assert anomaly["exception"]=="DATA_UNVERIFIABLE_ANOMALY" and len(anomaly["slate"])==4
    thin=select(1,{symbol:rows[symbol] for symbol in "ABC"})
    assert thin["exception"]=="OBJECTIVE_POOL_LT5" and len(thin["slate"])==3
    imperfect=dict(rows,G=revise(series(.1,.005),-2,V=None),H=revise(series(.09,.03),-10,C=None))
    info=select(1,imperfect)
    assert "G" in info["U_liq"] and info["rank_audit"]["G"]["T12_data_eligible"] is False
    assert "G" in info["cross_section"]["q"]["CLV"] and "G" not in info["cross_section"]["q"]["neg_vr_distance"]
    assert "H" in info["cross_section"]["q"]["CLV"] and "H" not in info["cross_section"]["q"]["neg_vol20"]
    assert not info["rank_audit"]["H"]["T12_data_eligible"]
    return dict(status=PASS,routes={key:[x["tier_source"] for x in day["slate"]] for key,day in reports.items()},
                residual_recomputed_after_picks=True,finite_per_feature_subsets_distinct=True,
                anomaly=anomaly["exception"],known_pool_exception=thin["exception"])


def comparable(value):
    if isinstance(value,dict):
        return {k:comparable(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):
        return [comparable(v) for v in value]
    if isinstance(value,Fraction):
        return str(value)
    if isinstance(value,float) and isnan(value):
        return None
    return value


def s5():
    rows=bear_rows()
    base=select(1,rows)
    future=[bar(D+i,C=10**(70+i),H=10**(71+i),V=10**(65+i),amount=10**(65+i)) for i in range(1,6)]
    modified={symbol:history+list(reversed(future))+[dict(future[2],C=1)] for symbol,history in rows.items()}
    mixed_markets=[dict(D=D+i,state=5,coverage=1) for i in range(5,0,-1)]
    mixed_markets.extend([dict(D=D,state=1,coverage=.8),dict(D=D+2,state=None,coverage=0)])
    equal=comparable(base)==comparable(select(1,modified,mixed_markets))
    assert equal
    missing=select(1,dict(rows,A=[row for row in rows["A"] if row["D"]!=D-20]))
    out_of_order=select(1,dict(rows,A=rows["A"][:42]+[rows["A"][43],rows["A"][42]]+rows["A"][44:]))
    duplicate=select(1,dict(rows,A=rows["A"][:42]+[rows["A"][42]]+rows["A"][42:]))
    invalid_close=select(1,dict(rows,A=revise(rows["A"],-12,C=0)))
    assert all(isnan(x["features"]["A"]["ret20"]) and x["features"]["A"]["stage"]=="STAGE_UNKNOWN"
               for x in (missing,out_of_order,duplicate,invalid_close))
    assert out_of_order["features"]["A"]["input_status"]==duplicate["features"]["A"]["input_status"]=="ADMITTED_ORDER_OR_DUPLICATE"
    assert all("A" not in report["cross_section"]["q"]["neg_vol20"] for report in (missing,out_of_order,duplicate,invalid_close))
    unknown=select(1,rows,[dict(D=D,state=1,coverage=.8),dict(D=D,state=4,coverage=1)])
    assert unknown["market_stage"]=="UNKNOWN" and unknown["market_input_status"]=="ADMITTED_ORDER_OR_DUPLICATE"
    return dict(status=PASS,whole_D_entrypoint_invariant=equal,checks=["market stage","stock stages","vetoes",
                "cross-section and scores","slate and tiers"],future_dates_perturbed=list(range(D+1,D+6)),
                incomplete_duplicate_unordered_invalid_close_NaN=True,admitted_duplicate_market_unknown=True)


if __name__=="__main__":
    evidence={"C1":c1(),"C2":c2(),"C3":c3(),"S2":s2(),"S5":s5()}
    print(json.dumps(evidence,allow_nan=False,sort_keys=True,separators=(",",":")))
