"""Strict cold-family and pre-frozen five-day evaluation clocks."""
from math import ceil
import numpy as np

from market111 import BOARDS, START_BJ, sample_mean
from source111 import native

COLD_KINDS = ("2A","2B")
HORIZONS = {"2A":10,"2B":5,"3C":5}


def peer_controls(t, d, candidate, *, exclude=None):
    result = np.full((len(candidate),5),-1,dtype=np.int32)
    beta=t.beta(d)
    amt=t.qamt[:,d]
    mask=t.listed[:,d] & np.isfinite(beta) & np.isfinite(amt)
    mask[candidate if exclude is None else exclude]=False
    for board in range(4):
        for bucket in range(4):
            rows=np.flatnonzero(mask & (t.b==board) & (t.bucket[:,d]==bucket))
            if len(rows)<5:
                continue
            rows=rows[np.argsort(beta[rows],kind="stable")]
            ii=np.flatnonzero((t.b[candidate]==board) & (t.bucket[candidate,d]==bucket)
                              & np.isfinite(beta[candidate]) & np.isfinite(amt[candidate]))
            for j in ii:
                i=candidate[j]
                l=np.searchsorted(beta[rows],beta[i]-.2,side="left")
                # Inclusive upper edge and explicit comparisons guard binary roundoff.
                r=np.searchsorted(beta[rows],beta[i]+.2,side="right")
                pool=rows[l:r]
                db=np.abs(beta[pool]-beta[i])
                da=np.abs(amt[pool]-amt[i])
                valid=(db<=.2)&(da<=.1)
                pool=pool[valid]
                if len(pool)>=5:
                    result[j]=pool[np.lexsort((pool,da[valid],db[valid]))[:5]]
    return result


def status_of_market(t, d):
    present=t.listed[:,d]
    r=t.logret[:,d-19:d+1]
    synch=np.isfinite(r).all(axis=1) & present
    s=r[synch]
    scope=int(present.sum())
    cov=scope>0 and int(synch.sum())>=.8*scope
    b=t.b[synch]
    normalized=[]
    per_board={}
    for board,name in enumerate(BOARDS[:4]):
        active=board!=3 or t.dates[d]>=START_BJ
        n,nobs=int((present & (t.b==board)).sum()),int((b==board).sum())
        x=s[b==board]
        scale=np.mean(abs(x),axis=0) if nobs else np.zeros(20)
        ok=nobs>=20 and nobs>=.5*n and np.all(scale>0)
        per_board[name]=[n,nobs,bool(ok),bool(active)]
        if active and not ok:
            cov=False
        if active and ok:
            normalized.append(x/scale)
    if len(s)==0 or not normalized:
        return np.nan,np.nan,False,False,per_board
    a1,a2,a3=(s[:,-5:].sum(axis=1),s[:,-10:-5].sum(axis=1),s[:,-15:-10].sum(axis=1))
    a=(a1>0)
    c=(a2>0)
    j=(a&c).sum()/(a|c).sum() if (a|c).any() else np.nan
    z=np.concatenate(normalized)
    cf=np.sum(np.mean(z,axis=0)**2)/np.sum(np.mean(z*z,axis=0))
    persist=all(x.mean()>0 for x in (a1,a2,a3))
    return float(j),float(cf),persist,cov,per_board


def queue(t, s):
    r=t.logret[:,s-4:s+1]
    eligible=(t.qamt[:,s]>=.5)&np.isfinite(r).all(axis=1)
    score=r.sum(axis=1)
    chosen=np.zeros(t.size,bool)
    for board in range(4):
        peers=np.flatnonzero(eligible & (t.b==board))
        if len(peers):
            chosen[peers]=score[peers] < min(0.,np.median(score[peers]))
    return np.flatnonzero(chosen)


