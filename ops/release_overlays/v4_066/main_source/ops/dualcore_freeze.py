"""V4 Main 08:00 A-only signed increment consumer. Never call the retired job."""
import csv
from datetime import datetime, timedelta
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

from infrastructure.owned_io import SafeRoot

ZONE = ZoneInfo("Asia/Shanghai")
SOURCE = Path.home() / "Desktop/学习/agents调试/_active_runs/W9_R12_V193_PROBE_AND_PREMARKET_20261210"
CONFIG = "d3ea07d0e6f3c32e30d2023adf8550c1ef90ab1aaaaf456e9f31ce7e2165366c"
FLAGS = dict(market="A", FIT=0, RESEARCH_ONLY=True, production_allowed=False,
             buy_gate_updated=False, orders_sent=False)
LEGS = (("B1-60", "b1", "b1_60_scores.csv", "signal_date", "edge20_pass", "final_score"),
        ("OLD28_R1", "pft", "old28_r1_scores.csv", "trade_date", "stock_guard_pass", "raw_score"))


def wire(value):
    return (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()


def checked(path, digest=None):
    path = SOURCE / Path(path).expanduser()
    if (path.resolve() != path or not path.is_file()
            or re.search(r"(?i)(?:^|[/_. -])(val12|vault)(?:$|[/_. -])", str(path))):
        raise ValueError("UNSAFE_OR_MISSING_SOURCE")
    with path.open("rb") as stream:
        h = sha256()
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(part)
    if digest != h.hexdigest():
        raise ValueError("SOURCE_SHA_MISMATCH")
    return path


def inputs(day):
    config = json.loads(checked("premarket_config.json", CONFIG).read_bytes())
    def resolve(ref):
        return checked(ref["path"], ref["sha256"])
    calendar = json.loads(resolve(config["calendars"][str(day.year)]).read_bytes())
    def session(d):
        if d.year != calendar["year"]:
            raise ValueError("CALENDAR_UNKNOWN")
        return d.weekday() < 5 and not any(p["start"] <= d.strftime("%Y%m%d") <= p["end"]
            for p in calendar["markets"]["a_share"]["holiday_periods"])
    if not session(day):
        return {"status":"NOOP_NON_TRADING_DAY"}
    step = datetime.fromisoformat(config["base_date"]).date() + timedelta(days=1)
    dates = []
    while step < day:
        if session(step):
            dates.append(step.isoformat())
        step += timedelta(days=1)
    root = SOURCE / config["signed_inputs"]
    paths = {d:root / (d+".json") for d in dates}
    missing = [d for d,p in paths.items() if not p.is_file()]
    if not dates or missing:
        return dict(status="UPSTREAM_POOL_MISSING", missing_signed_increments=missing,
                    signal_date=dates[-1] if dates else None)
    chain = []
    for date, path in paths.items():
        if path.resolve() != path:
            raise ValueError("SIGNED_INPUT_SYMLINK")
        entry = json.loads(path.read_bytes())
        files = {}
        for key in ("receipt","bridge","base","pool","market"):
            ref = entry["files"][key]
            files[key] = dict(path=str(resolve(ref)), sha256=ref["sha256"])
        receipt = json.loads(Path(files["receipt"]["path"]).read_bytes())
        if (entry["date"] != date or receipt["date"] != date or receipt["FIT"] != 0
                or any(files[k]["sha256"] not in json.dumps(receipt) for k in ("bridge","base","pool","market"))):
            raise ValueError("SIGNED_INPUT_UNBOUND")
        chain.append(dict(date=date, files=files))
    with Path(chain[-1]["files"]["market"]["path"]).open(encoding="utf-8-sig") as stream:
        market, = csv.DictReader(stream)
    if market["trade_date"] != dates[-1] or market["market_regime"] not in ("R1","R2","R3","R4","R5"):
        raise ValueError("INVALID_REGIME")
    deps = {k:dict(path=str(resolve(v)),sha256=v["sha256"]) for k,v in config["core_dependencies"].items()}
    bound = dict(signal_date=dates[-1], increments=chain, owner=str(resolve(config["owner"])),
                 b157=str(Path(config["b157"]).expanduser()), base_pins=config["base_pins"], core_dependencies=deps)
    return dict(status="BOUND", signal_date=dates[-1], regime=market["market_regime"], bound=bound,
                engine=str(resolve(config["engine"])), names=str(resolve(config["names"])))


def validated(raw, leg, signal, names):
    role, _, _, date_col, gate, score = leg
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    rows = [row for _,row in zip(range(5),reader)]
    if len(rows) != 5 or len({row["ts_code"] for row in rows}) != 5:
        raise ValueError("INCOMPLETE_OR_DUPLICATE")
    for row in rows:
        code = row["ts_code"]
        if (not re.fullmatch(r"[0-9]{6}[.](SH|SZ)", code) or not names.get(code)
                or row[date_col] != signal or row[gate] != "True" or not math.isfinite(float(row[score]))
                or (role == "OLD28_R1" and row["market_regime"] != "R1")):
            raise ValueError("LEG_VALIDATION_FAILED")
    return ("ts_code\n" + "".join(row["ts_code"]+"\n" for row in rows)).encode()


def now():
    return datetime.now(ZONE)


def issue(data_root, business_date):
    current = now()
    day = current.date()
    limit = current.replace(hour=8,minute=30,second=0,microsecond=0)
    if current.strftime("%Y%m%d%H") != business_date+"08" or current >= limit:
        return dict(status="NOT_DUE")
    info = inputs(day)
    if info["status"] == "NOOP_NON_TRADING_DAY":
        return info
    root = SafeRoot(data_root)
    prefix = "preselection_pools/"+business_date+"/"
    run = "dualcore_freeze/"+business_date+"/"
    meta = dict(**FLAGS, owner="V4_MAIN_0800", signal_date=info["signal_date"],
                target_trade_date=day.isoformat(), config_sha256=CONFIG)
    with root.kernel_lock(run+"owner.lock",timeout=0.2):
        try:
            root.read_bytes(run+"claim.json", max_bytes=4096)
            return dict(status="ALREADY_CLAIMED")
        except FileNotFoundError:
            root.write_bytes(run+"claim.json",wire(dict(meta,claimed_at=now().isoformat())), require_absent=True)
        if info["status"] != "BOUND":
            root.write_bytes(run+"missing.json",wire({**meta,**info}), require_absent=True)
            return info
        manifest = wire(info["bound"])
        root.write_bytes(run+"inputs.json",manifest, require_absent=True)
        folder = Path(data_root)/run
        with Path(info["names"]).open(encoding="utf-8-sig") as f:
            names = {r["ts_code"]:r["name"].strip() for r in csv.DictReader(f)}
        result, pools = {}, {}
        index = prefix+day.isoformat()+".v2_sources.json"
        if os.path.lexists(Path(data_root)/index):
            raise ValueError("EXISTING_INDEX")
        def ref(path, data):
            if root.read_bytes(path,max_bytes=65536) != data:
                raise ValueError("READBACK_MISMATCH")
            return dict(path=str(Path(data_root).absolute()/path),bytes=len(data),sha256=sha256(data).hexdigest())

        for leg in LEGS:
            role, action, filename = leg[:3]
            if role == "OLD28_R1" and info["regime"] != "R1":
                result[role] = "BLOCKED_NON_R1"
                continue
            remaining = (limit-now()).total_seconds()-3
            if remaining <= 0:
                raise ValueError("LATE")
            subprocess.run([sys.executable,"-B",info["engine"],action,str(folder/"inputs.json"),str(folder)],
                           timeout=min(remaining,180),check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            raw = root.read_bytes(run+filename,max_bytes=16*1024*1024)
            data = validated(raw,leg,info["signal_date"],names)
            if inputs(day) != info or now() >= limit:
                raise ValueError("SOURCE_CHANGED_OR_LATE")
            artifact, receipt = prefix+role+".csv",prefix+"receipts/"+role+".json"
            for path in (artifact,receipt):
                if os.path.lexists(Path(data_root)/path):
                    raise ValueError("EXISTING_ARTIFACT")
            root.write_bytes(artifact,data, require_absent=True)
            stamp = now()
            if stamp >= limit or root.read_bytes(artifact,max_bytes=4096) != data:
                raise ValueError("LATE_OR_CHANGED")
            owner = dict(meta, contract_id=role, market_regime=info["regime"], row_count=5,
                         observed_at=stamp.isoformat(), artifact_sha256=sha256(data).hexdigest(),
                         artifact_bytes=len(data), inputs_sha256=sha256(manifest).hexdigest(),
                         scores_sha256=sha256(raw).hexdigest(), run_mode="NATURAL")
            root.write_bytes(receipt,wire(owner), require_absent=True)
            pools[role] = dict(artifact=ref(artifact,data),receipt=ref(receipt,wire(owner)))
            result[role] = pools[role]["receipt"]["sha256"]
        if inputs(day) != info or now() >= limit - timedelta(seconds=2):
            raise ValueError("INDEX_LATE_OR_SOURCE_CHANGED")
        payload = wire(dict(meta, frozen_sources=dict(pools=pools)))
        pending = run+"index.pending"
        root.write_bytes(pending,payload,require_absent=True)
        if now() >= limit - timedelta(seconds=2):
            raise ValueError("INDEX_LATE")
        try:
            if not root.link_exact_bytes(pending,index,payload):
                raise ValueError("INDEX_BINDING_FAILED")
            index_ref = ref(index,payload)
            if now() >= limit:
                raise ValueError("INDEX_LATE")
        except BaseException:
            # Withdraw only our own link, keeping the private evidence and claim.
            published = Path(data_root)/index
            if (not published.is_symlink() and published.exists()
                    and published.samefile(Path(data_root)/pending)):
                root.unlink_if_same(index,payload)
            raise
        return dict(status="FROZEN" if info["regime"]=="R1" else "PARTIAL",legs=result,owner_sources=index_ref)
