"""One bounded native pass, frozen taxonomy classes and matched trade cohorts."""
from types import SimpleNamespace

import numpy as np

import native_evo as native
import rules_evo as evo
import signals as historical

TACTICS = ("T01","T02","T03","T04","T05","T06","T07A","T07B","T08","T09","T10","HOT_STAGNANT","FAILED_BREAKDOWN")
FAMILIES = ("NONHIGH_TURN_PULLBACK","HOT_STAGNANT","FAILED_BREAKDOWN")
HORIZONS = (2,5,10,20)
FIELDS = ("close_over_W","close_over_Y","body_ratio","upper_shadow_ratio","day_ret","vr5","amp60","l2_rel_breadth")
FLAGS = ("BREAK_SIGNAL_LOW","BREAK_W","BREAK_Y","VOL_BIG_YIN")
HIGH = .554590
YEARS = tuple(range(2019,2024))
CHAR = (1 << np.arange(len(TACTICS))).astype(np.uint16)


def assign_temperature(breadth):
    b = np.asarray(breadth)
    if not np.isfinite(b).all() or np.any(b[:5] >= HIGH):
        raise ValueError("missing breadth or need D-5 history before classifying an opening high day")
    t = np.select([b<.20,b<.3491,b<HIGH],[1,2,3],default=4).astype(np.int8)
    b5 = np.full(len(b),np.nan)
    b5[5:] = b[5:]-b[:-5]
    t[(t==4)&(b5<0.)]=5
    return t,b5


def ground_native(entry,tape,state,cal,offset,prices,raw,quote,eligible,above):
    facts=historical.additional(entry,tape,state,cal,offset,prices,raw,quote)
    close,opening,low,slots,mean=quote
    _,source=native.act092.module_refs()
    rows=np.frombuffer(raw,dtype=source.NATIVE)
    idx=np.searchsorted(cal,rows["date"])
    traded=((idx<len(cal))&(cal[np.minimum(idx,len(cal)-1)]==rows["date"])&
            source.price_mask(rows)&(rows["volume"]>0))
    if not np.array_equal(idx[traded],slots):
        raise ValueError("structure clock is not the exact signed positive-volume native bar clock")
    rows=rows[traded]
    current=slots>=offset
    loc=slots[current]-offset
    n=len(state["dates"])
    w,y=native.white_yellow(close,mean,native.source.emastep)
    h=rows["high"].astype(float)/rows["close"]*close
    rng=h-low
    r=np.r_[np.nan,close[1:]/close[:-1]-1.]
    move=np.r_[False,opening[1:]!=close[:-1]]
    one=(rows["high"]==rows["low"])&move
    vr5=rows["volume"].astype(float)/mean(rows["volume"].astype(float),5)
    with np.errstate(invalid="ignore",divide="ignore"):
        body=np.divide(close-opening,rng,where=rng>0.,out=np.full(len(close),np.nan))
        upper=np.divide(h-np.maximum(opening,close),rng,where=rng>0.,out=np.full(len(close),np.nan))
        rel_w,rel_y=close/w-1.,close/y-1.
    # Source integer high=low, potentially a tiny floating-point adjusted range.
    zero=rows["high"]==rows["low"]
    body[zero],upper[zero]=np.nan,np.nan
    arrays={name:np.full(n,np.nan) for name in (*FIELDS[:6],"W","Y","low")}
    for name,arr in zip(arrays,(rel_w,rel_y,body,upper,r,vr5,w,y,low),strict=True):
        arrays[name][loc]=arr[current]
    one_full=np.zeros(n,bool)
    one_full[loc]=one[current]
    if not np.array_equal((prices["one_price_up"]&prices["good"]), prices["one_price_up"]&one_full):
        raise ValueError("new one-price directional proxy did not encompass signed buy exclusion")
    amount,_=native.act092.aligned_amount_shape(raw,state,cal,offset)
    slot=tape["d"].astype(int)
    allowed=((tape["daily"]==1)&(tape["flags"][:,10]==0)&
             (amount[slot]>=native.act092.MIN_AMOUNT_SUM)&(amount[slot]<native.act092.MAX_AMOUNT_SUM))
    legacy=slot[allowed]
    bits=np.zeros(n,dtype=np.uint16)
    bits[legacy]=(((tape["flags"][allowed,:10]==1)*CHAR[:10]).sum(axis=1)).astype(np.uint16)
    for k,bit in (("T10",CHAR[10]),(historical.FAILED,CHAR[12])):
        d=[d for d,_ in facts[k]]
        bits[d] |= bit
    return dict(**arrays,bits=bits,one_direction=one_full,breadth_known=eligible,breadth_above=above,
                stock_R20=facts["stock_R20"],white_distance=facts["white_distance"],
                T10=facts["T10"],raw_T03=facts["raw_T03"])


def watch(stock,state,cal,offset):
    entry,tape,digest=stock
    inputs,source=native.act092.module_refs()
    read=[]
    quote=[]
    def once(which):
        if read or which is not entry:
            raise ValueError("raw native prefix not owned or more than one read")
        read.append(inputs.read_prefix(which))
        return read[0]
    def save(*args):
        if quote:
            raise ValueError("native quote kernel invoked twice")
        quote.append(args)
        return native.source.habits(*args)
    compute=native.act092.shadow(native.source.compute_stock,module_refs=lambda:(SimpleNamespace(read_prefix=once),source),
                                habits=save)
    code,prices,bench10,valid,above,actual,last=compute(entry,digest,True,state,cal,offset)
    if len(read)!=1 or len(read[0])!=actual or len(quote)!=1:
        raise ValueError("ACT097 one-prefix consumption did not reconcile")
    facts=ground_native(entry,tape,state,cal,offset,prices,read[0],quote[0],valid,above)
    cases=tuple(bench10 if h==10 else native.act092.shadow(native.source.benchmark_outcomes,HORIZON=h)(prices)
                for h in HORIZONS)
    return code,prices,cases,actual,last,facts


