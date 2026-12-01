"""Once-only legal outcomes, R4 close trigger / next exact open and sampled scalar QA."""
from hashlib import sha256
import numpy as np

from hist_inputs import module_refs
from golden import CELLS,PRIOR_TAPE_INDICES,board

CAUSES=("VALID","RIGHT_CENSORED_2023","ENTRY_MISSING_OR_INVALID","EXIT_MISSING_OR_INVALID",
        "CORPORATE_ACTION_UNRESOLVED","R4_CLOSE_PATH_UNOBSERVABLE","R4_EXACT_NEXT_OPEN_MISSING")
MODELS=("NO_STOP_T5","NO_STOP_T10","NO_STOP_T20","R4_T10","R4_T20")
HORIZONS=(5,10,20,10,20)
COST=.002
WORK={}


def init(state,samples,top):
    raw,metrics=module_refs()
    WORK.update(cal=np.asarray(state["calendar"]),n=len(state["dates"]),offset=len(state["calendar"])-len(state["dates"]),
                actions=state["actions"],bucket=state["breadth_bucket"],qa=samples,top=top)
    raw.install_guard("compute")


def grid(entry,expected):
    raw,metrics=module_refs()
    data=raw.read_prefix(entry)
    if sha256(data).hexdigest()!=expected:
        raise ValueError("legal native bytes do not match sealed ACT082")
    src=np.frombuffer(data,dtype=metrics.NATIVE)
    cal=WORK["cal"]
    days=np.searchsorted(cal,src["date"])
    matches=days<len(cal)
    matches&=cal[np.minimum(days,len(cal)-1)]==src["date"]
    qualified=matches&metrics.price_mask(src)
    indexed=days[qualified]-WORK["offset"]
    records=src[qualified]
    f,_=metrics.adjustments(records["date"],records["close"]*.01,WORK["actions"].get(entry["code"],[]))
    n=WORK["n"]
    x={name:np.full(n,np.nan) for name in ("o","c","l","previous_l","raw_o","raw_c")}
    x.update(present=np.zeros(n,bool),active=np.zeros(n,bool),action=np.zeros(n,bool),one_price=np.zeros(n,bool))
    legal=indexed>=0
    rows=records[legal]
    idx=indexed[legal]
    for t,name in (("o","open"),("c","close"),("l","low")):
        x[t][idx]=rows[name]*.01*f[legal]
    x["raw_o"][idx]=rows["open"]*.01
    x["raw_c"][idx]=rows["close"]*.01
    x["present"][idx]=True
    x["active"][idx]=rows["volume"]>0
    x["action"][idx]=~np.isfinite(f[legal])
    x["one_price"][idx]=rows["high"]==rows["low"]
    prior_active=np.flatnonzero(records["volume"]>0)
    where=prior_active[indexed[prior_active]>=0]
    previous=np.searchsorted(prior_active,where)-1
    good=previous>=0
    ai=prior_active[previous[good]]
    x["previous_l"][indexed[where[good]]]=records["low"][ai]*.01*f[ai]
    # Independent QA locates the previous active ticker bar with a scalar
    # search of full source indices, not the vector lookup above.
    x["qa_stock_active_indices"]=indexed[prior_active]
    x["qa_stock_active_ls"]=records["low"][prior_active]*.01*f[prior_active]
    return x,len(data)


def baseline(ids,h,x):
    n=len(x["o"])
    en,ex=np.minimum(ids+1,n-1),np.minimum(ids+h,n-1)
    en_ok=x["present"][en]&(x["action"][en]|(np.isfinite(x["o"][en])&(x["o"][en]>0)))
    ex_ok=x["present"][ex]&(x["action"][ex]|(np.isfinite(x["c"][ex])&(x["c"][ex]>0)))
    cause=np.select((ids+h>=n,~en_ok,~ex_ok,x["action"][ids]|x["action"][en]|x["action"][ex]),(1,2,3,4),default=0)
    valid=cause==0
    net=np.full(len(ids),np.nan)
    net[valid]=x["c"][ex[valid]]/x["o"][en[valid]]-1.-COST
    return cause,net,np.where(valid,ex,-1),np.full(len(ids),-1),np.zeros(len(ids),np.uint8),valid&(x["one_price"][en]|x["one_price"][ex])


