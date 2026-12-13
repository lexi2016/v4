"""One-time V4 research intake. No service, pointer, role, or source edits."""
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from uuid import uuid4
from zoneinfo import ZoneInfo

HERE = Path(__file__).absolute().parent
RUN = HERE.parent
NATIVE = Path.home() / "Library/Application Support/com.lexi.v4.local/state/data"
TARGET = NATIVE / "preselection_pools/20261214/dualcore"
PIN = "e5cec877f02a801214a657e6eaed268f37d2f4ceca00fe0c05dee29470dad3f0"
INTAKE = "1f6ed6bcfcc31230a416379011680c37d222d0305d7424563b12ba83910b5c3c"
SIDECAR = "originals.receipt.json"
ZONE = ZoneInfo("Asia/Shanghai")
CUTOFF = dt.datetime(2026, 12, 14, 7, 30, tzinfo=ZONE)
NEW = ("2026-12-10.json", "2026-12-11.json")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def clock():
    stamp = dt.datetime.now(ZONE)
    require(stamp.date() == CUTOFF.date() and stamp < CUTOFF - dt.timedelta(seconds=60), "STOP_0730")
    return stamp.isoformat()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def wire(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()


def physical(p):
    require(p.is_absolute() and ".." not in p.parts, "PATH")
    q = Path(p.anchor)
    for name in p.parts[1:]:
        q = q / name
        require(not q.is_symlink(), "SYMLINK")
    return p


def source_files():
    anchor = physical(RUN / "evidence/anchors.json").read_bytes()
    require(sha(anchor) == PIN, "ANCHOR_DRIFT")
    refs = json.loads(anchor)
    src = {}
    for name, ref in refs.items():
        root = RUN.parent / ("W9_R12_V193_PROBE_AND_PREMARKET_20261210/signed_inputs"
                             if name in NEW else "V4_W11_DUALCORE_20261214/freeze")
        data = physical(root / name).read_bytes()
        require([len(data), sha(data)] == ref, "SOURCE_DRIFT")
        src[name] = data
    return src


def checked(fd, n, expected, mode):
    ident = os.fstat(fd)
    require(stat.S_ISREG(ident.st_mode) and ident.st_uid == os.getuid() and ident.st_nlink == 1
            and stat.S_IMODE(ident.st_mode) == mode and ident.st_size == len(expected)
            and os.pread(fd, len(expected)+1, 0) == expected, "INVALID_DESTINATION:" + n)
    return ident


def opened(parent, n):
    return os.open(n, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)


def publish(parent, name, data, additions):
    temporary = ".seal-" + uuid4().hex
    f = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=parent)
    try:
        require(os.write(f, data) == len(data), "SHORT_WRITE")
        os.fsync(f)
        clock()
        os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
        additions[name] = data
    finally:
        os.close(f)
        os.unlink(temporary, dir_fd=parent)
    os.fsync(parent)


def verify(parent, name, data, mode):
    fd = opened(parent, name)
    try:
        return checked(fd, name, data, mode)
    finally:
        os.close(fd)


def seal(dest, src, checkpoint):
    parent = os.open(physical(dest), os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    originals = {}
    additions = {}
    try:
        fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(parent)
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700, "OWNER")
        old = sorted(set(src) - set(NEW))
        require(set(os.listdir(parent)) == set(old) | {"research.receipt.json"}, "NOT_PRISTINE")
        research = physical(dest / "research.receipt.json").read_bytes()
        require(sha(research) == INTAKE, "RESEARCH_PIN")
        verify(parent, "research.receipt.json", research, 0o600)
        for name in old:
            verify(parent, name, src[name], 0o600)
        for name in NEW:
            key = name.removesuffix(".json")
            ref = json.loads(research)["anchors"][key]["anchor"]
            require(ref == {"bytes": len(src[name]), "sha256": sha(src[name])}, "INDEX_PIN")
        record = dict(schema="v4.dualcore.originals.v1", market="A", target_trade_date="2026-12-14",
                      signal_date="2026-12-11", pit_certified=False, natural_slot=False,
                      RESEARCH_ONLY=True, FIT=0, orders_sent=False, production_allowed=False,
                      buy_gate_updated=False, research_receipt_sha256=INTAKE,
                      originals={n:dict(bytes=len(b),sha256=sha(b)) for n,b in src.items()},
                      source_json_paths="OPAQUE_NOT_RUNTIME_REFERENCES", registered_at=clock())
        body = wire(record)
        for n in old:
            clock()
            fd = opened(parent, n)
            try:
                checked(fd, n, src[n], 0o600)
            except BaseException:
                os.close(fd)
                raise
            originals[n] = fd
            os.fchmod(fd, 0o400)
            os.fsync(fd)
            checkpoint(n)
        for n in NEW:
            publish(parent, n, src[n], additions)
            checkpoint(n)
        require(os.path.samestat(info, physical(dest).stat()), "ROOT_CHANGED")
        for n, data in src.items():
            verify(parent, n, data, 0o400)
        require(source_files() == src, "UPSTREAM_CHANGED")
        verify(parent, "research.receipt.json", research, 0o600)
        publish(parent, SIDECAR, body, additions)
        verify(parent, SIDECAR, body, 0o400)
        checkpoint(SIDECAR)
        return record
    except BaseException:
        for n in reversed(additions):
            verify(parent, n, additions[n], 0o400)
            os.unlink(n, dir_fd=parent)
        for n, fd in originals.items():
            if stat.S_IMODE(os.fstat(fd).st_mode) == 0o400:
                require(os.path.samestat(os.fstat(fd), verify(parent, n, src[n], 0o400)), "ROLLBACK_DRIFT")
                os.fchmod(fd, 0o600)
                os.fsync(fd)
        os.fsync(parent)
        raise
    finally:
        for fd in originals.values():
            os.close(fd)
        os.close(parent)


def install():
    clock()
    require(Path.cwd() == RUN == physical(RUN) and physical(HERE / "private").is_dir(), "CWD")
    pins = physical(HERE / "review-pins.json").read_bytes()
    decision = physical(HERE / "approval.txt").read_bytes().splitlines()
    require(decision[:2] == [b"VERDICT: PASS", sha(pins).encode()], "NO_REVIEW")
    for n, digest in json.loads(pins).items():
        require(not Path(n).is_absolute() and ".." not in Path(n).parts
                and sha(physical(HERE / n).read_bytes()) == digest, "REVIEW_DRIFT")
    require(physical(TARGET) == TARGET, "TARGET")
    src = source_files()
    with (HERE / "private/seal.journal").open("x") as log:
        def mark(n):
            print(clock(), n, file=log, flush=True)
            os.fsync(log.fileno())
        mark("BEGIN")
        result = seal(TARGET, src, mark)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    require(sys.argv[1:] == ["install"], "EXPLICIT_MODE_REQUIRED")
    install()