def events(t, breadth):
    result={k:{} for k in HORIZONS}
    cold,states,freezes={},{},{}
    scheduled={}
    # Construct every W/s and frozen comparator before consulting the D state.
    for d in range(24,t.n,5):
        s=d-5
        chosen=queue(t,s)
        peers=peer_controls(t,s,chosen)
        scheduled[d]=(chosen,peers)
        freeze=dict(freeze_day=int(t.dates[s]),codes=t.codes[chosen].tolist(),
                    peers=[[None if i<0 else str(t.codes[i]) for i in row] for row in peers])
        record=dict(freeze_day=freeze["freeze_day"],count=len(chosen),
                    sha256=native.digest(native.json_bytes(freeze)))
        freezes[d]=record
        # Keep the complete recipe for the medium branch. All other immutable
        # hashes can be reproduced from s and the signed ranges.
        if .35<=breadth[d]<.55:
            record.update(freeze)
    for d,b in enumerate(breadth):
        if .35<=b<.55 and d in scheduled:
            j,cf,persist,cov,coverage=status_of_market(t,d)
            is_b=persist and j>=.5
            is_c=not is_b and j<.5 and cf<.5
            states[d]=dict(J=j if np.isfinite(j) else None, CF=cf if np.isfinite(cf) else None,
                           PERSIST=persist, coverage=bool(cov), boards=coverage,
                           B_state=is_b,C_state=is_c,status="CLASSIFIED" if cov else "UNKNOWN_COVERAGE")
            if is_c and cov:
                chosen,peers=scheduled[d]
                result["3C"][d]=(chosen,peers)
        if not (d>=65 and b<.35):
            continue
        er=slice(d-64,d-4)
        vr=slice(d-4,d+1)
        qmarket=np.partition(t.market[er],5)[5]
        if not np.isfinite(t.market[er]).all() or not np.isfinite(t.market[vr]).all():
            cold[d]=dict(route="UNKNOWN_COLD_MARKET_HISTORY")
            continue
        j=t.market[vr]<=qmarket
        tail=j.sum()>=2
        amounts=t.amt[:,er]
        pre=(t.real[:,er]).all(axis=1)
        ratios=t.amt[pre,vr]/np.median(amounts[pre],axis=1)[:,None]
        valid=t.real[pre,vr]
        a=[float(np.median(ratios[valid[:,i],i])) if valid[:,i].any() else np.nan for i in range(5)]
        dry=np.count_nonzero(np.array(a)<=2/3)>=3
        sync=np.count_nonzero(t.down[vr]>=.75)>=3
        branch="2B" if tail else "2C_CASH" if dry else "2D_CASH" if sync else "2A"
        r=t.ret[:,er]
        v=t.ret[:,vr]
        obs=pre & t.real[:,vr].all(axis=1) & np.isfinite(r).all(axis=1) & np.isfinite(v).all(axis=1)
        obs &= ((r!=0).sum(axis=1)>=54) & (np.var(r,axis=1)>0)
        q=t.qamt[:,d]
        cold[d]=dict(route=branch,extreme=bool(b<.20),qmarket=float(qmarket),J=int(j.sum()),
                     market_narrow_ratios=[float(x) if np.isfinite(x) else None for x in a],
                     observability_before_liquidity=int(obs.sum()),qAMT_excluded=int((obs&~(q>=.5)).sum()))
        obs &= q>=.5
        if branch=="2A":
            market_neg=t.market[vr]<0
            n=int(market_neg.sum())
            rel=(v[:,market_neg] >= .5*t.market[vr][market_neg]).sum(axis=1)
            beta,down=t.beta(d),t.beta(d,downside=True)
            issues=np.count_nonzero(obs & ~np.isfinite(down))
            chosen=np.flatnonzero(obs & (.5<=beta) & (beta<=1.5) & (0.<=down) & (down<=.5)
                                  & (n>=2) & (rel>=ceil(2*n/3)))
            cold[d]["down_beta_unknown"]=int(issues)
        elif branch=="2B":
            q_i=np.partition(r,5,axis=1)[:,5]
            te=t.market[er]<=qmarket
            co=(r[:,te]<=q_i[:,None]).sum(axis=1)
            survives=(v[:,j]>q_i[:,None]).all(axis=1)
            chosen=np.flatnonzero(obs & (te.sum()>=6) & (q_i<0) & (6*co<=te.sum()) & survives)
        else:
            continue
        cold[d]["candidate_count"]=len(chosen)
        result[branch][d]=(chosen,peer_controls(t,d,chosen))
    return result,cold,states,freezes
