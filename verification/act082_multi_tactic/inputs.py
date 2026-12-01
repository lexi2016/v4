"""Bind two immutable historical predecessors and the exact native prefix range."""
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile
import csv
import json
import sys
import types

import numpy as np

LEGACY = Path(__file__).resolve().parent.parent / "act081_is_outcome"
sys.path.insert(0, str(LEGACY))
from bound import GUARDS, calendar_maps, file_sha, json_bytes, now, save
from stage_a import ForwardAdjust, Weekly, emastep, relation

STEP1 = "46c0c012694d847d734adbe924a87317d987f4d0098830b7d506c3b4b7a01966"
ACT081 = "6cc30dfcb1292fecfb9bf58c044bd79f2686e503cb08416b0cae9a2dde24ba66"
HORIZONS = (2, 5, 10, 20)
OUTCOME_COST = .002
EPS_DATE = 20231231
FROZEN_DTYPE = np.dtype([("d","<u2"),("rank","u1"),("daily","u1"),("weekly","u1"),("flags","u1",(11,))])


def module_refs():
    return sys.modules["act078_inputs"], sys.modules["act078_metrics"]


def bind(run):
    a = run.parent / "ACT078_STEP1B_20261129" / "full"
    prev = run.parent / "ACT081_IS_OUTCOME_20261130.Ho1ibiXR" / "ACT081_IS_OUTCOME_EVALUATION_PACK_20261130.zip"
    path = a / "ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip"
    if path.stat().st_size != 163710 or file_sha(path) != STEP1 or prev.stat().st_size != 152950 or file_sha(prev) != ACT081:
        raise ValueError("frozen predecessor size/digest mismatch")
    with ZipFile(path) as z:
        manifest = json.loads(z.read("ACT078_STEP1B_MANIFEST.json"))
        rows = list(csv.DictReader(StringIO(z.read("ACT078_STEP1B_MARKET_TIMELINE.csv").decode())))
        for name in ("act078_inputs", "act078_metrics"):
            body = z.read("code/" + name + ".py")
            if sha256(body).hexdigest() != manifest["implementation"][name + ".py"]:
                raise ValueError("upstream module digest mismatch")
            m = types.ModuleType(name)
            m.__file__ = str(run / "code" / f"{name}.py")
            sys.modules[name] = m
            exec(compile(body,str(path)+"/code/"+name+".py","exec"),m.__dict__)
    pins = manifest["input_pins"]
    idx = (a / "NATIVE_PREFIX_INDEX.json").read_bytes()
    gbbq = (a / "GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json").read_bytes()
    if sha256(idx).hexdigest() != pins["ordered_native_prefix_index_summed_SHA256"] or sha256(gbbq).hexdigest() != pins["admitted_GBBQ_event_file_sha256"]:
        raise ValueError("frozen native index/GBBQ pin mismatch")
    meta, events = json.loads(idx), json.loads(gbbq)["data"]
    entries = [s for s in meta["entries"] if s["status"] == "OK" and s["code"].endswith((".SH",".SZ"))]
    calendar = meta["observed_SSE_SZSE_dates"]
    days = [int(x["trade_date"].replace("-","")) for x in rows]
    breadth = np.array([float(x["breadth_fraction"]) for x in rows])
    if not (len(entries)==5017 and len(days)==1214 and days==calendar[-len(days):] and days[-1]==20231229
            and meta["cutoff"]==EPS_DATE and all(0<e["valid_prefix_bytes"]==32*e["legal_records"] and e["last_legal_date"]<=EPS_DATE for e in entries)
            and all(event[0]<=EPS_DATE for group in events.values() for event in group) and np.isfinite(breadth).all()):
        raise ValueError("frozen historical scope mismatch")
    with ZipFile(prev) as z:
        ref = json.loads(z.read("ACT081_DENOMINATOR_AND_QA_RECEIPT.json"))
        for name in ("stage_a.py","qa.py","bound.py"):
            if (LEGACY / name).read_bytes()!=z.read("code/" + name):
                raise ValueError("ACT081 inherited worktree code mismatch")
    return dict(entries=entries, calendar=calendar, dates=days, breadth=breadth, actions=events,
                prev_counts=ref["stage_a"]["counts"], prev_day_counts=ref["denominator_by_date"],
                pins=dict(step1b_zip=STEP1,act081_zip=ACT081,native_index=sha256(idx).hexdigest(),gbbq_events=sha256(gbbq).hexdigest()))


def profile(run, stage):
    inp, _ = module_refs()
    checks = inp.verify_profile("compute")
    if stage == "B":
        checks.update(case_a_immutable=inp.sandbox_check("file-write-data",run/"STAGE_A_FEATURES.zip")==1)
    if not all(checks.values()):
        raise ValueError("sandbox preflight asset scope mismatch")
    return checks
