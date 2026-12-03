"""Layer/date equal-weight taxonomy and common noncircular block inference."""
from hashlib import sha256
from math import ceil,fsum,isfinite

import numpy as np

from account103 import KEEP,NON,MISSING,NAMES,RANK_GROUPS,SEED
from evaluation import account_window, check, paired_window
from family099 import LEGACY
from partition102 import require

WINDOWS={"main":20190102,"pft":20200117}
YEARS=tuple(range(2019,2024))
BLOCK,B,ALPHA=60,10000,.0125
ORDER=("F1_label","F2_label","F1_A_minus_P","F2_A_minus_P")


def taxonomy(raw,labels,eligible_returns,dates,regimes,first):
    start=dates.index(first)
    layers=[]; daily=[None]*(len(dates)-start)
    tall={k:0 for k in ("rows","KEEP","nonKEEP","MISSING","nominal_pair","nominal_MISSING","missing_nominal",
                       "common_support_rows","nonmissing_nominal_excluded_for_no_common_layer")}
    layer_count=0
    for d in range(start,len(dates)):
        layer_means=[]
        y=raw[d]
        for left,right in ((0,5),(5,10),(10,len(y))):
            rows=y[left:right]
            if not rows:
                continue
            c=[0,0,0]; v=[[],[],[]]
            for i,(_,ticker,_,_) in enumerate(rows,left):
                code=labels[d][i]
                c[code]+=1
                score=eligible_returns.get((d,ticker))
                if score is not None:
                    v[code].append(score)
            n=sum(c); q=sum(map(len,v))
            tall["rows"]+=n
            tall["KEEP"]+=c[KEEP]; tall["nonKEEP"]+=c[NON]; tall["MISSING"]+=c[MISSING]
            tall["nominal_pair"]+=q
            tall["nominal_MISSING"]+=len(v[MISSING])
            tall["missing_nominal"]+=n-q
            a,b=v[KEEP],v[NON]
            m1=fsum(a)/len(a) if a else None
            m0=fsum(b)/len(b) if b else None
            if a and b:
                diff=m1-m0
                layer_means.append(diff)
                layer_count+=1
                tall["common_support_rows"]+=len(a)+len(b)
            else:
                diff=None
                tall["nonmissing_nominal_excluded_for_no_common_layer"]+=len(a)+len(b)
            layers.append([dates[d],int(regimes[d]),RANK_GROUPS[min(left//5,2)],
                           c[KEEP],c[NON],c[MISSING],len(a),len(b),len(v[MISSING]),m1,m0,diff])
        if layer_means:
            daily[d-start]=fsum(layer_means)/len(layer_means)
    support=[(D,x) for D,x in zip(dates[start:],daily,strict=True) if x is not None]
    n=len(support)
    years=sorted({d//10000 for d,_ in support})
    months=sorted({d//100 for d,_ in support})
    agree=len(months)>=30 and set(years)==set(YEARS)
    require(tall["rows"]==tall["missing_nominal"]+tall["nominal_MISSING"]+tall["common_support_rows"]
            +tall["nonmissing_nominal_excluded_for_no_common_layer"],"taxonomy exclusions not exhaustive")
    slo={}
    for y in YEARS:
        picked=[v for D,v in support if D//10000!=y]
        slo[str(y)]=dict(days=len(picked),value=fsum(picked)/len(picked) if picked else None)
    return dict(layer_columns=["D","R","rank_stratum","raw_KEEP","raw_nonKEEP","raw_MISSING","paired_KEEP",
                               "paired_nonKEEP","paired_MISSING","KEEP_excess","nonKEEP_excess","delta"],
                layer_rows=layers,tallies=tall,raw_excluded_count=tall["rows"]-tall["common_support_rows"],
                raw_excluded_share=1-tall["common_support_rows"]/tall["rows"] if tall["rows"] else None,
                support_layers=layer_count,support_days=n,support_months=months,support_years=years,
                G2_support_status="PASS" if agree else "INCONCLUSIVE",
                date_mean=fsum(v for _,v in support)/n if n else None,paired_daily=daily,leave_one_year_out=slo)


def bootstrap(cols,dates):
    n=len(dates)
    require(n>=BLOCK and len(cols)==4 and all(len(x)==n for x in cols),"inferential date grid mismatches")
    matrix=np.array(cols,dtype=float).T
    full=np.arange(BLOCK)
    k=ceil(n/BLOCK)
    gen=np.random.Generator(np.random.PCG64(SEED))
    starts=gen.integers(0,n-BLOCK+1,size=(B,k),dtype=np.int32)
    pieces=[]
    for j in range(0,B,128):
        sample=(starts[j:j+128,:,None]+full).reshape((-1,k*BLOCK))[:,:n]
        whole=matrix[sample]
        cnt=np.sum(np.isfinite(whole),axis=1)
        v=np.full(cnt.shape,np.nan)
        np.divide(np.nansum(whole,axis=1),cnt,where=cnt>0,out=v)
        pieces.append(v)
    draws=np.concatenate(pieces)
    out={}
    for i,name in enumerate(ORDER):
        finite=draws[np.isfinite(draws[:,i]),i]
        good=matrix[np.isfinite(matrix[:,i]),i]
        base=float(np.mean(good)) if len(good) else None
        lower,upper=(float(x) for x in np.quantile(finite,[ALPHA,1.-ALPHA],method="linear")) if len(finite) else (None,None)
        out[name]=dict(mean=base,finite_days=len(good),usable_draws=len(finite),lower98_75=lower,upper98_75=upper,
                       passed=lower is not None and lower>0,decisive_reverse=upper is not None and upper<0)
    return dict(terms=out,dates=dates,seed=SEED,blocks_per_draw=k,block_length=BLOCK,replicates=B,alpha_one_sided=ALPHA,
                sampled_noncyclic_start_sha256=sha256(starts.astype("<i4",copy=False).tobytes()).hexdigest())


def cash_metrics(book,dates,benchmark,first,*,selected=None):
    start=dates.index(first)
    out=account_window(book,dates,start,len(dates)-1)
    if benchmark is None:
        return out
    pairs={}
    for d,rows in enumerate(book["nominal"]):
        current=[v for c,v in rows if selected is None or (d,c) in selected]
        if current:
            pairs[d]=(fsum(current)/len(current),float(benchmark[d]),len(current))
    return dict(**out,**paired_window(pairs,dates,start,len(dates)-1))


def get_gates(accounts,tax,boot):
    supports={f:tax["main"]["40"][f]["G2_support_status"] for f in NAMES}
    g2=all(v=="PASS" for v in supports.values())
    terms=boot["main"]["40"]["terms"]
    positive=all(v["passed"] for v in terms.values())
    inverse=[key for key,v in terms.items() if v["decisive_reverse"]]
    inconclusive=[key for key,v in terms.items() if not v["passed"] and not v["decisive_reverse"]]
    caps={}
    for w in WINDOWS:
        caps[w]={}
        for f in NAMES:
            a,o=(accounts[w]["40"][f][k] for k in ("A","O"))
            caps[w][f]={k:check(a[k],o[k],op) for k,op in
                        (("account_CAGR",">="),("MaxDD","<="),("ES05_nav_daily",">="))}
    g4=all(row["passed"] for a in caps.values() for f in a.values() for row in f.values())
    leave={f:tax["main"]["40"][f]["leave_one_year_out"] for f in NAMES}
    lower=[q["value"] for x in leave.values() for q in x.values()]
    g5=all(x is not None and x>0 for x in lower)
    if g2 and positive and g4 and g5:
        closure="SHADOW_ELIGIBLE"
        reasons=["FROZEN_G1_TO_G5_PASS"]
    elif not g2:
        closure="INCONCLUSIVE"
        reasons=["COMMON_SUPPORT_TOO_SMALL"]
    elif inverse or not g4:
        closure="FAIL"
        reasons=(["DECISIVE_REVERSE"] if inverse else [])+(["ACCOUNT_CONTRADICTION"] if not g4 else [])
    elif not positive:
        closure="INCONCLUSIVE"
        reasons=["FAMILY_WISE_LOWER_BOUND_TOUCHES_OR_CROSSES_ZERO"]
    elif any(x is not None and x<0 for x in lower):
        closure="FAIL"
        reasons=["LEAVE_YEAR_NEGATIVE"]
    else:
        closure="INCONCLUSIVE"
        reasons=["LEAVE_YEAR_BORDERLINE_OR_UNDEFINED"]
    return dict(G1="PASS",G2=dict(status="PASS" if g2 else "INCONCLUSIVE",families=supports),
                G3=dict(status="PASS" if positive else "FAIL" if inverse else "INCONCLUSIVE",
                        reverse=inverse,uncertain=inconclusive,terms=terms,
                        PFT_direction_consistency={k:v["mean"] is not None and v["mean"]>0
                                                   for k,v in boot["pft"]["40"]["terms"].items()}),
                G4=dict(status="PASS" if g4 else "FAIL",per_window=caps),
                G5=dict(status="PASS" if g5 else "FAIL",per_family=leave),
                G6=dict(status=closure,reasons=reasons,G3_uncertainty_retained=bool(inconclusive)))
