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
import stat
import subprocess
import sys
from zoneinfo import ZoneInfo

from infrastructure.owned_io import SafeRoot

ZONE = ZoneInfo("Asia/Shanghai")
DATA = Path.home() / "Library/Application Support/com.lexi.v4.local/state/data"
SOURCE = DATA / "dualcore"
CALENDAR = Path(__file__).resolve().parents[1] / "contracts"
CALENDAR_SHA = "9e2638b69e25495478cecb6ed551713178fcb989a63ebb4ecfd59689615f0acb"
FLAGS = dict(market="A", FIT=0, RESEARCH_ONLY=True, production_allowed=False,
             buy_gate_updated=False, orders_sent=False)
LEGS = (("B1-60", "b1", "b1_60_scores.csv", "signal_date", "edge20_pass", "final_score"),
        ("OLD28_R1", "pft", "old28_r1_scores.csv", "trade_date", "stock_guard_pass", "raw_score"))


def wire(value):
    return (json.dumps(value, sort_keys=True, allow_nan=False) + "\n").encode()


def _file(local, pin, *, root=None):
    """Only a relative reference beneath a fixed V4 root. Never follow a path from a receipt."""
    base = SOURCE if root is None else root
    item = Path(local)
    if (not isinstance(local, str) or item.is_absolute() or ".." in item.parts or item.as_posix() != local
            or not item.parts or any(re.search(r"(?i)(^|[_.-])(val12|vault)($|[_.-])", p) for p in item.parts)):
        raise ValueError("INVALID_MANAGED_INPUT")
    if not isinstance(pin, dict) or type(pin.get("bytes")) is not int or not 0 < pin["bytes"] <= 64 * 1024**2:
        raise ValueError("INPUT_SIZE_UNBOUND")
    data = SafeRoot(base).read_bytes(local, max_bytes=pin["bytes"])
    if len(data) != pin["bytes"] or sha256(data).hexdigest() != pin.get("sha256"):
        raise ValueError("MANAGED_INPUT_DRIFT")
    return data


def _session(day):
    # Calendar bytes are a role member. A new year needs an independently admitted calendar.
    pin = {"bytes": 3473, "sha256": CALENDAR_SHA}
    cal = json.loads(_file(f"market_calendar_{day.year}.json", pin, root=CALENDAR))
    def opened(d):
        if d.year != cal["year"]:
            raise ValueError("CALENDAR_UNKNOWN")
        return d.weekday() < 5 and not any(p["start"] <= d.strftime("%Y%m%d") <= p["end"]
            for p in cal["markets"]["a_share"]["holiday_periods"])
    if not opened(day):
        return None
    prior = day - timedelta(days=1)
    while not opened(prior):
        prior -= timedelta(days=1)
    return prior.isoformat()


def _sealed(root, name, pin, mode):
    """Read only an owned, pinned regular file under an opened no-follow parent."""
    with root.parent(name) as (directory, leaf):
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            original = os.fstat(fd)
            if (not stat.S_ISREG(original.st_mode) or original.st_uid != os.getuid()
                    or original.st_nlink != 1 or stat.S_IMODE(original.st_mode) != mode
                    or type(pin["bytes"]) is not int or not 0 < original.st_size == pin["bytes"] <= 65536):
                raise ValueError("FREEZE_OWNERSHIP_OR_SIZE")
            raw = handle.read(original.st_size + 1)
            after = os.stat(leaf, dir_fd=directory, follow_symlinks=False)
            if (not os.path.samestat(original, after) or original.st_ctime_ns != after.st_ctime_ns
                    or len(raw) != original.st_size or sha256(raw).hexdigest() != pin["sha256"]):
                raise ValueError("FREEZE_CHANGED")
            return raw


