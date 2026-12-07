"""Observe only the two launchd jobs from the operator shell and emit evidence.

This entry point only writes to stdout. The 18874 web process does not invoke
it or launch subprocesses to read scheduler state.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys

from v4_core.read_models.scheduler_registration import (
    NATIVE, PUBLIC_SAFETY, SCHEMA, SHARED, member_scope, process_birth_us, trusted_member,
)

_KEYS = {
    NATIVE: ("V4_RELEASE_MANIFEST_SHA256", "V4_CANDIDATE_COMMIT_SHA",
             "V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT", "V4_R03_HK_MANIFEST_SHA256",
             "V4_R03_HK_ENTRY_SHA256", "V4_R03_PREVIOUS_A_ADDON_ENTRY",
             "V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256", "V4_A_WORKBENCH_EXPORT_ADDON_SHA256"),
    SHARED: ("V4_RELEASE_MANIFEST_PATH", "V4_RELEASE_MANIFEST_SHA256", "V4_DAEMON_MODE"),
}
_MAX_FILE = 8 * 1024 * 1024


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _one(text, pattern):
    values = re.findall(pattern, text, re.M)
    _require(len(values) == 1, "LAUNCHD_OBSERVATION_UNBOUND")
    return values[0]


def _windows(text, plist):
    expected = plist.get("StartCalendarInterval", [])
    fields = re.findall(
        r"stream = com\.apple\.launchd\.calendarinterval\n\s*monitor = [^\n]+\n"
        r"\s*descriptor = \{\n([^}]+)\}", text)
    _require(len(fields) == text.count("stream = com.apple.launchd.calendarinterval") == len(expected),
             "LAUNCHD_CALENDAR_COUNT_MISMATCH")
    seen = []
    for raw in fields:
        pairs = re.findall(r'^\s*"([A-Za-z]+)" => (\d+)$', raw, re.M)
        _require(len(raw.strip().splitlines()) == len(pairs) == 2
                 and {key for key, _ in pairs} == {"Hour", "Minute"}, "LAUNCHD_CALENDAR_NOT_DAILY")
        seen.append(dict((name, int(value)) for name, value in pairs))
    clock = lambda item: (item["Hour"], item["Minute"])
    _require(sorted(seen, key=clock) == sorted(expected, key=clock)
             and len({clock(item) for item in seen}) == len(seen)
             and all(0 <= hour < 24 and 0 <= minute < 60 for hour, minute in map(clock, seen)),
             "LAUNCHD_CALENDAR_MISMATCH")
    return [f"{hour:02d}:{minute:02d}" for hour, minute in sorted(map(clock, seen))]


def _job(label, home):
    plist_path = home / "Library/LaunchAgents" / (label + ".plist")
    plist_hash, raw = trusted_member(plist_path, limit=_MAX_FILE, content=True)
    plist = plistlib.loads(raw)
    argv = plist["ProgramArguments"]
    env = plist["EnvironmentVariables"]
    domain = f"gui/{os.getuid()}/{label}"
    report = subprocess.check_output(("/bin/launchctl", "print", domain), timeout=5, text=True)
    _require(report.startswith(f"{domain} = {{\n") and plist["Label"] == label
             and _one(report, r"^\tpath = (.+)$") == str(plist_path)
             and _one(report, r"^\tstate = (.+)$") == "running"
             and _one(report, r"^\ttype = (.+)$") == "LaunchAgent"
             and _one(report, r"^\tprogram = (.+)$") == argv[0], "LAUNCHD_OWNER_UNBOUND")
    pid = int(_one(report, r"^\tpid = ([1-9][0-9]*)$"))
    birth = process_birth_us(pid)
    arguments = _one(report, r"^\targuments = \{\n((?:\t\t[^\n]*\n)+)\t\}$")
    _require([line.removeprefix("\t\t") for line in arguments.splitlines()] == argv, "LAUNCHD_ARGUMENTS_MISMATCH")
    environment = _one(report, r"^\tenvironment = \{\n((?:\t\t[^\n]*\n)+)\t\}$")
    _require(all(_one(environment, rf"^\t\t{key} => (.*)$") == env[key] for key in _KEYS[label]),
             "LAUNCHD_RELEASE_ENVIRONMENT_MISMATCH")
    windows = _windows(report, plist)
    files = {"plist": {"path": str(plist_path), "sha256": plist_hash}}

    def member(role, point, expected=None):
        _require(member_scope(home, label, role, point), "LAUNCHD_PACKAGE_SCOPE_UNBOUND")
        digest, raw = trusted_member(point, limit=_MAX_FILE, content=role in {"release", "addon"})
        _require(expected is None or digest == expected, "LAUNCHD_PACKAGE_SHA_MISMATCH")
        files[role] = {"path": str(point), "sha256": digest}
        return json.loads(raw) if raw is not None else None

    release_sha = env["V4_RELEASE_MANIFEST_SHA256"]
    if label == NATIVE:
        _require(windows and argv[1] == "-IBS" and argv[3:] == ["--native-plan", "--owner-mode", "natural", "daemon"],
                 "LAUNCHD_NATIVE_ENTRY_UNBOUND")
        entry = Path(argv[2])
        root = Path(env["V4_A_WORKBENCH_EXPORT_ORIGINAL_ROOT"])
        previous_entry = Path(env["V4_R03_PREVIOUS_A_ADDON_ENTRY"])
        release = member("release", root / "release_manifest.json", release_sha)
        addon = member("addon", entry.parents[1] / "addon_manifest.json", env["V4_R03_HK_MANIFEST_SHA256"])
        member("entry", entry, env["V4_R03_HK_ENTRY_SHA256"])
        member("base_addon", previous_entry.parents[1] / "addon_manifest.json",
               env["V4_A_WORKBENCH_EARLY_ADDON_MANIFEST_SHA256"])
        member("base_entry", previous_entry, env["V4_A_WORKBENCH_EXPORT_ADDON_SHA256"])
        _require(release["candidate_commit_sha"] == env["V4_CANDIDATE_COMMIT_SHA"]
                 and release["production_switch"] == "NO_GO"
                 and addon["original_release_sha256"] == release_sha
                 and addon["previous_addon_manifest_sha256"] == files["base_addon"]["sha256"]
                 and addon["previous_addon_entry_sha256"] == files["base_entry"]["sha256"],
                 "LAUNCHD_NATIVE_PACKAGE_CHAIN_UNBOUND")
        mode = "LAUNCHD_CALENDAR"
    else:
        _require(not windows and len(argv) == 2 and argv[0] == "/bin/bash"
                 and env["V4_DAEMON_MODE"] == "persistent-minute", "LAUNCHD_SHARED_ENTRY_UNBOUND")
        entry = Path(argv[1])
        root = entry.parents[2]
        _require(Path(env["V4_RELEASE_MANIFEST_PATH"]) == root / "startup-manifest.json",
                 "LAUNCHD_SHARED_ROOT_UNBOUND")
        release = member("release", root / "startup-manifest.json", release_sha)
        member("entry", entry)
        relative = entry.relative_to(Path(release["app_root"])).as_posix()
        matches = [item for item in release["app_files"] if item.get("path") == relative]
        _require(len(matches) == 1 and matches[0]["sha256"] == files["entry"]["sha256"],
                 "LAUNCHD_SHARED_ENTRY_SHA_UNBOUND")
        mode = "PERSISTENT_MINUTE"
    after = subprocess.check_output(("/bin/launchctl", "print", domain), timeout=5, text=True)
    _require(all(release.get(key) is value for key, value in PUBLIC_SAFETY.items())
             and _one(after, r"^\tpid = ([1-9][0-9]*)$") == str(pid)
             and _one(after, r"^\tstate = (.+)$") == "running"
             and process_birth_us(pid) == birth and trusted_member(plist_path, limit=_MAX_FILE)[0] == plist_hash,
             "LAUNCHD_OWNER_CHANGED")
    return {"label": label, "pid": pid, "process_birth_us": birth, "schedule_mode": mode,
            "windows": windows, "files": files,
            "launchctl_report_sha256": hashlib.sha256(report.encode()).hexdigest()}


def main():
    try:
        jobs = [_job(label, Path.home()) for label in (NATIVE, SHARED)]
        _require(all(process_birth_us(job["pid"]) == job["process_birth_us"] for job in jobs),
                 "LAUNCHD_OWNER_CHANGED")
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"scheduler registration CANNOT_CONFIRM: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"schema": SCHEMA, "uid": os.getuid(), "jobs": jobs, **PUBLIC_SAFETY,
                      "verified_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