def stop(ids,h,x):
    n=len(x["o"])
    enter=ids+1
    size=len(ids)
    cause=np.full(size,-1,np.int8)
    net=np.full(size,np.nan)
    exit=np.full(size,-1)
    trigger=np.full(size,-1)
    flags=np.zeros(size,np.uint8)
    price_grid=x["o"]
    en=np.minimum(enter,n-1)
    cause[enter>=n]=1
    not_valid=~x["present"][en]|(~x["action"][en]&(~np.isfinite(price_grid[en])|(price_grid[en]<=0)))
    cause[(cause<0)&not_valid]=2
    cause[(cause<0)&(x["action"][ids]|x["action"][en])]=4
    for deviation in range(1,h+1):
        ix=np.flatnonzero(cause<0)
        if not len(ix):
            break
        t=ids[ix]+deviation
        in_scope=t<n
        cause[ix[~in_scope]]=1
        ix,t=ix[in_scope],t[in_scope]
        corporate=x["action"][t]
        cause[ix[corporate]]=4
        observed=(~corporate)&x["active"][t]&np.isfinite(x["c"][t])&np.isfinite(x["previous_l"][t])
        cause[ix[(~corporate)&(~observed)]]=5
        ix,t=ix[observed],t[observed]
        a=x["c"][t]<x["previous_l"][t]
        b=(x["c"][t]<=price_grid[en[ix]]) if deviation==3 else np.zeros(len(t),bool)
        detected=a|b
        q,t_hits=ix[detected],t[detected]
        trigger[q]=t_hits
        flags[q]=a[detected].astype(np.uint8)+2*b[detected].astype(np.uint8)
        proposed=t_hits+1
        within=proposed<n
        cause[q[~within]]=1
        q,proposed=q[within],proposed[within]
        has_open=x["present"][proposed]&x["active"][proposed]
        cause[q[~has_open]]=6
        corp=has_open&x["action"][proposed]
        cause[q[corp]]=4
        usable=(has_open&~corp)&np.isfinite(price_grid[proposed])&(price_grid[proposed]>0)
        cause[q[has_open&~corp&~usable]]=6
        append,actual=q[usable],proposed[usable]
        cause[append]=0
        exit[append]=actual
        net[append]=price_grid[actual]/price_grid[en[append]]-1.-COST
        if deviation==h:
            q,expire=ix[~detected],t[~detected]
            cause[q]=0
            exit[q]=expire
            net[q]=x["c"][expire]/price_grid[en[q]]-1.-COST
    valid=cause==0
    if np.any(cause<0) or not np.all(np.isfinite(net[valid])):
        raise ValueError("R4 classifications did not close")
    return cause,net,exit,trigger,flags,valid&(x["one_price"][en]|x["one_price"][np.maximum(exit,0)])