def _frozen_leg(read, receipt, role):
    leg = receipt["legs"][role]
    data = read(role + ".csv", leg["artifact"])
    side = json.loads(read(role + ".receipt.json", leg["receipt"]))
    blocked = role == "OLD28_R1" and receipt["market_regime"] != "R1"
    expected = {**FLAGS, "contract_id": role, "trade_date": receipt["target_trade_date"],
                "natural_slot": False, "pit_certified": False, "run_mode": "RESEARCH_PRECOMPUTE",
                "artifact_sha256": sha256(data).hexdigest(), "artifact_bytes": len(data),
                "row_count": 0 if blocked else 5, "status": "BLOCKED_NON_R1" if blocked else "FROZEN_RESEARCH"}
    for key in ("signal_date", "target_trade_date", "inputs_sha256", "market_regime", "config_sha256"):
        expected[key] = receipt[key]
    if any(type(side.get(k)) is not type(v) or side[k] != v for k, v in expected.items()):
        raise ValueError("FREEZE_LEG_UNBOUND")
    header, *rows = data.decode("ascii").splitlines()
    if (header != "ts_code" or len(rows) != expected["row_count"] or len(set(rows)) != len(rows)
            or set(rows) != set(leg["names"]) or (blocked and data != b"ts_code\n")
            or any(not re.fullmatch(r"[0-9]{6}[.](SH|SZ)", code) for code in rows)):
        raise ValueError("FREEZE_LEG_MEMBERSHIP")
    return len(rows)


def _registered(day, signal):
    token = os.environ.get("V4_DUALCORE_INTAKE_PIN")
    if not token:
        return None
    pin = json.loads(token)
    if pin["day"] != day.isoformat():
        return None
    prefix = f"preselection_pools/{day:%Y%m%d}/dualcore/"
    root = SafeRoot(DATA)
    seal = json.loads(_sealed(root, prefix+"originals.receipt.json", pin["originals"], 0o400))
    receipt = json.loads(_sealed(root, prefix+"research.receipt.json", pin, 0o600))
    if (seal["schema"] != "v4.dualcore.originals.v1" or seal["research_receipt_sha256"] != pin["sha256"]
            or seal["natural_slot"] is not False or seal["source_json_paths"] != "OPAQUE_NOT_RUNTIME_REFERENCES"
            or any(type(seal.get(k)) is not type(v) or seal[k] != v for k,v in FLAGS.items())
            or receipt["schema"] != "v4.preselection.dualcore.research.v1" or pin["signal_date"] != signal
            or any(doc["signal_date"] != signal or doc["target_trade_date"] != day.isoformat()
                   or doc["market"] != "A" or doc["pit_certified"] is not False for doc in (seal, receipt))
            or receipt["calendar_sha256"] != CALENDAR_SHA or set(receipt["legs"]) != {"B1-60","OLD28_R1"}
            or receipt["market_regime"] not in ("R1","R2","R3","R4","R5")):
        raise ValueError("INTAKE_IDENTITY")
    def read(leaf, expected):
        if seal["originals"][leaf] != expected:
            raise ValueError("FREEZE_LINK")
        return _sealed(root, prefix+leaf, expected, 0o400)
    previous = _session(datetime.fromisoformat(signal).date())
    if set(receipt["anchors"]) != {previous, signal} or len(seal["originals"]) != 6:
        raise ValueError("FREEZE_ANCHORS")
    for date in (previous, signal):
        anchor = receipt["anchors"][date]
        signed = json.loads(read(date+".json", anchor["anchor"]))
        # The source paths are historical text. Never resolve them.
        files = {k: {"bytes": v["bytes"], "sha256": v["sha256"]} for k,v in signed["files"].items()}
        if (signed["date"] != date or files != anchor["files"]
                or set(files) != {"base","bridge","market","pool","receipt"}):
            raise ValueError("FREEZE_SOURCE_CHAIN")
    counts, failures = {}, {}
    for name in ("B1-60","OLD28_R1"):
        try:
            counts[name] = _frozen_leg(read, receipt, name)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            failures[name] = type(exc).__name__
    return dict(status="PIT_UNCERTIFIED", signal_date=signal,
                regime=receipt["market_regime"] if "OLD28_R1" in counts else None,
                inputs_sha256=pin["sha256"], config_sha256=receipt["config_sha256"], pit_certified=False,
                research_counts=counts, rejected_legs=failures, original_receipt_sha256=pin["originals"]["sha256"],
                source_sync_status=receipt["source_sync_status"])


