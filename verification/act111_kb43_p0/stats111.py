"""Calendar-joint stationary draws, conditional cohorts and immutable five slots."""
import numpy as np

B = 9_999
BLOCK = 20
SEED = 430120261204
SLOTS = ("G1_2A", "G1_2B", "G2_3C", "G3_4C", "G4_4B")


def val(x):
    return float(x) if np.isfinite(x) else None


def avg(x):
    a = np.asarray(x)
    a = a[np.isfinite(a)]
    return float(np.mean(a)) if len(a) else None


def sampled_calendar(dates):
    rng = np.random.Generator(np.random.PCG64(SEED))
    ix = np.empty((B,len(dates)), np.int16)
    calendar_year = dates//10_000
    for year in np.unique(calendar_year):
        ids = np.flatnonzero(calendar_year == year)
        size = len(ids)
        start = rng.integers(size,size=(B,size),dtype=np.int16)
        restart = rng.random((B,size)) < (1/BLOCK)
        ix[:,ids[0]] = start[:,0] + ids[0]
        for j in range(1,size):
            previous = ix[:,ids[j-1]]-ids[0]
            ix[:,ids[j]] = ids[0] + np.where(restart[:,j],start[:,j],(previous+1)%size)
    return ix


def scalar_es(x):
    a = np.sort(np.asarray(x))
    a = a[np.isfinite(a)]
    if not len(a):
        return None,0
    m = .05*len(a)
    left = int(np.floor(m))
    f = m-left
    return float((a[:left].sum()+(f*a[left] if f else 0.))/m),left+int(f>0)


def vector_es(x):
    a = np.sort(x, axis=1)
    counts = np.isfinite(a).sum(axis=1)
    m = .05*counts
    left = m.astype(int)
    ranks = np.arange(a.shape[1])
    weighted = np.where(np.isfinite(a),a,0.) * np.clip(m[:,None]-ranks[None,:],0.,1.)
    return np.divide(weighted.sum(axis=1),m,out=np.full(len(a),np.nan),where=m>0)


def test(x, dates_ix, samples, y=None, *, tail=False):
    local = x[dates_ix]
    paired = None if y is None else y[dates_ix]
    keep = np.isfinite(local)
    if paired is not None:
        keep &= np.isfinite(paired)
    if not keep.any():
        return dict(theta=None,p=None,ci95=None,n_dates=0,n_tail=None,valid_draws=0)
    local = np.where(keep,local,np.nan)
    if paired is not None:
        paired = np.where(keep,paired,np.nan)
    if tail:
        ex,n = scalar_es(local)
        ey = scalar_es(paired)[0]
        estimate=ex-ey
    else:
        difference=local if paired is None else local-paired
        estimate,n=avg(difference),None
    draw = np.full(B,np.nan)
    for i in range(0,B,400):
        inner = samples[i:i+400][:,dates_ix]-dates_ix[0]
        if tail:
            draw[i:i+400] = vector_es(local[inner])-vector_es(paired[inner])
        else:
            values=difference[inner]
            count=np.isfinite(values).sum(axis=1)
            draw[i:i+400]=np.divide(np.nansum(values,axis=1),count,
                                     out=np.full(len(inner),np.nan),where=count>0)
    good=np.isfinite(draw)
    # An undefined resample contributes conservatively to the upper tail.
    p=(1+int((~good | (draw-estimate>=estimate)).sum()))/(B+1)
    ci=np.percentile(draw[good],[2.5,97.5]).tolist() if good.any() else None
    return dict(theta=estimate,p=p if good.any() else None,ci95=ci,n_dates=int(keep.sum()),
                n_tail=n,valid_draws=int(good.sum()))


def adjusted(raw):
    p=np.array([raw[k] if raw[k] is not None else 1. for k in SLOTS])
    ordering=np.argsort(p,kind="stable")
    bh=np.minimum.accumulate((p[ordering]*len(p)/np.arange(1,len(p)+1))[::-1])[::-1]
    by=bh*np.sum(1/np.arange(1,len(p)+1))
    return {SLOTS[i]:dict(raw_p=raw[SLOTS[i]],effective_p=float(p[i]),
                          BH_q=float(min(1,bh[j])) if raw[SLOTS[i]] is not None else None,
                          BY_q=float(min(1,by[j])) if raw[SLOTS[i]] is not None else None)
            for j,i in enumerate(ordering)}


def correlation(x,y,ix,samples,selection):
    x=np.where(selection,x,np.nan)[ix]
    y=np.where(selection,y,np.nan)[ix]
    available=np.isfinite(x)&np.isfinite(y)
    out=dict(correlation=None,n_dates=int(available.sum()),ci95=None)
    if available.sum()<3 or np.std(x[available])==0 or np.std(y[available])==0:
        return out
    out["correlation"]=float(np.corrcoef(x[available],y[available])[0,1])
    sample=np.full(B,np.nan)
    for i in range(0,B,400):
        chosen=samples[i:i+400][:,ix]-ix[0]
        b,c=x[chosen],y[chosen]
        ok=np.isfinite(b)&np.isfinite(c)
        cnt=ok.sum(axis=1)
        b,c=np.where(ok,b,0.),np.where(ok,c,0.)
        with np.errstate(invalid="ignore",divide="ignore"):
            cov=(b*c).sum(axis=1)-b.sum(axis=1)*c.sum(axis=1)/cnt
            vb=(b*b).sum(axis=1)-b.sum(axis=1)**2/cnt
            vc=(c*c).sum(axis=1)-c.sum(axis=1)**2/cnt
            val=cov/np.sqrt(vb*vc)
        sample[i:i+400]=np.where((cnt>=3)&(vb>0)&(vc>0),np.clip(val,-1,1),np.nan)
    m=np.isfinite(sample)
    if m.any():
        out["ci95"]=np.percentile(sample[m],[2.5,97.5]).tolist()
    return out
