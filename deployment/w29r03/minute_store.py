"""Immutable per-session parquet blocks. Journals restart from the last verified group."""
from contextlib import contextmanager
from datetime import datetime
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo
from ops.minute_scope import check, digest, raw, scope, session
from ops.minute_feed import Feed, grid

HOME = Path.home() / "Library/Application Support/com.lexi.v4.local"
ROOT = HOME / "state/data/market_minutes"
BJ = ZoneInfo("Asia/Shanghai")
FIELDS = ["symbol","trade_date","minute_end","open","high","low","close","volume_native","amount_native"]
SAFETY = dict(FIT=0, RESEARCH_ONLY=True, production_allowed=False, orders_sent=False,
              buy_gate_updated=False, Futu_history_calls=0, adjusted=False)


def wire(obj):
    return (json.dumps(obj,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(",",":"))+"\n").encode()


def stamp():
    return datetime.now(BJ).isoformat(timespec="seconds")


def ensure(p):
    check(p.resolve() == p, "UNSAFE_OUTPUT")
    p.mkdir(mode=0o700,parents=True,exist_ok=True)
    check(p.resolve() == p and p.stat().st_uid == os.getuid(), "OUTPUT_OWNER")


@contextmanager
def locked(root):
    ensure(root)
    fd = os.open(root/"collector.lock", os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
        check(os.path.samestat(os.fstat(fd),(root/"collector.lock").lstat()), "LOCK_MOVED")
        yield
    finally:
        os.close(fd)


def atomic(path, data, mode=0o400):
    check(path.resolve() == path and path.parent.is_dir(), "UNSAFE_TARGET")
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())
    os.replace(f.name, path)


def block(folder, records, symbols, endpoints):
    import pyarrow as pa
    import pyarrow.parquet as pq
    check(bool(records), "EMPTY_PART")
    table = pa.table({key: col for key,col in zip(FIELDS,zip(*records))})
    with tempfile.NamedTemporaryFile(dir=folder,delete=False) as f:
        pq.write_table(table, f, compression="zstd",version="2.6")
        f.flush()
        os.fchmod(f.fileno(),0o400)
        os.fsync(f.fileno())
    pin = digest(f.name)
    path = folder/(pin+".parquet")
    os.replace(f.name,path)
    return dict(sha256=pin, symbols=symbols, rows=len(records), hosts=sorted(endpoints), observed_at=stamp())


def collect(root, day, lane, feed_class=Feed):
    trading, half = session(day,lane)
    if not trading:
        return {"status":"SKIP_NON_TRADING_DAY"}
    codes, anchor = scope(day,lane)
    key = sha256(wire([day,lane,anchor,codes])).hexdigest()
    folder = root/day/lane/key
    ensure(folder)
    journal = folder/"progress.json"
    parts, failures, seen = [], {}, set()
    if journal.exists():
        past = json.loads(raw(journal))
        check(past["identity"] == key, "JOURNAL_ID")
        for part in past["parts"]:
            pin = part["sha256"]
            check(len(pin)==64 and pin.isalnum() and digest(folder/(pin+".parquet")) == pin
                  and not seen.intersection(part["symbols"]), "PART_DRIFT")
            seen.update(part["symbols"])
            parts.append(part)
    check(seen.issubset(codes) and sum(len(b["symbols"]) for b in parts)==len(seen), "OUTSIDE_UNIVERSE")
    for part in parts:
        check(part["rows"] == len(part["symbols"])*len(grid(lane,half)), "PART_COUNT")
    pending = [s for s in codes if s not in seen]
    feed = feed_class(lane)
    down = 0
    try:
        for start in range(0,len(pending),48):
            records, symbols, endpoints = [], [], set()
            for sym in pending[start:start+48]:
                try:
                    rows = feed.get(sym,day,half)
                except Exception as exc:
                    failures[sym] = str(exc)[:96] if isinstance(exc,ValueError) else type(exc).__name__
                    if not isinstance(exc,ValueError):
                        feed.close()
                        down += 1
                        if down >= 6:
                            raise ConnectionError("PROVIDER_UNAVAILABLE") from exc
                    continue
                down = 0
                records.extend((sym,*row) for row in rows)
                symbols.append(sym)
                endpoints.add(feed.endpoint)
            if symbols:
                parts.append(block(folder,records,symbols,endpoints))
                seen.update(symbols)
            atomic(journal,wire(dict(identity=key, parts=parts, failed=failures)))
            print(stamp(),lane,len(seen),len(failures),len(codes),flush=True)
    finally:
        feed.close()
    check(scope(day,lane)==(codes,anchor), "OWNER_MOVED")
    bars = len(grid(lane,half))
    check(seen and seen.isdisjoint(failures) and seen|set(failures)==set(codes)
          and sum(p["rows"] for p in parts)==bars*len(seen), "NO_DATA_OR_RECONCILIATION")
    result=dict(day=day,lane=lane,identity=key,authority=anchor,parts=parts,quarantine=failures,
                received=len(seen),expected=len(codes),bars_per_symbol=bars,rows=bars*len(seen),
                source="TDX_MAC_7" if lane=="A" else "TDX_EXHQ_71_7",
                status="READY" if not failures else "PARTIAL_WITH_ROWS",**SAFETY)
    data=wire(result)
    pin=sha256(data).hexdigest()
    if not (folder/(pin+".json")).exists():
        atomic(folder/(pin+".json"),data)
    check(digest(folder/(pin+".json"))==pin,"RECEIPT_DRIFT")
    return dict(day=day,lane=lane,identity=key,sha256=pin,received=len(seen),expected=len(codes),
                quarantined=len(failures),rows=bars*len(seen),status=result["status"],updated_at=stamp())
