"""Read the sealed host observation for the two isolated 18874 scheduler owners."""
from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

NATIVE = "com.lexi.v4core.r21-plan-admitted"
SHARED = "com.lexi.v4.scheduler"
SCHEMA = "v4.18874.scheduler_registration.v1"
PUBLIC_SAFETY = {"RESEARCH_ONLY": True, "production_allowed": False,
                 "buy_gate_updated": False, "orders_sent": False}
_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_SHA = re.compile(r"[a-f0-9]{64}")
_MAX_PROOF = 32 * 1024
_MAX_MEMBER = 8 * 1024 * 1024
_ROLES = {
    NATIVE: {"plist", "release", "addon", "entry", "base_addon", "base_entry"},
    SHARED: {"plist", "release", "entry"},
}


def trusted_member(path: Path, *, limit: int, content: bool = False):
    """Read one same-owner regular file without following symlinks."""
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("SCHEDULER_PROOF_MEMBER_PATH")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        before = os.fstat(handle.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_mode & 0o022 or not 0 < before.st_size <= limit):
            raise ValueError("SCHEDULER_PROOF_MEMBER_SCOPE")
        remaining = limit + 1
        digest = hashlib.sha256()
        chunks = [] if content else None
        while remaining and (chunk := handle.read(min(remaining, 64 * 1024))):
            remaining -= len(chunk)
            digest.update(chunk)
            if chunks is not None:
                chunks.append(chunk)
        after = os.fstat(handle.fileno())
        fields = ("st_dev", "st_ino", "st_size", "st_ctime_ns", "st_mtime_ns")
        if (limit + 1 - remaining != before.st_size
                or any(getattr(before, field) != getattr(after, field) for field in fields)):
            raise ValueError("SCHEDULER_PROOF_MEMBER_CHANGED")
    return digest.hexdigest(), None if chunks is None else b"".join(chunks)


class _ProcBSDInfo(ctypes.Structure):
    # sys/proc_info.h, PROC_PIDTBSDINFO. Keep the system layout including
    # reserved fields so the kernel writes exactly sizeof(struct proc_bsdinfo).
    _fields_ = [
        *((name, ctypes.c_uint32) for name in (
            "flags", "status", "xstatus", "pid", "ppid", "uid", "gid",
            "ruid", "rgid", "svuid", "svgid", "reserved")),
        ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32),
        *((name, ctypes.c_uint32) for name in ("nfiles", "pgid", "pjobc", "e_tdev", "e_tpgid")),
        ("nice", ctypes.c_int32), ("start_sec", ctypes.c_uint64), ("start_usec", ctypes.c_uint64),
    ]


def process_birth_us(pid: int) -> int:
    if sys.platform != "darwin" or type(pid) is not int or not 1 < pid <= (1 << 31) - 1:
        raise ValueError("SCHEDULER_PROOF_PID_INVALID")
    proc_pidinfo = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_pidinfo
    proc_pidinfo.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
    proc_pidinfo.restype = ctypes.c_int
    data = _ProcBSDInfo()
    size = ctypes.sizeof(data)
    if (proc_pidinfo(pid, 3, 0, ctypes.byref(data), size) != size or data.pid != pid or data.ppid != 1
            or data.uid != os.getuid() or data.ruid != os.getuid()
            or not data.start_sec or data.start_usec >= 1_000_000 or data.flags & 4 or data.status == 5):
        raise ValueError("SCHEDULER_PROOF_PROCESS_UNVERIFIED")
    return data.start_sec * 1_000_000 + data.start_usec


def member_scope(home: Path, label: str, role: str, path: Path) -> bool:
    if role == "plist":
        return path == home / "Library/LaunchAgents" / (label + ".plist")
    candidate_root = home / "Library/Application Support/com.lexi.v4.local/candidates"
    suffixes = {
        NATIVE: {
            "release": ("runtime_source", "release_manifest.json"),
            "addon": ("addon", "addon_manifest.json"),
            "entry": ("addon", "launch", "plan_hk_r03_addon.py"),
            "base_addon": ("addon", "addon_manifest.json"),
            "base_entry": ("addon", "launch", "plan_a_workbench_export_early.py"),
        },
        SHARED: {"release": ("startup-manifest.json",),
                 "entry": ("app", "ops", "launch_v4_macos_scheduler.sh")},
    }
    if not path.is_relative_to(candidate_root):
        return False
    parts = path.relative_to(candidate_root).parts
    return bool(parts and parts[1:] == suffixes[label][role])