def inputs(day):
    signal = _session(day)
    if not signal:
        return {"status":"NOOP_NON_TRADING_DAY"}
    token = os.environ.get("V4_DUALCORE_CONFIG_PIN")
    if token and os.environ.get("V4_DUALCORE_INTAKE_PIN"):
        raise ValueError("AMBIGUOUS_INPUT_AUTHORITY")
    if not token:
        return _registered(day, signal) or dict(status="UPSTREAM_POOL_MISSING", signal_date=signal)
    pin = json.loads(token)
    config = json.loads(_file("premarket_config.json", pin))
    if config.get("schema") != "v4.dualcore.managed.v1" or config.get("market") != "A":
        raise ValueError("CONFIG_IDENTITY")
    def resolve(ref):
        _file(ref["path"],ref)
        return str(SOURCE/ref["path"])
    step = datetime.fromisoformat(config["base_date"]).date() + timedelta(days=1)
    chain = []
    while step < day:
        date = step.isoformat()
        session = _session(step)
        step += timedelta(days=1)
        if not session:
            continue
        item = config["increments"].get(date)
        if item is None:
            return dict(status="UPSTREAM_POOL_MISSING",signal_date=signal,missing_signed_increments=[date])
        manifest = json.loads(_file(f"increments/{date}.json",item))
        if manifest["date"] != date or set(manifest["files"]) != {"receipt","bridge","base","pool","market"}:
            raise ValueError("INCREMENT_IDENTITY")
        refs = manifest["files"]
        files = {k:dict(path=resolve(v),sha256=v["sha256"]) for k,v in refs.items()}
        rc = json.loads(_file(refs["receipt"]["path"],refs["receipt"]))
        if (rc["date"] != date or rc["market"] != "A" or rc["FIT"] != 0 or rc.get("source_verified") is not True
                or any(refs[k] != rc["files"][k] for k in ("bridge","base","pool","market"))):
            raise ValueError("INCREMENT_UNBOUND")
        if rc.get("pit_certified") is not True or rc.get("sync_status") != "PASS":
            return dict(status="PIT_UNCERTIFIED",signal_date=signal)
        chain.append(dict(date=date,files=files))
    if not chain or chain[-1]["date"] != signal:
        return dict(status="UPSTREAM_POOL_MISSING",signal_date=signal)
    raw = _file(refs["market"]["path"],refs["market"]).decode("utf-8-sig")
    market, = csv.DictReader(io.StringIO(raw))
    if market["trade_date"] != signal or market["market_regime"] not in ("R1","R2","R3","R4","R5"):
        raise ValueError("INVALID_REGIME")
    deps = {k:dict(path=resolve(v),sha256=v["sha256"]) for k,v in config["core_dependencies"].items()}
    if not deps or any(Path(k).name!=k for k in [*deps,*config["base_pins"]]):
        raise ValueError("DEPENDENCY_SCOPE")
    bound = dict(signal_date=signal,increments=chain,owner=resolve(config["owner"]),b157=str(SOURCE/"b157"),
                 base_pins=config["base_pins"],core_dependencies=deps)
    return dict(status="BOUND",signal_date=signal,regime=market["market_regime"],bound=bound,
                config_sha256=pin["sha256"],engine=resolve(config["engine"]),names=resolve(config["names"]))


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


def readonly_d1_trend(day):
    """Project the exact A-only frozen input. No signals or history are re-computed."""
    info = inputs(day)
    base = dict(**FLAGS, target_trade_date=day.isoformat(), asof_trade_date=info.get("signal_date"),
                rows=[], pit_certified=False, market_regime_r1_r5=None, data_available_at=None,
                source_data_available_at=None, provider_available_at=None, clock_scope="CANNOT_CONFIRM")
    if info["status"] != "BOUND":
        return dict(base, status="CANNOT_CONFIRM", reason=info["status"],
                    missing_signed_increments=info.get("missing_signed_increments", []))
    last = info["bound"]["increments"][-1]
    pool = last["files"]["pool"]
    body = Path(pool["path"]).read_bytes()
    if sha256(body).hexdigest() != pool["sha256"] or last["date"] != info["signal_date"]:
        raise ValueError("D1_POOL_DRIFT")
    if body.startswith(b"PAR1"):
        # Only the native approved pool supplies fields. Do not recompute or infer missing clocks.
        import pyarrow.parquet as pq
        table = pq.ParquetFile(io.BytesIO(body))
        fields = ["ts_code","trade_date","asof_trade_date","signal_date","market","white_line",
                  "yellow_line","yellow_line_slope_5d","yellow_line_lag5","ma20","ma60","amount_cny",
                  "data_available_at"]
        used = [f for f in fields if f in table.schema_arrow.names]
        if "ts_code" not in used or table.metadata.num_rows > 20000:
            raise ValueError("D1_PARQUET_SCOPE")
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=used)
        writer.writeheader()
        for batch in table.iter_batches(batch_size=512,columns=used):
            writer.writerows(batch.to_pylist())
        body = out.getvalue().encode()
    return _project_trend(base, body, info, last)