def scalar(df,h,x,do_stop):
    n=len(x["o"])
    entry=df+1
    end=df+h
    if entry>=n or (not do_stop and end>=n):
        return 1,np.nan,-1,-1,0
    if not x["present"][entry] or (not x["action"][entry] and not np.isfinite(x["o"][entry])):
        return 2,np.nan,-1,-1,0
    if not do_stop:
        if not x["present"][end] or (not x["action"][end] and not np.isfinite(x["c"][end])):
            return 3,np.nan,-1,-1,0
        if any(x["action"][i] for i in (df,entry,end)):
            return 4,np.nan,-1,-1,0
        return 0,x["c"][end]/x["o"][entry]-1.-COST,end,-1,0
    if x["action"][df] or x["action"][entry]:
        return 4,np.nan,-1,-1,0
    prior=x["qa_stock_active_indices"]
    for t in range(entry,end+1):
        if t>=n:
            return 1,np.nan,-1,-1,0
        if x["action"][t]:
            return 4,np.nan,-1,-1,0
        prior_index=int(np.searchsorted(prior,t))-1
        if not x["active"][t] or prior_index<0 or not np.isfinite(x["qa_stock_active_ls"][prior_index]):
            return 5,np.nan,-1,-1,0
        a=x["c"][t]<x["qa_stock_active_ls"][prior_index]
        b=(t==df+3 and x["c"][t]<=x["o"][entry])
        if a or b:
            code=int(a)+2*int(b)
            exit=t+1
            if exit>=n:
                return 1,np.nan,-1,t,code
            if not x["present"][exit] or not x["active"][exit]:
                return 6,np.nan,-1,t,code
            if x["action"][exit]:
                return 4,np.nan,-1,t,code
            if not np.isfinite(x["o"][exit]):
                return 6,np.nan,-1,t,code
            return 0,x["o"][exit]/x["o"][entry]-1.-COST,exit,t,code
    return 0,x["c"][end]/x["o"][entry]-1.-COST,end,-1,0


def qa_flags(d,tape):
    market=WORK["bucket"][d]
    wx,rr=tape["daily"],tape["rank"]
    signal=tape["flags"]
    if market==2 or wx in (2,3) or signal[10]==1:
        return 0,0
    if market>1 or rr>2:
        return 2,0
    truth=[(i,signal[PRIOR_TAPE_INDICES[i]]) for i in CELLS.get((market,rr),())]
    known=[i for i,v in truth if v==1]
    if not known and all(v==0 for _,v in truth):
        return 0,0
    if wx!=1 or signal[10]!=0 or not known:
        return 2,0
    return 1,sum(2**i for i in known)


def stock(payload):
    e,upstream,sha,days,category,rows=payload
    if not np.array_equal(upstream["d"],days):
        raise ValueError("ACT083 parent/A dates differ")
    code=e["code"]
    x,n=grid(e,sha)
    val=(category<=1)
    chosen=days[val].astype(int)
    r=[baseline(chosen,h,x) for h in HORIZONS[:3]]+[stop(chosen,h,x) for h in HORIZONS[3:]]
    actual=dict(zip(chosen,range(len(chosen)),strict=True))
    audited_rows=audited_outcomes=0
    row_map={int(q["d"]):q for q in rows}
    for sample in WORK["qa"]:
        j=np.searchsorted(days,sample)
        if j>=len(days) or days[j]!=sample:
            continue
        audited_rows+=1
        expected,mask=qa_flags(sample,upstream[j])
        if category[j]!=expected or (expected==1 and row_map[sample]["mask"]!=mask):
            raise ValueError(f"{code} independent portfolio eligibility mismatch at {sample}")
        if expected>1:
            continue
        i=actual[sample]
        for z,h in enumerate(HORIZONS):
            c,y,ex,t,fl=scalar(sample,h,x,z>=3)
            vc,vy,vex,vt,vfl,_=r[z]
            if (c!=vc[i] or ex!=vex[i] or t!=vt[i] or fl!=vfl[i]
                    or not np.isclose(y,vy[i],atol=2e-12,rtol=2e-12,equal_nan=True)):
                raise ValueError(f"{code} independent R4/BASE endpoint mismatch at {sample}")
            audited_outcomes+=1
    entry_days=rows["d"].astype(int)+1
    en=np.minimum(entry_days,len(x["o"])-1)
    in_scope=entry_days<len(x["o"])
    return dict(code=code,board=board(code),days=days,category=category,rows=rows,chosen=chosen,results=r,
               entry_adjusted=np.where(in_scope,x["o"][en],np.nan),entry_raw=np.where(in_scope,x["raw_o"][en],np.nan),
               stop_exit_O=x["raw_o"],stop_exit_C=x["raw_c"],raw_bytes=n,qa_rows=audited_rows,qa_outcomes=audited_outcomes)