class SchedulerRegistration:
    """Report VERIFIED only while the attested launchd jobs are the same processes."""

    def __init__(self, reference, *, home=None):
        self.home = Path.home() if home is None else home
        self._proof = None
        try:
            if set(reference) != {"path", "sha256"} or not _SHA.fullmatch(reference["sha256"]):
                return
            path = Path(reference["path"])
            root = self.home / "Library/Application Support/com.lexi.v4.local/candidates"
            if not path.is_relative_to(root) or path.name != "scheduler-registration.json":
                return
            sha, raw = trusted_member(path, limit=_MAX_PROOF, content=True)
            if sha != reference["sha256"]:
                return
            proof = json.loads(raw)
            if self._valid(proof):
                self._proof = proof
        except (OSError, ValueError, TypeError, KeyError):
            return

    def _valid(self, proof):
        if (not isinstance(proof, dict) or proof.get("schema") != SCHEMA
                or type(proof.get("uid")) is not int or proof["uid"] != os.getuid()
                or any(proof.get(key) is not value for key, value in PUBLIC_SAFETY.items())):
            return False
        observed_at = datetime.fromisoformat(proof["verified_at"])
        if observed_at.tzinfo is None or observed_at > datetime.now(timezone.utc):
            return False
        jobs = proof["jobs"]
        if (not isinstance(jobs, list) or len(jobs) != 2
                or {job["label"] for job in jobs} != {NATIVE, SHARED}
                or jobs[0]["pid"] == jobs[1]["pid"]):
            return False
        for job in jobs:
            label = job["label"]
            windows = job["windows"]
            if (type(job["pid"]) is not int or not 1 < job["pid"] <= (1 << 31) - 1
                    or type(job["process_birth_us"]) is not int or job["process_birth_us"] <= 0
                    or not _SHA.fullmatch(job["launchctl_report_sha256"])
                    or not isinstance(windows, list) or any(not _TIME.fullmatch(w) for w in windows)
                    or len(windows) > 1440 or windows != sorted(set(windows))
                    or (label == NATIVE and (not windows or job["schedule_mode"] != "LAUNCHD_CALENDAR"))
                    or (label == SHARED and (windows or job["schedule_mode"] != "PERSISTENT_MINUTE"))):
                return False
            if set(job["files"]) != _ROLES[label]:
                return False
            for role, ref in job["files"].items():
                if (set(ref) != {"path", "sha256"} or not _SHA.fullmatch(ref["sha256"])
                        or not member_scope(self.home, label, role, Path(ref["path"]))):
                    return False
        return True

    def read(self):
        proof = self._proof
        if proof is None:
            return None
        result = []
        try:
            for job in proof["jobs"]:
                pid, refs = job["pid"], job["files"]
                before = process_birth_us(pid)
                if before != job["process_birth_us"]:
                    return None
                for ref in refs.values():
                    if trusted_member(Path(ref["path"]), limit=_MAX_MEMBER)[0] != ref["sha256"]:
                        return None
                if process_birth_us(pid) != before:
                    return None
                result.append({
                    "label": job["label"], "pid": pid, "process_status": "RUNNING",
                    "started_at": datetime.fromtimestamp(before / 1_000_000, timezone.utc).isoformat(),
                    "schedule_mode": job["schedule_mode"], "windows": job["windows"],
                    "window_count": len(job["windows"]), "plist_sha256": refs["plist"]["sha256"],
                    "release_manifest_sha256": refs["release"]["sha256"],
                    **({"addon_manifest_sha256": refs["addon"]["sha256"]} if "addon" in refs else {}),
                })
        except (OSError, ValueError):
            return None
        return {"status": "VERIFIED", "jobs": result, "verified_at": proof["verified_at"],
                "window_count": sum(job["window_count"] for job in result), "schema_version": SCHEMA,
                "verification_scope": "LAUNCHD_REGISTRATION_AND_UNCHANGED_PROCESS"}
