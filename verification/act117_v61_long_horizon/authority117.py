"""ACT117 path, clock and physical date-word admission."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import json
import os
import sys

HERE=Path(__file__).resolve().parent
VER=HERE.parent
RUN=HERE.parents[2]
OUT=RUN/"output"
sys.path.insert(0,str(VER/"act116r1_v60_2026_blind"))
import authority116r as r2
import run116r as prior_guard

N=r2.N
WARM=20110104
START=20150105
CUT=20251231
DISPATCH=RUN/"inputs/DISPATCH.md"
DISPATCH_SHA="dac090f39ee9d13050d8005b8d64667ffa33ce70f9445ad77c762d7c5ee57815"
PATCH=RUN/"inputs/TACTIC_V61_ACT116_PATCH_PACKAGE_20261205_R01.zip"
PATCH_SHA="8bb266cc786a8c9989e86e41b364d774b0e8280825d0ff815dac08e2aaa348b7"
SCOPE=RUN/"ACT117_SCOPE_FREEZE.md"
DATE_INPUT=r2.R1.parent.parent/"ACT116R2_V60_2026_BLIND_OOS_20261204/output/ACT116R2_DATES_INDEX.json"
DATE_INPUT_SHA=prior_guard.INDEX_SHA
INDEX=OUT/"ACT117_DATES_INDEX.json"
LOCK=OUT/"ACT117_METHOD_LOCK.json"
CANARY=OUT/"ACT117_SYNTHETIC_CANARY.json"
PROFILE=OUT/"ACT117_FORMAL.sb"
RELEASE=RUN/"ACT117_FORMAL_RELEASE.json"
NONCE=OUT/"ACT117_FORMAL_STARTED.json"
ADMISSION=OUT/"ACT117_SEALED_SOURCE_ADMISSION.json"
RECOVERY=OUT/"ACT117_SEALED_RECOVERY.json.gz"
LEDGER=OUT/"ACT117_COHORT_AUDIT.zip"
STEM="ACT117_V61_LONG_HORIZON_3REGIME_ORTHOGONAL_SCREEN_20261205"
GZ=OUT/(STEM+".json.gz")
MD=OUT/(STEM+".md")
WRITES=(NONCE,ADMISSION,RECOVERY,LEDGER,GZ,MD)
FLOORS={"MAIN":WARM,"GEM":WARM,"STAR":20190722,"BJ":20211115,"A_BOARD_UNRESOLVED":WARM}


def encode(v):
    return prior_guard.encode(v)


def span(path,stamp,low,high,tally):
    if high<low:
        return None,[]
    fd,actual=r2.checked(path,stamp)
    n,rem=divmod(actual[2],32)
    N.require(n>0 and rem==0,".day file layout")
    seen={}
    def word(i):
        N.require(0<=i<n,"native date offset")
        if i not in seen:
            b=os.pread(fd,4,32*i)
            N.require(len(b)==4,"short .day date word")
            seen[i]=r2.DATE.unpack(b)[0]
            tally["date_words"]+=1
            if seen[i]>CUT:
                tally["post_cutoff_date_words"]+=1
        return seen[i]
    def lower(v):
        left,right=0,n
        while left<right:
            mid=(left+right)//2
            if word(mid)<v:
                left=mid+1
            else:
                right=mid
        return left
    try:
        lo,hi=lower(low),lower(high+1)
        before=word(lo-1) if lo else None
        after=word(hi) if hi<n else None
        N.require((before is None or before<low) and (after is None or after>high),"physical month cut")
        if lo==hi:
            return None,[]
        dates=[]
        digest=sha256()
        prev=low-1
        for i in range(lo,hi):
            d=word(i)
            N.require(prev<d<=high,"native date sequence or cutoff violation")
            dates.append(d)
            digest.update(r2.DATE.pack(d))
            prev=d
        return dict(path=str(path),identity=actual,lo=lo,hi=hi,first=dates[0],last=dates[-1],
                    before=before,after=after,date_sha256=digest.hexdigest(),legal_high=high),dates
    finally:
        r2.checked_close(fd,actual)


def bind(workers):
    old=json.loads(N.pinned(DATE_INPUT,DATE_INPUT_SHA))
    native,_=r2.prior_sources()
    witness={r["code"]:r["old_probe"] for r in native["entries"]}
    N.require(len(old["rows"])==len(witness)==5256,"frozen roster")
    def row(item):
        code,board=item["code"],item["board"]
        tally=Counter()
        snapshot=next((sp for sp in item["spans"] if sp["source"] in ("CAS_DEC3","CAS_EARLIER")),None)
        signed=next((sp for sp in item["spans"] if sp["source"]=="SIGNED_ACT078"),None)
        owned=witness[code]
        path=Path(owned["path"])
        N.require(path==N.NATIVE/(code+".day"),"only signed original frozen source")
        if signed is not None:
            N.require(signed["identity"]==owned["identity"],"R2 signed/native identity drift")
        floor=FLOORS[board]
        imm=None
        b=[]
        if snapshot is not None:
            p=Path(snapshot["path"])
            N.require(p.parent==r2.CAS and p.name.startswith(code+".") and
                      p.name.endswith(".day"),"immutable CAS parent and symbol")
            imm,b=span(p,snapshot["identity"],floor,CUT,tally)
            if imm is not None:
                N.require(imm["first"]<=snapshot["first"]<=imm["last"],"R2 first CAS date custody")
                owner=snapshot["receipt"]
                imm.update(source=snapshot["source"],source_full_sha256=owner["source_full_sha256"],
                           owner_receipt_sha256=owner["sha256"])
        cap=min(CUT,imm["first"]-1) if imm else CUT
        first,a=span(path,owned["identity"],floor,cap,tally)
        out=[]
        if first is not None:
            first["source"]="SIGNED_ACT078"
            if signed and "historical_signed_rows" in signed:
                p,q=signed["historical_signed_rows"]
                if first["lo"]<=p<q<=first["hi"]:
                    first.update(historical_signed_rows=[p,q],
                                 historical_signed_digest=signed["historical_signed_digest"])
            out.append(first)
        if imm is not None:
            N.require(not a or a[-1]<b[0],"no overlap of independent owners")
            out.append(imm)
        clock=a+b
        N.require(clock and clock[0]>=floor and clock[-1]<=CUT,"nonempty cutoff-valid native input")
        return dict(code=code,board=board,first=clock[0],last=clock[-1],spans=out,
                    date_words=dict(tally),declared_CAS=snapshot["source"] if snapshot else None),clock
    with ThreadPoolExecutor(max_workers=workers) as pool:
        result=list(pool.map(row,old["rows"]))
    rows=[r for r,_ in result]
    dates=sorted({d for _,keys in result for d in keys})
    N.require(dates[0]==WARM and dates[-1]==CUT and START in dates and
              [d for d in dates if d>=20180102]==[d for d in old["day_index"] if d<=CUT],"frozen exchange clock suffix")
    counts=Counter(r["declared_CAS"] for r in rows)
    N.require(counts["CAS_DEC3"]==5219 and counts["CAS_EARLIER"]==5,"same R2 immutable source selection")
    tally=Counter()
    for r in rows:
        tally.update(r["date_words"])
    return dict(task="ACT117",status="DATE_ONLY_INDEX",rows=rows,day_index=dates,date_words=dict(tally),
                numeric_OHLCV_bytes_read=0,GBBQ_bytes_read=0,G4_bytes_read=0,
                R2_date_index_sha256=DATE_INPUT_SHA,cutoff=CUT,first_signal=START,warm=WARM,
                source_counts={str(k):v for k,v in counts.items()})
