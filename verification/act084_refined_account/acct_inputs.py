"""Bind ACT084 to immutable ACT083 signal identities and the Step 1B prefix reader."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import json
import sys

import numpy as np

SIBLING=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(SIBLING/"act083_golden_portfolio"))
from hist_inputs import GUARDS, file_sha, json_bytes, lock_inputs, module_refs, now, profile, save, tape_metadata
from golden import TACTICS, board, names
from bound import calendar_maps

ACT083_SHA="974d9acf54bd20df5a62a744bddb37ae722ecdf3de9c11d6db79d8e09061d404"
ACT083_RUN="ACT083_GOLDEN_PORTFOLIO_20261201.ZYdBOoer"
ACT083_PACK="ACT083_GOLDEN_PORTFOLIO_BACKTEST_AND_RADAR_PACK_20261201.zip"
INITIAL=1_000_000.
SLOTS=10
BUY=.0005
SELL=.0015
RANDOM_SEED=841220261201
CONFIGS={
    "MODE_A_CORE":("EXIT_1_T10","EXIT_1_T20","EXIT_2_T10","EXIT_2_T20","EXIT_3_R4_T10"),
    "MODE_A_STRICT_B2":("EXIT_1_T10","EXIT_2_T10"),
    "MODE_B_FULL_GOLDEN":("EXIT_1_T10","EXIT_2_T10"),
}
ORACLE={"MODE_A_CORE":(19776,797),"MODE_A_STRICT_B2":(19498,797),"MODE_B_FULL_GOLDEN":(37227,809)}
ORDERS=[(mode,out) for mode,x in CONFIGS.items() for out in x]
POLS={"EXIT_1_T10":(1,10),"EXIT_1_T20":(1,20),"EXIT_2_T10":(2,10),"EXIT_2_T20":(2,20),"EXIT_3_R4_T10":(3,10)}
NAN=float("nan")


def bind(run):
    state=lock_inputs(run)
    parent=run.parent/ACT083_RUN
    z=parent/ACT083_PACK
    if z.stat().st_size!=615457 or file_sha(z)!=ACT083_SHA:
        raise ValueError("published ACT083 package mismatch")
    with ZipFile(z) as pack:
        receipt=json.loads(pack.read("ACT083_QA_AND_CAUSAL_RECEIPT.json"))
    feature=parent/"STAGE_A_FEATURES.zip"
    key=receipt["stage_a"]["sha256"]
    if key!=file_sha(feature) or key!="7cfb5b7ce40d5a12b648de84b768c6fd10fca4063f8c28356f1ae2d6b6bfaabf":
        raise ValueError("frozen ACT083 event/shape/rank identity mismatch")
    used=("hist_inputs.py","golden.py")
    if any(file_sha(SIBLING/"act083_golden_portfolio"/n)!=receipt["source_code_sha256"][n] for n in used):
        raise ValueError("inherited ACT083 source code changed")
    state.update(anchor083_sha=ACT083_SHA,act083_tape=feature,act083_tape_sha=key)
    return state


def source_rows(state):
    with ZipFile(state["act083_tape"]) as parent,ZipFile(state["act082_feature_path"]) as prior:
        p=json.loads(parent.read("META.JSON"))
        q=tape_metadata(prior,state)
        if p["dates"]!=state["dates"] or p["source_pins"]!=state["pins"] or p["reference_tape_sha256"]!=state["act082_feature_sha256"]:
            raise ValueError("inherited feature triplet diverged")
        for e,w in zip(state["entries"],q["source_ledger"],strict=True):
            code=e["code"]
            frozen=p["source"][code]
            if w["code"]!=code or w["bytes"]!=e["valid_prefix_bytes"]:
                raise ValueError("frozen native identity mismatch")
            if frozen["candidate_count"]<=0:
                continue
            raw=parent.read(code+".NPZ")
            if sha256(raw).hexdigest()!=frozen["member_sha256"]:
                raise ValueError("ACT083 candidate member digest mismatch")
            with np.load(BytesIO(raw),allow_pickle=False) as pack:
                x=pack["x"]
                if len(x)!=frozen["candidate_count"]:
                    raise ValueError("ACT083 candidate count mismatch")
            yield e,x,w["raw_sha256"]


def candidate_rows(code,rows):
    out={}
    sector=board(code)
    for mode in CONFIGS:
        for rec in rows:
            amount=float(rec["amount20"]); j=float(rec["d_j"]); mask=int(rec["mask"])
            if mode!="MODE_B_FULL_GOLDEN":
                if not 50_000_000.<=amount<200_000_000. or sector=="STAR":
                    continue
                if not j<=85.:
                    mask&=~(1<<4)
                if mode=="MODE_A_STRICT_B2" and not j<55.:
                    mask&=~(1<<3)
            if not mask:
                continue
            idx=int(rec["d"])
            tight=float(rec["tight"])
            if not (np.isfinite(tight) and tight>=0):
                raise ValueError("sealed shape tie-break invalid")
            out.setdefault(mode,[]).append((idx,code,mask,tight))
    return out


def rank_key(candidate):
    return ((candidate[2]&-candidate[2]).bit_length()-1,candidate[3],candidate[1])


def statcheck(run,stage):
    inp,_=module_refs()
    probes=inp.verify_profile("compute")
    if stage=="B":
        probes["frozen_stage_x_write_denied"]=inp.sandbox_check("file-write-data",run/"FROZEN_SIGNAL_INPUTS.zip")==1
    if not all(probes.values()):
        raise PermissionError("ACT084 isolation probe failed")
    return probes