def collect(state,entries,candidates,workers,examples=False):
    runner=native.act092.shadow(native.collect,HORIZONS=HORIZONS,watch=watch)
    return runner(state,entries,candidates,workers,examples=examples)


def hot_paths(facts,prices,mapping,breadth):
    _,promoted,_=evo.heat_state(prices,facts,mapping,len(breadth))
    t10,t03=evo.detached_t10(facts,len(breadth))
    count=0
    for d in np.flatnonzero(breadth>=evo.HIGH):
        q=promoted[d] & (t03[d].keys() | t10[d].keys())
        for code in q:
            facts[code]["bits"][d] |= CHAR[11]
        count+=len(q)
    return count


def l2_paths(facts,mapping,n):
    groups={}
    for c,q in facts.items():
        if c not in mapping:
            continue
        label=mapping[c]
        if label not in groups:
            groups[label]=[np.zeros(n,np.int32),np.zeros(n,np.int32)]
        below,above=groups[label]
        below+=q["breadth_known"]
        above+=q["breadth_above"]
    if any(np.any(known<above) for known,above in groups.values()):
        raise ValueError("L2 MA60 numerator/denominator impossible")
    return groups


def flatten(prices,facts,l2,mapping,breadth):
    """Analytic rows share one (signal index, ticker) identity across classes."""
    a={k:[] for k in ("d","ticker_i","bits","one_d","has_d1","entry_observed","one_d1","entry","gross","feature","first_flag","remain_gross")}
    n=len(breadth)
    tickers=sorted(facts)
    for j,c in enumerate(tickers):
        q,f=prices[c],facts[c]
        d=np.flatnonzero(f["bits"])
        m=len(d)
        if not m:
            continue
        next_d=np.minimum(d+1,n-1)
        a["d"].append(d)
        a["ticker_i"].append(np.full(m,j,dtype=np.int32))
        a["bits"].append(f["bits"][d])
        a["one_d"].append(f["one_direction"][d])
        a["has_d1"].append(d+1<n)
        entry_obs=(d+1<n)&q["good"][next_d]
        a["entry_observed"].append(entry_obs)
        a["one_d1"].append(entry_obs&f["one_direction"][next_d])
        entry=entry_obs&q["buy"][next_d]&~f["one_direction"][next_d]&~f["one_direction"][d]
        a["entry"].append(entry)
        g=np.full((m,len(HORIZONS)),np.nan)
        for i,h in enumerate(HORIZONS):
            ends=np.minimum(d+h,n-1)
            ok=entry&(d+h<n)&q["sell"][ends]
            g[ok,i]=q["close"][ends[ok]]/q["open"][next_d[ok]]
        a["gross"].append(g)
        struct=np.full((m,len(FIELDS)),np.nan)
        for i,key in enumerate(FIELDS[:6]):
            struct[:,i]=f[key][d]
        struct[:,6]=q["amplitude"][d]
        group=mapping.get(c)
        if group in l2:
            size,above=l2[group]
            struct[:,7]=np.divide(above[d],size[d],out=np.full(m,np.nan),where=size[d]>0)-breadth[d]
        a["feature"].append(struct)
        off=np.arange(1,4)
        e=np.minimum(d[:,None]+off,n-1)
        present=(d[:,None]+off<n)&q["good"][e]
        current=q["close"][e]
        signal=f["low"][d,None]
        w,y=f["W"][e],f["Y"][e]
        dr,vr=f["day_ret"][e],f["vr5"][e]
        hit=(current<signal,current<w,current<y,(dr<=-.04)&(vr>=1.5))
        known=tuple(present&valid for valid in (np.isfinite(signal),np.isfinite(w),np.isfinite(y),
                                              np.isfinite(dr)&np.isfinite(vr)))
        first=np.full((m,len(FLAGS)),-1,np.int8)
        remain=np.full((m,len(FLAGS)),np.nan)
        for fidx,(flags,exist) in enumerate(zip(hit,known,strict=True)):
            observed=flags&exist
            any_observed=observed.any(axis=1)
            first[(~any_observed)&exist.all(axis=1),fidx]=0
            first[any_observed,fidx]=observed.argmax(axis=1)[any_observed]+1
            pair=any_observed&np.isfinite(g[:,2])
            remain[pair,fidx]=q["close"][d[pair]+10]/q["close"][d[pair]+first[pair,fidx]]
        a["first_flag"].append(first)
        a["remain_gross"].append(remain)
    out={k:np.concatenate(v,axis=0) for k,v in a.items()}
    out["tickers"]=tickers
    if len(np.unique(out["d"]*len(tickers)+out["ticker_i"]))!=len(out["d"]):
        raise ValueError("event analytic alignment is not unique by D, ticker")
    if np.any(np.isfinite(out["gross"])&~out["entry"][:,None]):
        raise ValueError("nominal trade lacks available D+1 opening")
    return out


def family_masks(ev,temperature):
    b,d=ev["bits"],ev["d"]
    return {
        FAMILIES[0]: ((b&(CHAR[10]|CHAR[0]|CHAR[2]|CHAR[5]))!=0)&(temperature[d]<4),
        FAMILIES[1]: (b&CHAR[11])!=0,
        FAMILIES[2]: (b&CHAR[12])!=0,
    }
