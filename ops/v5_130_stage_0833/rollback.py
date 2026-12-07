"""Restore the exact two scheduler plists after a V5-130 cutover failure."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile
import time

from prepare_candidate import MAIN_LABEL, STAGE_LABEL, sha


def launchctl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *args], text=True, capture_output=True, check=check)


def state_of(label: str) -> str | None:
    result = launchctl("print", f"gui/{os.getuid()}/{label}", check=False)
    if result.returncode:
        if "Could not find service" in result.stderr or "could not find service" in result.stderr:
            return None
        raise RuntimeError(f"launchctl print failed for {label} (exit {result.returncode})")
    return result.stdout


def unload_and_wait(label: str) -> None:
    """launchd bootout may return before the old job and process disappear."""
    state = state_of(label)
    if state is None:
        return
    match = re.search(r"^\s*pid = (\d+)$", state, re.M)
    pid = int(match[1]) if match else None
    result = launchctl("bootout", f"gui/{os.getuid()}/{label}", check=False)
    if result.returncode and state_of(label) is not None:
        raise RuntimeError(f"unable to unload {label} (exit {result.returncode})")
    deadline = time.monotonic() + 12
    while True:
        label_gone = state_of(label) is None
        pid_gone = pid is None or subprocess.run(
            ["/bin/ps", "-p", str(pid), "-o", "pid="], capture_output=True, text=True,
        ).returncode == 1
        if label_gone and pid_gone:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"retired launchd label or PID still present: {label}, PID {pid}")
        time.sleep(0.1)


def verified_restore_plan(root: Path) -> list[dict]:
    backup = json.loads((root / "receipt/BACKUP.json").read_bytes())["services"]
    candidate = json.loads((root / "receipt/CANDIDATE.json").read_bytes())
    candidate_hash = {
        MAIN_LABEL: candidate["main_forward_sha256"],
        STAGE_LABEL: candidate["stage_forward_sha256"],
    }
    candidate_apps = {
        MAIN_LABEL: candidate["main_binding"]["app_root"],
        STAGE_LABEL: str(Path(candidate["stage_target_path"]) / "app"),
    }
    plan = []
    for label in (MAIN_LABEL, STAGE_LABEL):
        saved = backup[label]
        active_plist = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
        saved_plist = root / "backup" / active_plist.name
        raw = saved_plist.read_bytes()
        if str(active_plist) != saved["plist"] or sha(raw) != saved["plist_sha256"]:
            raise ValueError(f"{label} rollback plist drift")
        data = plistlib.loads(raw)
        if data["Label"] != label or data["WorkingDirectory"] != saved["app_root"]:
            raise ValueError(f"{label} rollback owner drift")
        backup_release = root / "backup" / saved["release_id"]
        live_manifest = Path(saved["app_root"]).parent / "startup-manifest.json"
        if any(sha(path.read_bytes()) != saved["manifest_sha256"] for path in (
            live_manifest, backup_release / "startup-manifest.json",
        )):
            raise ValueError(f"{label} original release or backup drift")
        actual_sha = sha(active_plist.read_bytes())
        if actual_sha not in {saved["plist_sha256"], candidate_hash[label]}:
            raise ValueError(f"{label} active plist does not belong to this cutover")
        state = state_of(label)
        if state is not None and all(f"working directory = {path}\n" not in state for path in (
            saved["app_root"], candidate_apps[label],
        )):
            raise ValueError(f"{label} launchd owner does not belong to this cutover")
        plan.append({"label": label, "active": active_plist,
                     "backup": saved_plist, "restore_app": saved["app_root"], "saved_sha256": saved["plist_sha256"],
                     "restore_release": saved["release_id"], "restore_manifest_sha": saved["manifest_sha256"],
                     "restore_needed": actual_sha != saved["plist_sha256"] or state is None
                                       or f"working directory = {saved['app_root']}\n" not in state})
    return plan


def atomic_restore(saved: Path, active: Path, *, mode: int | None = None) -> None:
    handle, name = tempfile.mkstemp(prefix=f".{active.name}.rollback-", dir=active.parent)
    os.close(handle)
    temporary = Path(name)
    try:
        shutil.copy2(saved, temporary)
        if mode is not None:
            temporary.chmod(mode)
        with temporary.open("rb") as copied:
            os.fsync(copied.fileno())
        os.replace(temporary, active)
    finally:
        temporary.unlink(missing_ok=True)


def apply_rollback(plan: list[dict]) -> None:
    domain = f"gui/{os.getuid()}"
    for item in plan:
        if item["restore_needed"]:
            unload_and_wait(item["label"])
    for item in plan:
        if item["restore_needed"]:
            atomic_restore(item["backup"], item["active"])
    for item in reversed(plan):
        if item["restore_needed"]:
            launchctl("bootstrap", domain, str(item["active"]))
    for attempt in range(10):
        for item in plan:
            state = state_of(item["label"])
            if (state is None or f"working directory = {item['restore_app']}\n" not in state
                or f"V4_RELEASE_ID => {item['restore_release']}\n" not in state
                or f"V4_RELEASE_MANIFEST_SHA256 => {item['restore_manifest_sha']}\n" not in state
                or sha(item["active"].read_bytes()) != item["saved_sha256"]
                or (item["label"] == MAIN_LABEL and "\n\tpid = " not in state)):
                break
        else:
            return
        if attempt + 1 < 10:
            time.sleep(1)
    raise RuntimeError("exact LaunchAgent rollback was not verified")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    plan = verified_restore_plan(args.run_dir)
    if args.apply:
        apply_rollback(plan)
    print(json.dumps({"status": "ROLLBACK_VERIFIED" if args.apply else "ROLLBACK_DRY_RUN_VERIFIED",
                      "services": [{"label": item["label"], "saved_sha256": item["saved_sha256"],
                                    "restore_needed": item["restore_needed"]} for item in plan]}))


if __name__ == "__main__":
    main()
