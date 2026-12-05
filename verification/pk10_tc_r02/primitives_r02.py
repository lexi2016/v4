"""Pure percentile and causality helpers for the R02 synthetic contract."""
from collections import Counter
from fractions import Fraction
from math import isfinite


def finite(value):
    return not isinstance(value,bool) and isinstance(value,(int,float)) and isfinite(value)


def linear_quantile(values,p):
    """ACT117 finite ascending linear quantile, using the two bounding values."""
    if not 0<=p<=1:
        raise ValueError("percentile outside [0, 1]")
    xs=sorted(v for v in values if finite(v))
    if not xs:
        return None
    index=Fraction(str(p))*(len(xs)-1)
    left=int(index)
    f=index-left
    if not f:
        return xs[left]
    return xs[left]+(xs[left+1]-xs[left])*float(f)


def rank_scores(values,midpoint):
    """Ascending average rank. Missing fields are never assigned an implicit rank."""
    rows=sorted(((v,key) for key,v in values.items() if isinstance(v,Fraction) or finite(v)))
    n=len(rows)
    offset=1 if midpoint else 0
    result={}
    start=0
    while start<n:
        stop=start+1
        while stop<n and rows[stop][0]==rows[start][0]:
            stop+=1
        # Positions 1..n. Average positions start+1...stop.
        rank=Fraction(start+1+stop-offset,2*n)
        for _,key in rows[start:stop]:
            result[key]=rank
        start=stop
    return result


def bounded_rows(rows,end):
    """Select at most D, then validate without a future-row dependency."""
    past=[]
    for row in rows:
        key=row.get("D")
        if type(key) is not int:
            raise ValueError("integer exchange-session ordinal required")
        if key<=end:
            past.append(row)
    keys=[r["D"] for r in past]
    if keys!=sorted(keys):
        raise ValueError("unordered admissible daily records")
    if len(set(keys))!=len(keys):
        raise ValueError("duplicate admissible daily records")
    return past


def distinct_symbols(rows):
    counts=Counter(r["symbol"] for r in rows)
    return max(counts.values(),default=1)==1
