"""Non-blocking 18874 maintenance lock. No Web lifecycle operations."""
import contextlib
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
from zoneinfo import ZoneInfo

BASE = Path.home() / "Library/Application Support/com.lexi.v4.local"
LOCKS = BASE / "state/locks"
BJT = ZoneInfo("Asia/Shanghai")
WRITER = "repo_18874_single_writer.lock"


def check(now=None):
    now = (now or dt.datetime.now(BJT)).astimezone(BJT)
    if now.weekday() < 5 and 800 <= now.hour * 100 + now.minute <= 1615:
        raise PermissionError("TRADING_FREEZE")
    gate = LOCKS / "FREEZE_GATE.json"
    if os.path.lexists(gate):
        if gate.resolve() != gate or not gate.is_file() or gate.stat().st_size > 4096:
            raise PermissionError("UNSAFE_FREEZE_GATE")
        value = json.loads(gate.read_bytes())
        if value != {"enabled": False} or value["enabled"] is not False:
            raise PermissionError("FREEZE_GATE")


def same(fd, path):
    a, b = os.fstat(fd), path.lstat()
    if (not os.path.samestat(a, b) or a.st_uid != os.getuid() or a.st_mode & 0o022
            or (not stat.S_ISDIR(a.st_mode) and
                (not stat.S_ISREG(a.st_mode) or a.st_nlink != 1))):
        raise PermissionError("LOCK_IDENTITY_CHANGED")


@contextlib.contextmanager
def exclusive(name=WRITER):
    if LOCKS.resolve() != LOCKS:
        raise PermissionError("LOCK_DIRECTORY_DRIFT")
    LOCKS.mkdir(mode=0o700, exist_ok=True)
    with contextlib.ExitStack() as stack:
        # A second anchor keeps an unlinked/recreated lock from splitting ownership.
        directory = os.open(LOCKS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, directory)
        same(directory, LOCKS)
        if name == WRITER:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=directory)
        stack.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        same(fd, LOCKS / name)
        try:
            yield fd
        finally:
            same(fd, LOCKS / name)
            same(directory, LOCKS)


def seal(repo):
    core = repo / "r16_v4_core"
    manifest = repo.parent / "release_manifest_live_18874.json"
    if core.resolve() != core or not core.is_dir() or not manifest.is_file():
        raise PermissionError("SEAL_TARGET_INVALID")
    for path in (manifest, core, *core.rglob("*")):
        info = path.lstat()
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
            raise PermissionError("SEAL_LINK_OR_SPECIAL_FILE")
        if info.st_mode & 0o222:
            path.chmod(stat.S_IMODE(info.st_mode) & ~0o222, follow_symlinks=False)


@contextlib.contextmanager
def transaction(repo):
    with exclusive() as fd:
        check()
        try:
            yield fd
        finally:
            seal(repo)


if __name__ == "__main__":
    if sys.argv[1:2] == ["scheduler"]:
        with exclusive("scheduler_singleton.lock") as handle:
            os.set_inheritable(handle, True)
            os.execv(sys.executable, [sys.executable, *sys.argv[2:]])
    elif sys.argv[1:] == ["hook"]:
        with exclusive():
            check()
    else:
        raise SystemExit("expected hook or scheduler")
