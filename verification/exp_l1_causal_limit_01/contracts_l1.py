"""Reusable non-I/O L1 contract primitives. No run or order entry point."""
from pathlib import Path
from hashlib import sha256
import json

import numpy as np
from scipy.stats import rankdata

from vendor_edge._edge import EDGE

HERE=Path(__file__).resolve().parent
RUN=HERE.parents[2]
INDEX=Path("/Users/lexi/Desktop/待删除文件夹/ACT117_V61_LONG_HORIZON_3REGIME_20261205/output/ACT117_DATES_INDEX.json")
INDEX_SHA="2385755aa154fe6cf25ea19195d7323d9bca1d229cd2d4329e466d92fe353e14"
EDGE_MANIFEST_SHA="dcdc94dbcd4167b05ef45e6a26630c7059b6bf907777883c53c600c16ce3b9f2"
CUTOFF=20251231


def pinned(path,want):
    blob=path.read_bytes()
    if sha256(blob).hexdigest()!=want:
        raise ValueError(f"frozen byte digest changed for {path.name}")
    return blob


def source_contract():
    """Check prior date-only evidence and code. Neither opens economic inputs."""
    d=json.loads(pinned(INDEX,INDEX_SHA))
    assert d["status"]=="DATE_ONLY_INDEX" and d["warm"]==20110104 and d["first_signal"]==20150105 and d["cutoff"]==CUTOFF
    assert d["numeric_OHLCV_bytes_read"]==d["GBBQ_bytes_read"]==d["G4_bytes_read"]==0
    assert len(d["rows"])==5256 and d["day_index"][-1]==CUTOFF
    assert all(s["last"]<=s["legal_high"]<=CUTOFF for r in d["rows"] for s in r["spans"])
    p=HERE/"vendor_edge"
    m=json.loads(pinned(p/"SOURCE.json",EDGE_MANIFEST_SHA))
    for name,info in m["files"].items():
        assert len(pinned(p/name,info["sha256"]))==info["bytes"]
    return dict(native_index_sha256=INDEX_SHA,native_roster=len(d["rows"]),warm=d["warm"],
      start=d["first_signal"],cutoff=CUTOFF,source_counts=d["source_counts"],inherited_date_words=d["date_words"],
      edge_manifest_sha256=EDGE_MANIFEST_SHA,edge_author_commit=m["commit"],source_OHLCV_bytes_read=0,
      source_GBBQ_bytes_read=0,source_G4_bytes_read=0)


def edge20(o,h,l,c):
    """Author rolling R-parity estimator, exact trailing 20 complete T-close rows."""
    arrays=tuple(np.asarray(v,dtype=float) for v in (o,h,l,c))
    if not all(a.shape==arrays[0].shape and a.ndim in (1,2) for a in arrays):
        raise ValueError("date-axis-first OHLC matrices must have the same shape")
    valid=np.logical_and.reduce([np.isfinite(x)&(x>0) for x in arrays])
    valid &= (arrays[2]<=np.minimum(arrays[0],arrays[3]))&(np.maximum(arrays[0],arrays[3])<=arrays[1])
    clean=[np.where(valid,x,np.nan) for x in arrays]
    with np.errstate(all="ignore"):
        z=EDGE(*clean,width=20,sign=False,na_rm=False)["EDGE"]
    return z


def rank_ticks(values,eligible):
    """Twice average empirical ranks; integer distance preserves exact L1 ties."""
    valid=np.asarray(eligible,dtype=bool)&np.isfinite(values).all(axis=1)
    out=np.zeros(values.shape,dtype=np.int32)
    if valid.any():
        for j in range(values.shape[1]):
            out[valid,j]=(2*rankdata(values[valid,j],method="average")).astype(np.int32)
    return out,valid


def matches(values,eligible,codes,exchange,board,st,selected):
    """Five predeclared same-date mates for each selected security or None."""
    if values.ndim!=2 or values.shape[1]!=3 or len(set(codes))!=len(codes):
        raise ValueError("unique identity and three matching features required")
    ranked,valid=rank_ticks(values,eligible)
    selected=np.asarray(selected,dtype=np.int32)
    if len(set(selected))!=len(selected) or np.any((selected<0)|(selected>=len(codes))):
        raise ValueError("invalid locked intents")
    pool=valid&~np.isin(np.arange(len(codes)),selected)&np.isin(st,["ST","NON_ST"])
    result={}
    for i in selected:
        if not valid[i] or st[i] not in ("ST","NON_ST"):
            result[int(i)]=None
            continue
        peers=np.flatnonzero(pool&(exchange==exchange[i])&(board==board[i])&(st==st[i]))
        if len(peers)<5:
            result[int(i)]=None
            continue
        distance=np.abs(ranked[i]-ranked[peers]).sum(axis=1)
        order=np.lexsort((codes[peers],distance))[:5]
        result[int(i)]=dict(ids=peers[order],L1=distance[order]/(2*int(valid.sum())))
    return result


def cap_from_reference(reference_ticks):
    """L1 uses exactly 1.00 times an already proven on-tick native reference."""
    ticks=np.asarray(reference_ticks)
    if not np.issubdtype(ticks.dtype,np.integer) or np.any(ticks<0):
        raise ValueError("native positive tick references required; zero denotes missing")
    return ticks.astype(np.int64)


def quote_class(raw_open_ticks,cap_ticks,frozen_gate,limit_arm=True):
    """Share the validated ACT117 gate and keep missing state out of confirmed rejects."""
    if frozen_gate=="UNKNOWN_OBSERVATION":
        return "ENTRY_QUOTE_UNOBSERVABLE"
    if frozen_gate in ("KNOWN_HALT","KNOWN_ZERO_TURNOVER","KNOWN_ONE_PRICE_UP"):
        return "CONFIRMED_UNFILLED_FROZEN_BUY_GATE"
    if frozen_gate!="VALID":
        raise ValueError("unsupported frozen gate evidence state")
    if raw_open_ticks<=0:
        return "ENTRY_QUOTE_UNOBSERVABLE"
    if not limit_arm:
        return "FILL_DAILY_OPEN_PROXY"
    if cap_ticks<=0:
        return "REFERENCE_UNOBSERVABLE"
    if raw_open_ticks<cap_ticks:
        return "FILL_DAILY_OPEN_PROXY"
    if raw_open_ticks==cap_ticks:
        return "UNCERTAIN_AT_LIMIT"
    return "UNFILLED_ABOVE_LIMIT"
