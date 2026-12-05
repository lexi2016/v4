"""Resolved R02 predicates and layer mechanics, independent of unknown ranking rules."""
from fractions import Fraction
from math import log
from statistics import median,stdev

from primitives_r02 import bounded_rows,distinct_symbols,finite

T3="T3"
STAGE_UNKNOWN="STAGE_UNKNOWN"
MARKET_NAMES={1:"BEAR",2:"BEAR",3:"RANGE",4:"BULL",5:"BULL"}


class DictionaryIncomplete(ValueError):
    """A branch depends on undefined upstream facts or R02 rank semantics."""


def f(x):
    return Fraction(str(x))


def market_route(state,coverage):
    if type(state) is not int or not finite(coverage) or not 0<=coverage<=1:
        return "UNKNOWN"
    if f(coverage)<Fraction(4,5):
        return "UNKNOWN"
    return MARKET_NAMES.get(state,"UNKNOWN")


def stock_stage(close,ma20,ma60,ret20_log):
    if not all(finite(x) for x in (close,ma20,ma60,ret20_log)):
        return STAGE_UNKNOWN
    if close>ma20>ma60:
        return "TREND_UP"
    if close<ma20 and ret20_log<0:
        return "OVERSOLD_DEFENSE"
    return "RANGE_CHOP"


def candle(row):
    o,h,l,c,v=(row.get(k) for k in ("O","H","L","C","V"))
    if (not all(finite(x) for x in (o,h,l,c,v)) or not 0<l<=min(o,c)<=max(o,c)<=h or
        not h>l or not v>0 or row.get("halt") is not False):
        return None
    of,hf,lf,cf=map(f,(o,h,l,c))
    width=hf-lf
    return dict(upper=(hf-max(of,cf))/width,CLV=(2*cf-hf-lf)/width,bearish=cf<of)


def pair_overlap(a,b):
    lo,hi=(a.get("L"),a.get("H"))
    other_lo,other_hi=(b.get("L"),b.get("H"))
    if not all(finite(x) for x in (lo,hi,other_lo,other_hi)) or not (0<lo<=hi and 0<other_lo<=other_hi):
        return None
    lo,hi,other_lo,other_hi=map(f,(lo,hi,other_lo,other_hi))
    inter=max(0,min(hi,other_hi)-max(lo,other_lo))
    # For a disjoint pair the numerator is 0 regardless of union vs hull convention.
    extent=max(hi,other_hi)-min(lo,other_lo)
    return inter/max(extent,Fraction(1,10**12))


def prior_volume(rows):
    if len(rows)!=20 or any(not finite(r.get("V")) or r["V"]<0 for r in rows):
        return None
    v=median(f(r["V"]) for r in rows)
    return v if v>0 else None


def consecutive_tail(past,day,count):
    rows=past[-count:]
    if [r["D"] for r in rows]!=list(range(day-count+1,day+1)):
        return ()
    return rows


def veto(rows,day):
    past=bounded_rows(rows,day)
    if not past or past[-1]["D"]!=day:
        return dict(M03=None,M04=None,F4=None,market_fact_valid=False)
    bar=past[-1]
    features=candle(bar)
    if features is None:
        return dict(M03=None,M04=None,F4=None,market_fact_valid=False)
    levels=consecutive_tail(past,day,5)
    adjacent=[pair_overlap(a,b) for a,b in zip(levels[:-1],levels[1:],strict=True)]
    mean=sum(adjacent)/4 if len(adjacent)==4 and all(v is not None for v in adjacent) else None
    med=prior_volume(consecutive_tail(past,day,21)[:-1])
    vr=f(bar["V"])/med if med is not None else None
    return dict(M03=features["upper"]>=Fraction(45,100) and features["CLV"]<=0,
                M04=mean>=Fraction(65,100) if mean is not None else None,
                F4=vr>Fraction(15,10) and features["CLV"]<Fraction(-1,2) and features["bearish"] if vr is not None else None,
                upper=features["upper"],CLV=features["CLV"],VR20=vr,M04_mean=mean,market_fact_valid=True)


def log_return(previous,current):
    ratio=current/previous
    return log(ratio) if finite(ratio) and ratio>0 else log(current)-log(previous)


