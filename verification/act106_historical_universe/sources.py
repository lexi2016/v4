"""Frozen ACT106 local inputs and bounded fixed-record reads."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import Struct
from types import ModuleType
from zipfile import ZipFile
import json
import os
import re
import sys

HERE = Path(__file__).resolve().parent
RUN = HERE.parents[2]
OUT = RUN / "output"
STEM = RUN.name
START, END, STAR_OPEN, BJ_OPEN = 20190102, 20231229, 20190722, 20211115
STEP = Path("/Users/lexi/Desktop/学习/v4_app/artifacts/ACT078_STEP1B_20261129/full")
NATIVE = (Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/workspace/数据/runtime/cache")
          / "data_layer_daily_formula_increment_update_v1/native_archive_members"
          / "a56c962378a5d3dd86a90186cc830ee6c8fd968557ce6eddeb310d203c5ff3c0")
PINS = {
    "NATIVE_PREFIX_INDEX.json": "e72f293e5ec26614176d47741f5bf87e959e7aadf2f12aca2bd288bfc7c829f0",
    "GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json": "62b682e708d1e707b7c751848851f39016f92dfdcc530d971a10557724b56802",
    "ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip": "46c0c012694d847d734adbe924a87317d987f4d0098830b7d506c3b4b7a01966",
}
NATIVE_ID = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)\Z")
DT = Struct("<i")
RECORD_BYTES = 32
BOARDS = ("MAIN", "GEM", "STAR", "BJ", "A_BOARD_UNRESOLVED")
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False,
              buy_gate_updated=False, orders_sent=False, strategy_pnl_backtest=False)


def require(condition, error):
    if not condition:
        raise ValueError(error)


def digest(body):
    return sha256(body).hexdigest()


def pinned(path, expected):
    require(path.resolve() == path, f"unexpected source alias: {path}")
    payload = path.read_bytes()
    require(digest(payload) == expected, f"pin mismatch: {path.name}")
    return payload


def identity(stamp):
    return [stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns]


def board_for(code):
    if code.endswith(".BJ"):
        return "BJ"
    if code.endswith(".SH"):
        require(code.startswith(("60", "688", "689")), f"unexpected SH instrument {code}")
        return "STAR" if code.startswith(("688", "689")) else "MAIN"
    if code.startswith(("300", "301")):
        return "GEM"
    if code.startswith("00"):
        return "MAIN"
    require(code.startswith("30"), f"unexpected SZ instrument {code}")
    return "A_BOARD_UNRESOLVED"


def open_native(code):
    require(NATIVE_ID.fullmatch(code), "unexpected pathname")
    return os.open(NATIVE / (code + ".day"), os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)


def exact(fd, length, offset):
    result = os.pread(fd, length, offset)
    require(len(result) == length, f"short physical read at offset {offset}")
    return result


def lower_bound(entry):
    """Search only four-byte date keys within the signed monotonically ordered prefix."""
    code = entry["code"]
    board = board_for(code)
    start = {"BJ": BJ_OPEN, "STAR": STAR_OPEN}.get(board, START)
    left, right = 0, entry["legal_records"]
    stop = right
    full_rows = entry["source_records"]
    require(0 < stop <= full_rows and entry["identity"][2] == full_rows * RECORD_BYTES
            and entry["valid_prefix_bytes"] == stop * RECORD_BYTES
            and entry["last_legal_date"] <= END, f"signed upper boundary invalid: {code}")
    keys = {}

    def date_key(fd, row):
        require(0 <= row < stop, f"date-key probe outside signed prefix: {code}")
        if row not in keys:
            keys[row] = DT.unpack(exact(fd, DT.size, row * RECORD_BYTES))[0]
        return keys[row]

    fd = open_native(code)
    try:
        require(identity(os.fstat(fd)) == entry["identity"], f"source identity drift: {code}")
        while left < right:
            mid = (left + right) // 2
            if date_key(fd, mid) < start:
                left = mid + 1
            else:
                right = mid
        first = date_key(fd, left) if left < stop else None
        last = date_key(fd, stop - 1)
        require(last == entry["last_legal_date"] and (first is None or start <= first <= last)
                and (left == 0 or date_key(fd, left - 1) < start), f"date-key boundary drift: {code}")
        require(identity(os.fstat(fd)) == entry["identity"], f"source identity drift: {code}")
    finally:
        os.close(fd)
    return dict(code=code, board=board, relative_path=code + ".day", identity=entry["identity"],
                start_row_inclusive=left, end_row_exclusive=stop, full_container_rows=full_rows,
                first_admitted_date=first, last_signed_date=last,
                date_probes=len(keys), signed_prefix_date_key_sha256=entry["date_header_sha256"])


def inputs():
    require(NATIVE.resolve() == NATIVE, "native generation root alias")
    index = json.loads(pinned(STEP / "NATIVE_PREFIX_INDEX.json", PINS["NATIVE_PREFIX_INDEX.json"]))
    entries = index["entries"]
    require(index["cutoff"] == 20231231 and not index["canary"] and index["source_generation"] == NATIVE.name
            and len(entries) == len({e["code"] for e in entries}) == 5600, "historical index identity")
    legal = [e for e in entries if e["status"] == "OK"]
    require(len(legal) == 5256 and all(e["status"] in {"OK", "NO_LEGAL_PREFIX"} for e in entries),
            "unexpected native inventory statuses")
    calendar = [day for day in index["observed_SSE_SZSE_dates"] if START <= day <= END]
    bj = [day for day in index["observed_BJ_dates"] if BJ_OPEN <= day <= END]
    require(calendar == sorted(set(calendar)) and len(calendar) == 1214
            and (calendar[0], calendar[-1]) == (START, END)
            and bj == [day for day in calendar if day >= BJ_OPEN], "native calendars diverged")
    ignored = [{"code": e["code"], "relative_path": e["code"] + ".day", "full_container_rows": e["source_records"]}
               for e in entries if e["status"] == "NO_LEGAL_PREFIX"]
    require(all(NATIVE_ID.fullmatch(e["code"]) for e in entries), "unexpected native IDs")
    return legal, calendar, ignored


def prepare(workers):
    legal, days, ignored = inputs()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        slices = list(pool.map(lower_bound, legal))
    return slices, days, ignored


def kernel():
    payload = pinned(STEP / "ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip",
                     PINS["ACT078_STEP1B_TDX_NATIVE_DIAGNOSTIC_PACK_20261129.zip"])
    with ZipFile(BytesIO(payload)) as bundle:
        manifest = json.loads(bundle.read("ACT078_STEP1B_MANIFEST.json"))
        approved = manifest["input_pins"]
        require(approved["ordered_native_prefix_index_summed_SHA256"] == PINS["NATIVE_PREFIX_INDEX.json"]
                and approved["admitted_GBBQ_event_file_sha256"] == PINS["GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json"],
                "cross-binding to ACT078 manifest failed")
        for name in ("act078_inputs", "act078_metrics"):
            body = bundle.read("code/" + name + ".py")
            require(digest(body) == manifest["implementation"][name + ".py"], f"kernel drift {name}")
            module = ModuleType(name)
            module.__file__ = str(HERE / (name + ".py"))
            sys.modules[name] = module
            exec(compile(body, name + ".py", "exec"), module.__dict__)
    require(sys.modules["act078_inputs"].ROOT == NATIVE, "native reader generation mismatch")
    metrics = sys.modules["act078_metrics"]
    require(metrics.NATIVE.itemsize == RECORD_BYTES, "native record layout")
    metrics.CUT = END
    return metrics


def actions():
    body = pinned(STEP / "GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json",
                  PINS["GBBQ_EFFECTIVE_EVENTS_THROUGH_2023.json"])
    events = json.loads(body)["data"]
    require(all(len(event) == 5 and event[0] <= END for sequence in events.values() for event in sequence),
            "post-cutoff or malformed effective-date event")
    return events


def numeric(entry):
    start, stop = (entry["start_row_inclusive"], entry["end_row_exclusive"])
    code = entry["code"]
    require(entry["relative_path"] == code + ".day" and 0 <= start <= stop
            and stop * RECORD_BYTES <= entry["identity"][2], f"invalid authorized subrange {code}")
    fd = open_native(code)
    try:
        require(identity(os.fstat(fd)) == entry["identity"], f"numeric source identity drift: {code}")
        blob = exact(fd, (stop - start) * RECORD_BYTES, start * RECORD_BYTES) if start < stop else b""
        require(identity(os.fstat(fd)) == entry["identity"], f"numeric source changed during read: {code}")
    finally:
        os.close(fd)
    return blob


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode() + b"\n"


def emit(path, body):
    with path.open("xb") as stream:
        stream.write(body)


def v1(scope):
    returned = {}
    for key, path in scope["v1_paths"].items():
        expected = scope["v1_sha256_before"][key]
        returned[key] = digest(pinned(Path(path), expected))
    return returned