def _project_trend(base, body, info, last):
    rows, seen = [], set()
    source = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    if not source.fieldnames or len(set(source.fieldnames)) != len(source.fieldnames):
        raise ValueError("D1_SCHEMA")
    for row in source:
        code = row["ts_code"]
        signal = info["signal_date"]
        dates = [row[key] for key in ("trade_date", "asof_trade_date", "signal_date") if key in row]
        if (not re.fullmatch(r"[0-9]{6}[.](SH|SZ|BJ)",code) or code in seen or not dates
                or set(dates) != {signal} or row.get("market","A") not in ("A","A_SHARE") or None in row):
            raise ValueError("D1_MEMBERSHIP_OR_DAY")
        seen.add(code)
        line = dict(ts_code=code, asof_trade_date=signal, market_regime_r1_r5=info["regime"],
                    data_available_at=None, source_data_available_at=None, provider_available_at=None,
                    clock_scope="CANNOT_CONFIRM")
        for field in ("white_line","yellow_line","yellow_line_slope_5d","yellow_line_lag5","ma20","ma60","amount_cny"):
            value = row.get(field)
            line[field] = None if value in (None, "", "UNKNOWN", "CANNOT_CONFIRM") else float(value)
            if line[field] is not None and not math.isfinite(line[field]):
                raise ValueError("D1_NONFINITE")
        if row.get("data_available_at"):
            stamp = datetime.fromisoformat(row["data_available_at"])
            if (not stamp.tzinfo or stamp.astimezone(ZONE).date().isoformat() < signal
                    or stamp > min(now(), datetime.fromisoformat(base["target_trade_date"]+"T08:30:00+08:00"))):
                raise ValueError("D1_CLOCK")
            line["source_data_available_at"] = row["data_available_at"]
        gaps = [k for k,v in line.items() if v is None and k not in ("yellow_line_slope_5d","yellow_line_lag5","source_data_available_at","provider_available_at")]
        if line["yellow_line_slope_5d"] is None and line["yellow_line_lag5"] is None:
            gaps.append("yellow_line_slope_5d_or_lag5")
        rows.append(dict(line, missing=gaps, status="CANNOT_CONFIRM" if gaps else "OBSERVED"))
    times = [r["source_data_available_at"] for r in rows]
    return {**base, "rows":rows, "market_regime_r1_r5":info["regime"],
            "data_available_at":None, "provider_available_at":None, "clock_scope":"CANNOT_CONFIRM",
            "source_data_available_at":max(times,key=datetime.fromisoformat) if times and all(times) else None,
            "source_sha256":{k:v["sha256"] for k,v in last["files"].items()},
            "status":"OBSERVED" if rows and all(not r["missing"] for r in rows) else "CANNOT_CONFIRM"}


