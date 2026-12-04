"""Nonce-gated native bars and fixed causal stock features."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from struct import Struct
import ast
import sys

import numpy as np
import authority116r as src
import market113 as inherited
import market109r as frozen
from bound import calendar_maps

N=src.N
FORMAT=Struct("<IIIIIfII")
CTX={}


def require_nonce():
    N.require(src.NONCE.is_file(),"numeric path requires the formal nonce")


def gbbq(formal_code):
    require_nonce()
    r=src.N.pinned(src.GB_RECEIPT,src.GB_RECEIPT_SHA)
    import json
    pin=json.loads(r)
    N.require(pin["coverage_end_date"]==src.CUT and pin["raw"]=={"path":str(src.GB_RAW),"sha256":src.GB_SHA}
               and src.GB_RAW.resolve()==src.GB_RAW and src.identity(src.GB_RAW)==src.GB_ID,
               "formal Dec3 raw GBBQ binding")
    t=ast.parse(formal_code)
    f=[x for x in t.body if isinstance(x,ast.FunctionDef) and x.name=="gbbq_index"]
    N.require(len(f)==1,"only original GBBQ decoder history")
    g=dict(vars(sys.modules["act078_inputs"]))
    g.update(CUT=src.CUT,GBBQ=src.GB_RAW,GBBQ_ID=src.GB_SHA)
    exec(compile(ast.Module(body=f,type_ignores=[]),"<pinned ACT078 body-range decoder>","exec"),g)
    events,e=g["gbbq_index"]()
    N.require(e["identity"]==src.GB_ID and e["source_records"]==208407 and e["parser_sha256"]==pin["parser"]["sha256"]
              and e["source_sha256_from_binding"]==src.GB_SHA and e["numeric_future_event_decode_records"]==0
              and e["sources_using_other_categories"]==0 and all(x[0]<=src.CUT for seq in events.values() for x in seq),
              "bounded official GBBQ record checks")
    e.update(metadata_cipher_bytes=4+16*e["source_records"],future_numeric_bytes_read=0,
             dated_capture_receipt_sha256=src.GB_RECEIPT_SHA)
    return events,e


def body(sp,k):
    require_nonce()
    p=Path(sp["path"])
    lo,hi=sp["lo"],sp["hi"]
    N.require(0<=lo<hi and hi*32<=sp["identity"][2] and sp["first"]<=sp["last"]<=sp["legal_high"]<=src.CUT
      and (sp["before"] is None or sp["before"]<sp["first"]) and
      (sp["after"] is None or sp["after"]>sp["legal_high"]),"native pre-read byte range")
    fd,stamp=src.checked(p,sp["identity"])
    try:
        b=N.exact(fd,32*(hi-lo),32*lo)
    finally:
        src.checked_close(fd,stamp)
    if "historical_signed_rows" in sp:
        a,z=sp["historical_signed_rows"]
        N.require(N.digest(b[32*(a-lo):32*(z-lo)])==sp["historical_signed_digest"],"unchanged signed ACT106 prefix")
    receipt=sp.get("receipt")
    full_cas_sha=receipt is not None and lo==0 and len(b)==stamp[2]
    if full_cas_sha:
        N.require(N.digest(b)==receipt["source_full_sha256"],"owner CAS byte digest")
    r=np.frombuffer(b,dtype=k.NATIVE)
    dates=r["date"]
    N.require(len(r)==hi-lo and int(dates[0])==sp["first"] and int(dates[-1])==sp["last"]
              and N.digest(dates.tobytes())==sp["date_sha256"] and np.all(np.diff(dates)>0),
              "native numeric date proof mismatch")
    return r,len(b),int(full_cas_sha)


def g4_codec(bar,expected_date,original_volume):
    "Same cent/share conversion as the official owner's native writer."
    d=int(bar["year"])*10000+int(bar["month"])*100+int(bar["day"])
    if d!=expected_date or original_volume>0xffffffff:
        return None
    values=[int(round(float(bar[x])*100)) for x in ("open","high","low","close")]
    o,h,l,c=values
    amount=float(bar["amount"])
    if not 0<l<=min(o,c)<=max(o,c)<=h<=0x7fffffff or (
       not np.isfinite(amount) or not 0<=amount<=np.finfo(np.float32).max or (original_volume>0 and amount<=0)):
        return None
    return FORMAT.pack(d,o,h,l,c,amount,original_volume,0)


def owner_g4_parser(owner_code):
    # Only the statically pinned owner function is executed; its importer
    # otherwise constructs class adapters for network/recovery, unused here.
    import hashlib,io,json,math,re,struct,zipfile
    from datetime import datetime
    decl=[x for x in ast.parse(owner_code).body if isinstance(x,ast.FunctionDef) and x.name=="parse_package"]
    N.require(len(decl)==1,"G4 whole row parser changed")
    n=dict(sha256=hashlib.sha256,io=io,json=json,math=math,re=re,struct=struct,zipfile=zipfile,
           datetime=datetime)
    n["SOURCE_KIND"]="TDX_OFFICIAL_G4DAY"
    n["_sha"]=lambda b: hashlib.sha256(b).hexdigest()
    exec(compile(ast.Module(body=decl,type_ignores=[]),"<pinned G4DAY owner parser>","exec"),n)
    return n["parse_package"]


def g4(locked,rows,owner_code):
    require_nonce()
    scope={}
    for row in rows:
        for d in row["g4_tail_expected"]:
            scope.setdefault(d,[]).append(row["code"])
    parser=owner_g4_parser(owner_code)
    out={r["code"]:{} for r in rows if r["g4_tail_expected"]}
    decisions={r["code"]:{} for r in rows if r["g4_tail_expected"]}
    evidence={}
    for d,codes in sorted(scope.items()):
        q=locked.get(str(d))
        if q is None:
            for code in codes:decisions[code][d]="A2_PACKAGE_UNAVAILABLE"
            continue
        p=Path(q["package"]["path"])
        names={f"{m}{str(d)[2:]}.{s}" for m in ("bj","sh","sz") for s in ("cod","md1")}
        N.require(src.HIST_TAIL<d<=src.CUT and q["target_date"]==d and
                  set(q["zip_members"])==names and len(q["zip_members"])==6 and
                  p.parent==src.G4ROOT/str(d)/"packages","G4 bound before ZIP read")
        fd,stamp=src.checked(p,q["package_identity"])
        try:
            body=N.exact(fd,stamp[2],0)
        finally:
            src.checked_close(fd,stamp)
        N.require(N.digest(body)==q["package"]["sha256"],"G4 exact dated ZIP SHA")
        bars,counts=parser(body,d)
        evidence[d]=dict(sha256=N.digest(body),compressed_bytes=len(body),metadata_bytes=q["zip_metadata_bytes"],
                        expanded_md1_bytes=sum(x["size"] for k,x in counts["members"].items() if k.endswith(".md1")),
                        selected_stock_count=len(codes),priced_counts=counts["priced_counts"])
        for code in codes:
            sym,m=code.split(".")
            item=bars.get(({"SZ":0,"SH":1,"BJ":2}[m],sym))
            if item is None:
                decisions[code][d]="A2_UNPRICED_OR_NOT_RETURNED"
                continue
            raw,lineage,volume=item
            packed=g4_codec(raw,d,volume)
            if packed is None:
                decisions[code][d]="A2_INVALID_OR_UNREPRESENTABLE_NATIVE_ROW"
            else:
                out[code][d]=packed
                decisions[code][d]="A1_COVERED_ACTUAL_BAR" if volume>0 else "KNOWN_NONTRADE_ZERO_VOLUME"
    return out,decisions,evidence


def init(days,events,supplied,allowed,paths,guard):
    if guard:
        src.old.past.audit_install(allowed,paths,writes=())
    _,k,_=src.old.past.parser()
    k.CUT=src.CUT
    _,ordinal=calendar_maps({"calendar":days})
    ds=np.array(days,dtype=np.int32)
    ordinals=np.array([ordinal[d] for d in days])
    CTX.update(k=k,dates=ds,ordinal=ordinals,events=events,supplied=supplied)
    frozen.CTX.clear()
    frozen.CTX.update(src=k,dates=ds,ordinals=ordinals,actions=events)


def features(e,raw,k,dates,ordinals,event):
    """The frozen ACT113 calculations, accepting already authenticated rows."""
    code,board=e["code"],e["board"]
    i=np.searchsorted(dates,raw["date"])
    N.require(i[-1]<len(dates) and np.array_equal(dates[i],raw["date"]) and np.all(np.diff(i)>0),"row calendar identity")
    ok=k.price_mask(raw)
    cleaned,di=raw[ok],i[ok]
    factor,actions=k.adjustments(cleaned["date"],cleaned["close"]*.01,event)
    close=cleaned["close"]*.01*factor
    ma=k.moving_mean_exact(close,60)
    breadth=np.zeros(len(dates),np.uint8)
    breadth[di]=np.where(np.isfinite(ma)&np.isfinite(close),1+(close>ma),0)
    trades=cleaned["volume"]>0
    rows,d,r=cleaned[trades],di[trades],factor[trades]
    feat,ret,raw_one,amp,amt=frozen.close_features(rows,d,r,k)
    px=frozen.initialize_daily(feat,rows,d,ret,raw_one,amp,board)
    tape=frozen.tactic_tape(feat,d,amt,ordinals)
    facts=frozen.facts_for(tape,feat,rows,d,px,amt)
    core=frozen.golden_rows(code,tape,feat,d,amt,frozen.adjusted_shape(feat,d,len(dates)))
    extra=np.full((3,len(dates)),np.nan)
    extra[0,d]=rows["close"]*.01
    extra[1,d]=r
    extra[2,d]=rows["volume"]
    invalid=[int(x) for x in raw["date"][~ok] if x>=src.EVAL]
    return code,px,facts,core,breadth,actions,extra,invalid


def compute(e):
    k=CTX["k"]
    parts=[]
    receipt=Counter()
    for span in e["spans"]:
        rr,n,full=body(span,k)
        parts.append(rr)
        receipt[span["source"]+"_numeric_bytes"]+=n
        receipt["full_cas_sha_verified"]+=full
    a1=CTX["supplied"].get(e["code"],{})
    if a1:
        parts.append(np.frombuffer(b"".join(a1[d] for d in sorted(a1)),dtype=k.NATIVE))
        receipt["G4_new_native_rows_in_memory"]+=len(a1)
    raw=np.concatenate(parts)
    return features(e,raw,k,CTX["dates"],CTX["ordinal"],CTX["events"].get(e["code"],()))+(dict(receipt),)


def collect(index,events,supplied,allowed,paths,workers):
    px,facts,extra,core={},{},{},[]
    days=index["day_index"]
    Q=np.zeros((2,len(days)),np.int32)
    actions=Counter()
    invalid={}
    total=Counter()
    args=(days,events,supplied,allowed,paths,True)
    with ProcessPoolExecutor(max_workers=workers,mp_context=get_context("spawn"),
                             initializer=init,initargs=args) as pool:
        for c,a,b,o,B,act,x,bad,r in pool.map(compute,index["rows"],chunksize=6,buffersize=2*workers):
            Q[:]+=[B>0,B==2]
            actions.update(act)
            total.update(r)
            if bad:invalid[c]=bad
            px[c],facts[c],extra[c]=a,b,x
            core.extend(o)
    N.require(len(px)==5256,"full frozen roster computed")
    panel=inherited.Panel(index["rows"],days,px,extra)
    breadth=np.divide(Q[1],Q[0],out=np.full(len(days),np.nan),where=Q[0]>0)
    return panel,px,facts,core,breadth,Q,invalid,dict(actions),dict(total)


def gap_ledger(index,decisions,invalid,t):
    unresolved={}
    known={}
    gap=np.zeros((t.size,t.n),bool)
    ds={d:i for i,d in enumerate(index["day_index"])}
    for row in index["rows"]:
        c=row["code"]
        ledger={x:"A2_MISSING_IN_FROZEN_NATIVE_SPAN" for x in row["absent_2026"]}
        for d,reason in decisions.get(c,{}).items():
            if reason.startswith("A2"):
                ledger[d]=reason
            else:
                ledger.pop(d,None)
        for x in invalid.get(c,[]):
            ledger[x]="A2_INVALID_NATIVE_OHLC"
        if ledger:
            unresolved[c]=sorted(ledger.items())
            for day in ledger:gap[t.ids[c],ds[day]]=True
        if row["verified_lifecycle"] and row["gap_expected_end"]<src.CUT:
            known[c]=dict(last_expected=row["gap_expected_end"],observations=row["verified_lifecycle"])
    return gap,unresolved,known
