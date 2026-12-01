"""Hash-bind ACT082 tapes; preserve previous legal historical and owner boundaries."""
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import json
import sys

import numpy as np

SIBLING=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(SIBLING/"act082_multi_tactic"))
from inputs import bind as predecessor_bind, file_sha, save, now, json_bytes, profile, module_refs, GUARDS
sys.path.insert(0,str(Path(__file__).resolve().parent))
from golden import SEMANTICS

ACT082_SHA="b4df0a7d755262000f10a71d015f986a1d9c8bee766354b0784091cc0767d368"
ACT082_RUN="ACT082_MULTI_TACTIC_20261130.e3BUPBcT"
ACT082_PACK="ACT082_MULTI_TACTIC_PERCENTILE_BACKTEST_PACK_20261130.zip"
SIG_DTYPE=np.dtype([("d","<u2"),("mask","u1"),("rank","u1"),("weekly","u1"),("limit_like","u1"),*[
    (n,"<f8") for n in ("amount20","slope","vr5","tight","p750","d_w","d_y","d_j","w_w","w_y","advance30","r4_L_D","r4_L_D_raw")]])


def lock_inputs(run):
    state=predecessor_bind(run)
    a=run.parent/ACT082_RUN
    zpack=a/ACT082_PACK
    zfeat=a/"STAGE_A_FEATURES.zip"
    if file_sha(zpack)!=ACT082_SHA or zpack.stat().st_size!=234106:
        raise ValueError("ACT082 published artifact identity mismatch")
    with ZipFile(zpack) as z:
        q=json.loads(z.read("ACT082_QA_AND_CAUSAL_RECEIPT.json"))
    if not (q["stage_a"]["stage_a_sha256"]==file_sha(zfeat) and q["stage_a"]["act081_daywise_parity"]
            and q["independent_qa"]["mismatches"]==0 and q["denominator_failures"]==0):
        raise ValueError("ACT082 sealed feature tape or inherited QA mismatch")
    for name in ("rules.py","inputs.py"):
        if file_sha(SIBLING/"act082_multi_tactic"/name)!=q["source_code_sha256"][name]:
            raise ValueError("pinned ACT082 code identity mismatch")
    state["act082_feature_sha256"]=q["stage_a"]["stage_a_sha256"]
    state["act082_feature_path"]=zfeat
    state["breadth_bucket"]=np.digitize(state["breadth"], [.349120,.554590])
    return state


def tape_metadata(z,state):
    meta=json.loads(z.read("FROZEN_METADATA.JSON"))
    if meta["days"]!=state["dates"] or meta["pins"]!=state["pins"]:
        raise ValueError("ACT082 tape calendar or source pins differ")
    return meta


def tape_source(z,state,meta):
    for e,record in zip(state["entries"],meta["source_ledger"],strict=True):
        if e["code"]!=record["code"] or e["valid_prefix_bytes"]!=record["bytes"]:
            raise ValueError("frozen upstream symbol and byte limit mismatch")
        payload=z.read(record["code"]+".NPY")
        if sha256(payload).hexdigest()!=record["member_sha256"]:
            raise ValueError("upstream tape member hash changed")
        yield e,np.load(BytesIO(payload),allow_pickle=False),record["raw_sha256"]


def representatives(state):
    """Choose each breadth level's fully dated week using breadth only, before Y."""
    dates=state["dates"]
    b=state["breadth"]
    levels=state["breadth_bucket"]
    by_week={}
    for i,v in enumerate(dates):
        d=date.fromisoformat(str(v))
        head=d-timedelta(days=d.weekday())
        by_week.setdefault(head,[]).append(i)
    results=[]
    for year in range(2019,2024):
        for i,level in enumerate(("LOW","MID")):
            med=np.median([b[j] for j,d in enumerate(dates) if d//10000==year and levels[j]==i])
            candidates=[
                (-sum(levels[j]==i for j in indexes), abs(float(np.mean(b[indexes]))-med), monday,indexes)
                for monday,indexes in by_week.items()
                if monday.year==year and (monday+timedelta(days=4)).year==year and len(indexes)==5
                and any(levels[j]==i for j in indexes)]
            winner=min(candidates)
            purity=int(-winner[0])
            results.append(dict(year=year,breadth_regime=level,week_start=winner[2].isoformat(),matching_days=purity,
                                actual_days=[dates[j] for j in winner[3]],day_indices=winner[3],breadth_mean=float(np.mean(b[winner[3]])),
                                target_regime_calendar_year_median=float(med)))
    if len({x["week_start"] for x in results})!=10:
        raise ValueError("representative weeks must be 10 distinct weeks")
    return results