def _publish_leg(root, prefix, meta, role, regime, raw, data, inputs_sha, limit):
    blocked = role == "OLD28_R1" and regime != "R1"
    if blocked and data != b"ts_code\n":
        raise ValueError("NON_R1_NOT_EMPTY")
    if now() >= limit - timedelta(seconds=2):
        raise ValueError("LATE")
    csv_name = prefix+role+".csv"
    rc_name = prefix+role+".receipt.json"
    root.write_bytes(csv_name,data,require_absent=True)
    stamp = now()
    if stamp >= limit or root.read_bytes(csv_name,max_bytes=4096) != data:
        raise ValueError("ARTIFACT_LATE_OR_CHANGED")
    sha = sha256(data).hexdigest()
    receipt = dict(meta, schema="v4.dualcore.freeze.v1", contract_id=role, market_regime=regime,
                   status="BLOCKED_NON_R1" if blocked else "FROZEN", row_count=0 if blocked else 5,
                   bytes=len(data), sha256=sha, artifact_sha256=sha, artifact_bytes=len(data),
                   trade_date=meta["target_trade_date"], observed_at=stamp.isoformat(),
                   inputs_sha256=inputs_sha, scores_sha256=None if blocked else sha256(raw).hexdigest(),
                   run_mode="NATURAL", natural_slot=True, pit_certified=False)
    rc = wire(receipt)
    root.write_bytes(rc_name,rc,require_absent=True)
    if root.read_bytes(rc_name,max_bytes=8192)!=rc or root.read_bytes(csv_name,max_bytes=4096)!=data or now()>=limit:
        raise ValueError("RECEIPT_LATE_OR_CHANGED")
    def ref(path, content):
        return dict(path=str(DATA/path),bytes=len(content),sha256=sha256(content).hexdigest())
    return dict(artifact=ref(csv_name,data),receipt=ref(rc_name,rc))


def issue(data_root, business_date):
    current = now()
    day = current.date()
    limit = current.replace(hour=8,minute=30,second=0,microsecond=0)
    if current.strftime("%Y%m%d%H") != business_date+"08" or current >= limit:
        return dict(status="NOT_DUE")
    if Path(data_root) != DATA or not DATA.is_absolute():
        raise ValueError("OUTPUT_ROOT_NOT_ENROLLED")
    with SafeRoot(DATA).directory():
        pass
    info = inputs(day)
    if info["status"] == "NOOP_NON_TRADING_DAY":
        return info
    root = SafeRoot(data_root)
    prefix = "preselection_pools/"+business_date+"/"
    run = "dualcore_freeze/"+business_date+"/"
    meta = dict(**FLAGS, owner="V4_MAIN_0800", signal_date=info["signal_date"],
                target_trade_date=day.isoformat(), config_sha256=info.get("config_sha256"))
    with root.kernel_lock(run+"owner.lock",timeout=0.2):
        try:
            root.read_bytes(run+"claim.json", max_bytes=4096)
            return dict(status="ALREADY_CLAIMED")
        except FileNotFoundError:
            root.write_bytes(run+"claim.json",wire(dict(meta,claimed_at=now().isoformat())), require_absent=True)
        blocked = info.get("regime") in ("R2","R3","R4","R5")
        result, pools = {}, {}
        if blocked:
            if inputs(day) != info:
                raise ValueError("SOURCE_CHANGED")
            digest = info.get("inputs_sha256") or sha256(wire(info["bound"])).hexdigest()
            pools["OLD28_R1"] = _publish_leg(root,prefix,meta,"OLD28_R1",info["regime"],
                                                None,b"ts_code\n",digest,limit)
            result["OLD28_R1"] = "BLOCKED_NON_R1"
        if info["status"] != "BOUND":
            info = {**info, "legs":result, "verified_sources":pools}
            root.write_bytes(run+"missing.json",wire({**meta,**info}), require_absent=True)
            return info
        manifest = wire(info["bound"])
        root.write_bytes(run+"inputs.json",manifest, require_absent=True)
        folder = Path(data_root)/run
        with Path(info["names"]).open(encoding="utf-8-sig") as f:
            names = {r["ts_code"]:r["name"].strip() for r in csv.DictReader(f)}
        index = prefix+day.isoformat()+".v2_sources.json"
        if os.path.lexists(Path(data_root)/index):
            raise ValueError("EXISTING_INDEX")
        def ref(path, data):
            if root.read_bytes(path,max_bytes=65536) != data:
                raise ValueError("READBACK_MISMATCH")
            return dict(path=str(Path(data_root).absolute()/path),bytes=len(data),sha256=sha256(data).hexdigest())

        for leg in LEGS:
            role, action, filename = leg[:3]
            if role in pools:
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
            pools[role] = _publish_leg(root,prefix,meta,role,info["regime"],raw,data,
                                       sha256(manifest).hexdigest(),limit)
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