def day_features(rows,day):
    """Known formulas on integer consecutive exchange-session ordinals."""
    past=bounded_rows(rows,day)
    if not past or past[-1]["D"]!=day:
        return {"stage":STAGE_UNKNOWN,"rank_ret20":None,**veto(past,day)}
    close=past[-1].get("C")
    def average_close(count):
        values=[r.get("C") for r in consecutive_tail(past,day,count)]
        return sum(values)/count if values and all(finite(v) and v>0 for v in values) else None

    ma20,ma60=average_close(20),average_close(60)
    rows21=consecutive_tail(past,day,21)
    closes=[r.get("C") for r in rows21]
    close_complete=bool(closes) and all(finite(x) and x>0 for x in closes)
    ret20_log=log_return(closes[0],closes[-1]) if close_complete else None
    pairs=list(zip(closes[:-1],closes[1:],strict=True)) if close_complete else []
    log_returns=[log_return(a,b) for a,b in pairs]
    max20=max(b/a-1 for a,b in pairs) if pairs else None

    amounts=[r.get("amount") for r in consecutive_tail(past,day,20)]
    amt20=sum(amounts)/20 if amounts and all(finite(x) and x>=0 for x in amounts) else None
    amplitudes=[]
    if close_complete:
        for row,prior in zip(rows21[1:],closes[:-1],strict=True):
            high,low=row.get("H"),row.get("L")
            if not finite(high) or not finite(low) or not high>=low>0:
                break
            amplitudes.append((high-low)/prior)
    amp20=sum(amplitudes)/20 if len(amplitudes)==20 else None
    return dict(stage=stock_stage(close,ma20,ma60,ret20_log),rank_ret20=None,ret20_log_stage=ret20_log,
                vol20=stdev(log_returns) if log_returns else None,max20=max20,amt20=amt20,amp20=amp20,
                **veto(past,day))


def score_sum(components):
    if not components or any(v is None for v in components):
        return None
    return sum(components)/len(components)


def layer_order(rows):
    """A separately provided complete score, then amount descending, ticker ascending."""
    if not distinct_symbols(rows):
        raise DictionaryIncomplete("duplicate common-pool symbol")
    if any(not (finite(r["score"]) or isinstance(r["score"],Fraction)) or not finite(r["amt20"]) for r in rows):
        raise DictionaryIncomplete("rank lacks a complete scope-valid feature")
    return sorted(rows,key=lambda x:(-x["score"],-x["amt20"],x["symbol"]))


def assemble(market,known_common,t12_admitted,t3_complete):
    """Synthesis from explicit contract inputs, with no choice of R02 q population.

    t12_admitted carries independent route score/admission annotations solely in test fixtures.
    T3 may derive verified scores from the unselected residual after T1/T2.
    """
    if not distinct_symbols(known_common) or not distinct_symbols(t12_admitted):
        raise DictionaryIncomplete("true duplicate candidate")
    common={r["symbol"] for r in known_common}
    if not all(r["symbol"] in common for r in t12_admitted):
        raise DictionaryIncomplete("candidate outside common pool")
    if not callable(t3_complete):
        if not distinct_symbols(t3_complete) or not all(r["symbol"] in common for r in t3_complete):
            raise DictionaryIncomplete("duplicate or out-of-pool T3 candidate")
    slate=[]
    seen=set()
    def append(tier,rows):
        for row in layer_order(rows):
            symbol=row["symbol"]
            if len(slate)==5:
                break
            if symbol in seen:
                continue
            seen.add(symbol)
            slate.append(dict(rank=len(slate)+1,symbol=symbol,tier_source=tier,market_stage=market,
                              stock_stage=row["stock_stage"],route="T3" if tier=="T3" else market))
    if market!="UNKNOWN":
        eligible=[x for x in t12_admitted if x["stock_stage"]!=STAGE_UNKNOWN and x["market_fact_valid"] and
                  finite(x["amt20"]) and x["amt20"]>=150_000_000 and
                  all(type(x.get(k)) is bool for k in ("M03","M04","F4"))]
        strict=[x for x in eligible if not any(x[k] for k in ("M03","M04","F4")) and x["state_admission"] is True]
        append("T1",strict)
        if len(slate)<5:
            append("T2",[x for x in eligible if type(x["state_admission"]) is bool])
    if len(slate)<5:
        residual=t3_complete(frozenset(seen)) if callable(t3_complete) else t3_complete
        if not distinct_symbols(residual) or not all(r["symbol"] in common for r in residual):
            raise DictionaryIncomplete("duplicate or out-of-pool T3 candidate")
        append(T3,residual)
    if len(slate)==5:
        exception=None
    elif len(common)<5 and len(slate)==len(common):
        exception="OBJECTIVE_POOL_LT5"
    else:
        exception="DATA_UNVERIFIABLE_ANOMALY"
    return dict(slate=slate,exception=exception)
