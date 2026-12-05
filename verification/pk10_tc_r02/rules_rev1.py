"""PK10 R02 REV1 formulas. Pure research dictionary on supplied as-of rows."""
from fractions import Fraction
from math import nan

from primitives_r02 import bounded_rows,distinct_symbols,finite,linear_quantile,rank_scores
from rules_r02 import DictionaryIncomplete,STAGE_UNKNOWN,assemble,consecutive_tail,day_features,f,market_route,score_sum

AMOUNT_MIN=150_000_000
BULL_Q_MIN=Fraction(1,2)
BULL_Q_MAX=Fraction(17,20)
MAX20_CEILING=Fraction(19,200)
VOL_FLOOR=1e-8


def rev1_features(rows,day):
    """Admissible date errors mark the affected symbol unknown without sorting."""
    try:
        past=bounded_rows(rows,day)
    except ValueError:
        return {"D":day,"stage":STAGE_UNKNOWN,"ret20":nan,"M03":None,"M04":None,"F4":None,
                "market_fact_valid":False,"input_status":"ADMITTED_ORDER_OR_DUPLICATE"}
    result=day_features(past,day)
    ret20=result.pop("ret20_log_stage",None)
    result.pop("rank_ret20",None)
    result["D"]=day
    result["ret20"]=ret20 if finite(ret20) else nan
    result["input_status"]="OK" if finite(ret20) else "INCOMPLETE_CLOSE_WINDOW"
    if finite(ret20):
        closes=[f(r["C"]) for r in consecutive_tail(past,day,21)]
        result["max20_exact"]=max(current/prior-1 for prior,current in zip(closes[:-1],closes[1:],strict=True))
    return result


def finite_rank(values):
    return rank_scores(values,midpoint=True)


def range_rank(rv):
    """The single Type 7 clipping and empirical midrank kernel used by RANGE."""
    sample={symbol:value for symbol,value in rv.items() if finite(value)}
    p20=linear_quantile(sample.values(),.2)
    p80=linear_quantile(sample.values(),.8)
    clipped={symbol:min(p80,max(p20,value)) for symbol,value in sample.items()}
    return {"p20":p20,"p80":p80,"rv":sample,"clipped":clipped,"q":finite_rank(clipped)}


def rank_field(rows,extractor):
    return finite_rank({symbol:extractor(features) for symbol,features in rows.items()})


def negative(features,field):
    value=features.get(field)
    return -value if value is not None else None


def rv_mom(features):
    ret20,vol20=(features.get(k) for k in ("ret20","vol20"))
    return ret20/max(vol20,VOL_FLOOR) if finite(ret20) and finite(vol20) else None


def cross_section(market,universe):
    if market=="BEAR":
        def volume_distance(features):
            value=features.get("VR20")
            return -abs(value-Fraction(17,20)) if value is not None else None
        return {"q":{"neg_vol20":rank_field(universe,lambda row:negative(row,"vol20")),
                     "CLV":rank_field(universe,lambda row:row.get("CLV")),
                     "neg_vr_distance":rank_field(universe,volume_distance)}}
    if market=="RANGE":
        detail=range_rank({symbol:rv_mom(row) for symbol,row in universe.items()})
        return {"range":detail,
                "q":{"rv_mom_clipped":detail["q"],"neg_amp20":rank_field(universe,lambda row:negative(row,"amp20"))}}
    if market=="BULL":
        return {"q":{"ret20":rank_field(universe,lambda row:row.get("ret20")),
                     "neg_upper":rank_field(universe,lambda row:negative(row,"upper"))}}
    return {"q":{}}


def t12_scores(market,universe,ranked):
    candidates=[]
    audit={}
    for symbol,features in universe.items():
        component={name:values.get(symbol) for name,values in ranked["q"].items()}
        score=score_sum(tuple(component.values()))
        max20=features.get("max20_exact")
        q_ret20=component.get("ret20")
        if market=="BULL":
            complete=q_ret20 is not None and max20 is not None
            state_admission=BULL_Q_MIN<=q_ret20<=BULL_Q_MAX and max20<MAX20_CEILING if complete else None
        else:
            state_admission=True
        veto_complete=all(type(features[key]) is bool for key in ("M03","M04","F4"))
        eligible=score is not None and state_admission is not None and veto_complete and features["stage"]!=STAGE_UNKNOWN
        audit[symbol]={"q":component,"score":score,"state_admission":state_admission,
                       "T12_data_eligible":eligible,
                       "T1_eligible":eligible and state_admission and not any(features[k] for k in ("M03","M04","F4"))}
        if eligible:
            candidates.append(dict(symbol=symbol,stock_stage=features["stage"],amt20=features["amt20"],
                                   score=score,state_admission=state_admission,market_fact_valid=True,
                                   **{key:features[key] for key in ("M03","M04","F4")}))
    return candidates,audit


def t3_scores(features,selected):
    residual={symbol:row for symbol,row in features.items() if symbol not in selected and
              finite(row.get("amt20")) and row["amt20"]>0 and finite(row.get("vol20")) and row["vol20"]>=0}
    q_amount=rank_field(residual,lambda row:row["amt20"])
    q_low_vol=rank_field(residual,lambda row:-row["vol20"])
    return [dict(symbol=symbol,stock_stage=row["stage"],amt20=row["amt20"],
                 score=score_sum((q_amount[symbol],q_low_vol[symbol])),
                 q={"amt20":q_amount[symbol],"neg_vol20":q_low_vol[symbol]}) for symbol,row in residual.items()]


def select_at_close(day,common_pool,stock_rows,market_rows):
    """Apply V1.1 to an explicit point-in-time common pool and session-ordinal rows."""
    common_pool=tuple(common_pool)
    if type(day) is not int or not all(isinstance(symbol,str) and symbol for symbol in common_pool):
        raise DictionaryIncomplete("an explicit D and common-pool symbols are required")
    common=[{"symbol":symbol} for symbol in common_pool]
    if not distinct_symbols(common):
        raise DictionaryIncomplete("duplicate common-pool symbol")
    try:
        past_market=bounded_rows(market_rows,day)
        market_row=past_market[-1] if past_market and past_market[-1]["D"]==day else {}
        market_status="OK" if market_row else "MISSING_D"
    except ValueError:
        market_row={}
        market_status="ADMITTED_ORDER_OR_DUPLICATE"
    market=market_route(market_row.get("state"),market_row.get("coverage"))
    features={symbol:rev1_features(stock_rows.get(symbol,()),day) for symbol in common_pool}
    liquid={symbol:row for symbol,row in features.items() if row["market_fact_valid"] and
            finite(row.get("amt20")) and row["amt20"]>=AMOUNT_MIN}
    cross=cross_section(market,liquid)
    t12,audit=t12_scores(market,liquid,cross) if market!="UNKNOWN" else ([],{})
    residual={}

    def remaining(selected):
        candidates=t3_scores(features,selected)
        residual.update((row["symbol"],row) for row in candidates)
        return candidates

    result=assemble(market,common,t12,remaining)
    for pick in result["slate"]:
        src=residual if pick["tier_source"]=="T3" else audit
        rank=src[pick["symbol"]]
        pick.update(score=rank["score"],q=rank["q"])
    return dict(D=day,market_stage=market,market_input_status=market_status,common_pool_size=len(common),U_liq=tuple(liquid),
                features=features,cross_section=cross,rank_audit=audit,T3_residual=residual,**result)
