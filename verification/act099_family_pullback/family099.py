"""One native pass, F3/F4 pure accounts, and reproducible cash adapter."""
from collections import Counter

import numpy as np

import cohort097 as taxonomy
import native_evo as native
import routes098 as act098
import rules_evo as old
from extension import CLOSE, Exits, make_engine
from rules095 import AW, FT, FT_FIP, K5, brake_days, fip_key

F3_20,F3_10="F3-TREND-T20","F3-TREND-T10"
F4_2,F4_5="F4-COLD-FB-T2","F4-COLD-FB-T5"
PURES = {F3_20:20,F3_10:10,F4_2:2,F4_5:5}
FAMILY4=(FT_FIP,K5,F3_20,F4_2)
HORIZONS=(2,5,10,11,20)
LEGACY=old.LEGACY


def collect(state,entries,candidates,workers,examples=False):
    watch=old.shadow(taxonomy.watch,HORIZONS=HORIZONS,ground_native=act098.feature)
    runner=old.shadow(native.collect,HORIZONS=HORIZONS,watch=watch)
    return runner(state,entries,candidates,workers,examples=examples)


def isolated_plans(facts,px,breadth,promoted,regimes):
    rank=old.rank_key(old.ELITE,px,breadth,promoted)
    f3=[[] for _ in regimes]
    f4=[[] for _ in regimes]
    legacy_mask=act098.OLD_MASK["T01"]
    early={"R1":0,"R2":0,"R3":0,"R4":0,"R5":0}
    for c,f in facts.items():
        for d in np.flatnonzero(f["bits"]):
            bits=int(f["bits"][d])
            day=int(d)
            temp=regimes[d]
            shape=float(f["shape"][d])
            amp=px[c]["amplitude"][d]
            if temp in (2,3,5) and bits&(act098.BIT["T01"]|act098.BIT["T02"]) and .022<=amp<=.065:
                if f["one_direction"][d]:
                    early[f"R{temp}"]+=1
                    continue
                if not np.isfinite(shape):
                    raise ValueError("F3 eligible signal lacks causal D bar shape")
                t02=bool(bits&act098.BIT["T02"])
                f3[d].append((day,c,legacy_mask,shape,t02))
            if temp==1 and bits&act098.BIT["FAILED_BREAKDOWN"]:
                if not np.isfinite(shape):
                    raise ValueError("F4 eligible signal lacks causal D bar shape")
                f4[d].append((day,c,1,shape))
    pure3=[[r[:4] for r in sorted(batch,key=lambda row:(not row[4],*rank(row[:4])))] for batch in f3]
    pure4=[sorted(batch,key=lambda row:(row[3],row[1])) for batch in f4]
    return pure3,pure4,early


def raw_signed_pool(base,original,prices,facts,breadth,promoted):
    if base==FT_FIP:
        parent=FT
        rank=fip_key(old.rank_key(FT,prices,breadth,promoted),facts,FT)
    elif base==K5:
        parent=AW
        rank=old.rank_key(AW,prices,breadth,promoted)
    else:
        raise ValueError("unknown signed family source recipe")
    raw=[]
    qualified=[]
    for d,(b,rows) in enumerate(zip(breadth,original[parent],strict=True)):
        eligible=b<LEGACY.R2_HIGH_THRESHOLD or (base==K5 and b>=old.HIGH)
        pool=sorted(rows,key=rank) if eligible else []
        if any(r[0]!=d for r in pool) or len({r[1] for r in pool})!=len(pool):
            raise ValueError("signed original D candidates not unique")
        raw.append(pool)
        qualified.append([r for r in pool if prices[r[1]]["amplitude"][d]>=LEGACY.MIN_AMPLITUDE])
    return raw,qualified


class FixedClose(Exits):
    """Cash targets use the previous close approval code as the time anchor."""
    def __init__(self,prices,horizon):
        super().__init__({},prices)
        self.horizon=horizon

    def at_close(self,code,position,day):
        expiry=position.d+self.horizon
        self.target.setdefault((position.d,code),(expiry,CLOSE))
        return day>=expiry


def schedule_account(bp,dates,breadth,orders,prices,mapping,horizon, *, k5=False, direction_ones=None):
    if direction_ones is not None:
        px={c:dict(q,buy=q["buy"]&~direction_ones[c]["one_direction"]) for c,q in prices.items()}
    else:
        px=prices
    decisions=[]
    brakes=brake_days(breadth) if k5 else np.zeros(len(dates),dtype=bool)
    prior={}
    def choose(batch,d,active,q,mp,last,ind,qgqm,rejected):
        cap=5 if brakes[d] else 10
        room=max(0,cap-len(active))
        count=Counter(mapping.get(c,LEGACY.UNKNOWN) for c in active)
        ordered=[]
        for offset,row in enumerate(batch):
            if len(ordered)>=room:
                rejected["CAPACITY_REMAINDER"]+=len(batch)-offset
                break
            s,c,mask,_=row
            if s!=d:
                raise ValueError("cash approval saw mixed decision-day rows")
            label=mapping.get(c,LEGACY.UNKNOWN)
            if c in active:
                rejected["ALREADY_HELD"]+=1
                continue
            if d-prior.get(c,-100)<=5:
                rejected["CD5_BLOCK"]+=1
                continue
            if count[label]>=3:
                rejected["L2_THREE_SLOT_CAP"]+=1
                continue
            count[label]+=1
            prior[c]=d
            ordered.append(row)
        if active or ordered or batch:
            decisions.append([dates[d],cap,sorted(active),[[c,int(mask)] for _,c,mask,_ in ordered],len(batch)])
        return ordered
    kernel,digest=make_engine(choose,FixedClose(px,horizon))
    allow=np.minimum(breadth,np.nextafter(LEGACY.R2_HIGH_THRESHOLD,0.))
    book=kernel("V4.2-IND",bp,dates,allow,orders,px,mapping)
    if book["attempts"].get("BOUGHT",0)!=len(book["fills"]):
        raise ValueError("account opening tape did not reconcile")
    lookup={D:d for d,D in enumerate(dates)}
    directional_open_blocks=0
    if direction_ones is not None:
        directional_open_blocks=sum(bool(direction_ones[c]["one_direction"][lookup[D]+1])
                                    for D,_,_,picked,_ in decisions for c,_ in picked)
    return book,dict(engine_sha256=digest,approved_D1_both_direction_one_price_blocks=directional_open_blocks,
                     terminal_D_censored_candidates=len(orders[-1]),brake_days=[dates[i] for i in np.flatnonzero(brakes)],
                     approvals=decisions,approval_columns=["decision_D","cap","held_after_close","ordered_code_and_mask","candidate_n"],
                     nominal_exit_rule=f"fixed decision_D+{horizon} close",
                     approved_schedule_sha256=book["shortlist_sha256"])
