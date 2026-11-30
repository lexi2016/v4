"""Bindings to the immutable Step 1B and Step 2 inputs."""
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo
from zipfile import ZipFile
import csv
import io
import json
import sys
import types

import numpy as np

STEP1 = "46c0c012694d847d734adbe924a87317d987f4d0098830b7d506c3b4b7a01966"
STEP2 = "eeb3b567c8453873136b36fa90f3b8d3cadbde641c34a4f0ff28432ed8421b91"
START = 20190101
CUTOFF = 20231231
HORIZONS = (2, 5, 10)
COST = 0.002
LAG = 5
ALPHA = 0.05
QA_SEED = 811120261130
WY_LABELS = ("UNKNOWN", "GT", "EQ", "LT")
BUCKETS = ("LOW", "MID", "HIGH", "INSUFFICIENT_HISTORY", "FEATURE_MISSING")
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              buy_gate_updated=False, orders_sent=False, historical_pit="CANNOT_CONFIRM",
              probed_2024_plus_headers=0, bytes_read_2024_plus=0)
FEATURE_DTYPE = np.dtype([
    ("d", "<u2"), ("daily_wy_relation", "u1"), ("weekly_wy_relation", "u1"),
    ("p750_bucket", "u1"), ("h1", "u1"), ("h2", "u1"), ("b2", "u1"),
    ("h1_known", "u1"), ("h2_known", "u1"), ("b2_known", "u1"),
    ("h1_control", "u1"), ("h2_control", "u1"),
    *[(name, "<f8") for name in ("liquidity20", "bbi", "daily_w", "daily_y",
                                "daily_kdj_j", "daily_j_min_previous3", "daily_volume",
                                "previous4_volume_mean", "causal_d_price_change_pct",
                                "p750")],
])


def now():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()


def digest(data):
    return sha256(data).hexdigest()


def file_sha(path):
    with path.open("rb") as handle:
        return sha256(handle.read()).hexdigest()


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def save(path, data):
    with path.open("xb") as out:
        out.write(json_bytes(data))


def zip_member(path, expected, size):
    data = path.read_bytes()
    if len(data) != size or digest(data) != expected:
        raise ValueError("frozen predecessor size or digest mismatch")
    return ZipFile(BytesIO(data))


def load_frozen(run):
    base = run.parent
    first = base / "ACT078_STEP1B_20261129" / "full"
    second = base / "ACT078_STEP2_20261129" / "official"
    pack1 = first / "ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip"
    pack2 = second / "ACT078_STEP2_IS_EVALUATION_PACK_20261129.zip"
    receipts = run / "PREOUTCOME_FREEZE.json"
    if not receipts.is_file():
        raise ValueError("preoutcome freeze required")
    registration = json.loads(receipts.read_bytes())
    if registration["drive_projection_sha256"] != file_sha(run / "DRIVE_FROZEN_REVISIONS.json"):
        raise ValueError("frozen Drive projection changed")
    source_files = Path(__file__).resolve().parent
    if any(file_sha(source_files / name) != expected for name, expected in registration["implementation_sha256"].items()):
        raise ValueError("frozen ACT081 implementation changed")
    with zip_member(pack1, STEP1, 163710) as z1, zip_member(pack2, STEP2, 478771) as z2:
        manifest = json.loads(z1.read("ACT078_STEP1B_MANIFEST.json"))
        s2 = json.loads(z2.read("ACT078_STEP2_MANIFEST.json"))
        days = list(csv.DictReader(io.StringIO(z1.read("ACT078_STEP1B_MARKET_TIMELINE.csv").decode())))
        for name in ("act078_inputs", "act078_metrics"):
            member = name + ".py"
            data = z1.read("code/" + member)
            if digest(data) != manifest["implementation"][member]:
                raise ValueError("frozen Step 1B module digest mismatch")
            module = types.ModuleType(name)
            module.__file__ = str(run / "code" / member)
            sys.modules[name] = module
            exec(compile(data, str(pack1) + "/code/" + member, "exec"), module.__dict__)
        if s2["step1b_readonly_source"]["source_sha256"] != STEP1:
            raise ValueError("Step 2 does not link the identified Step 1B")
    index = (first / "NATIVE_PREFIX_INDEX.json").read_bytes()
    events = (first / "GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json").read_bytes()
    pins = manifest["input_pins"]
    if (digest(index) != pins["ordered_native_prefix_index_summed_SHA256"]
            or digest(events) != pins["admitted_GBBQ_event_file_sha256"]):
        raise ValueError("locked local index or action extract changed")
    idx = json.loads(index)
    actions = json.loads(events)["data"]
    trade_dates = [int(x["trade_date"].replace("-", "")) for x in days]
    calendar = idx["observed_SSE_SZSE_dates"]
    if not (len(trade_dates) == 1214 and calendar[-1214:] == trade_dates
            and idx["cutoff"] == CUTOFF and trade_dates[-1] == 20231229
            and all(y > x for x, y in zip(calendar, calendar[1:]))
            and all(event[0] <= CUTOFF for rows in actions.values() for event in rows)):
        raise ValueError("frozen calendar or action boundary invalid")
    entries = [row for row in idx["entries"]
               if row["status"] == "OK" and row["code"].endswith((".SH", ".SZ"))]
    if not all(row["valid_prefix_bytes"] == 32 * row["legal_records"]
               and row["last_legal_date"] <= CUTOFF for row in entries):
        raise ValueError("invalid locked byte bounds")
    return dict(entries=entries, actions=actions, calendar=calendar, dates=trade_dates,
                breadth=np.digitize([float(x["breadth_fraction"]) for x in days], [.349120, .554590]),
                pins={"step1b_zip": STEP1, "step2_zip": STEP2, "native_index": digest(index), "gbbq_events": digest(events)})


def module_refs():
    return sys.modules["act078_inputs"], sys.modules["act078_metrics"]


def calendar_maps(state):
    epoch = date(1970, 1, 1).toordinal()
    days = state["calendar"]
    return ({day: i for i, day in enumerate(days)},
            {day: date.fromisoformat(str(day)).toordinal() - epoch for day in days})


def profile(run, stage):
    inp, _ = module_refs()
    probes = inp.verify_profile("compute")
    checks = {
        "run_directory_writable": inp.sandbox_check("file-write-data", run) == 0,
        "pinned_sources_write_denied": inp.sandbox_check("file-write-data", run.parent / "ACT078_STEP1B_20261129" / "full" / "NATIVE_PREFIX_INDEX.json") == 1,
    }
    if stage == "B":
        checks.update({
            "stage_a_features_write_denied": inp.sandbox_check("file-write-data", run / "STAGE_A_FEATURES.zip") == 1,
            "stage_a_receipt_write_denied": inp.sandbox_check("file-write-data", run / "STAGE_A_FREEZE.json") == 1,
        })
    if not all(checks.values()):
        raise PermissionError("ACT081 platform sandbox probes failed")
    return {**probes, **checks}
