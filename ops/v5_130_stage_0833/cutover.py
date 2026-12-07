"""Preflight or activate only the two pinned V5-130 scheduler releases."""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

from prepare_candidate import MAIN_ID, MAIN_LABEL, MAIN_SHA, NEW_STAGE_ID, STAGE_LABEL, encode, sha, verify_inventory
from rollback import apply_rollback, atomic_restore, launchctl, state_of, unload_and_wait, verified_restore_plan


BOARD = Path.home() / "Desktop/待删除文件夹/V5_128_B1V2_20261208/b_diag/board_dryrun.py"
BOARD_SHA = "fb9b200a3c56748c1feb18b7582aa215c3f6b5f4d14a8d8f5daeebd4dd1cb833"
GOVERNANCE = {"RESEARCH_ONLY": True, "FIT": 0, "production_allowed": False,
              "buy_gate_updated": False, "orders_sent": False}
DATA_USE = {key: False for key in ("truth_loaded", "target_day_price_loaded",
                                   "target_day_attribution_loaded", "auction_loaded")}


def registration(app: Path) -> dict:
    found = {}
    for name, collection in (("run_scheduled_slot.py", "ALL_SLOTS"),
                             ("run_v4_macos_scheduler_due.py", "CATCHUP_FIXED_SLOTS")):
        body = ast.parse((app / "ops" / name).read_text()).body
        assignments = [node.value for node in body
                       if (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                           and node.target.id == collection)
                       or (isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                           and target.id == collection for target in node.targets))]
        if len(assignments) != 1 or "0833" not in ast.literal_eval(assignments[0]):
            raise ValueError(f"missing 0833 in {collection}")
        found[collection] = True
    tasks = json.loads((app / "contracts/runtime_workloads.json").read_bytes())["workloads"]
    expected = {"zsxq_0830": ["0830", "0833"], "morning_news_0830": ["0830", "0840"]}
    for key, slots in expected.items():
        matches = [task for task in tasks if task["workload_id"] == key]
        if (len(matches) != 1 or matches[0]["enabled"] is not True or matches[0]["slots"] != slots
            or matches[0]["owner_id"] != f"v35_dispatcher.{key}"):
            raise ValueError(f"wrong registered owner or slot for {key}")
    return {**found, "workloads": expected}


def verify_manifest(package: Path, target: Path, role: str, pin: str, label: str, plist_sha: str) -> dict:
    raw = (package / "startup-manifest.json").read_bytes()
    manifest = json.loads(raw)
    plist = (package / "forward.plist").read_bytes()
    settings = plistlib.loads(plist)
    app = target / "app"
    try:
        env = settings["EnvironmentVariables"]
        required = {"V4_APP_ROOT": str(app), "V4_RELEASE_ID": target.name,
                    "V4_RELEASE_MANIFEST_PATH": str(target / "startup-manifest.json"),
                    "V4_RELEASE_MANIFEST_SHA256": pin}
        if (settings["Label"] != label or settings["WorkingDirectory"] != str(app)
            or any(env.get(key) != value for key, value in required.items())
            or sha(raw) != pin or sha(plist) != plist_sha
            or manifest["release_id"] != target.name or manifest["app_root"] != str(app)
            or manifest["role_release_candidate"]["role"] != role
            or any(manifest.get(key) is not value for key, value in GOVERNANCE.items() if key != "FIT")):
            raise ValueError(f"{role} candidate identity mismatch")
    except KeyError as error:
        raise ValueError(f"{role} candidate identity incomplete") from error
    verify_inventory(package / "app", manifest["application_inventory"])
    return settings


def recovered_pid(root: Path, backup: dict) -> tuple[int, dict]:
    first_raw = (root / "receipt/CUTOVER.json").read_bytes()
    recovery_raw = (root / "receipt/ROLLBACK_RECOVERY_VERIFIED.json").read_bytes()
    first = json.loads(first_raw)
    recovery = json.loads(recovery_raw)
    if (first["status"] != "ROLLBACK_UNVERIFIED" or recovery["status"] != "RESTORED_AND_VERIFIED"
        or recovery["attempt_initial_status"] != first["status"]
        or any(recovery.get(key) != value for key, value in GOVERNANCE.items())):
        raise ValueError("retry requires the first failure and verified recovery receipts")
    services = {item["label"]: item for item in recovery["services"]}
    if len(recovery["services"]) != 2 or set(services) != {MAIN_LABEL, STAGE_LABEL}:
        raise ValueError("incomplete original owner recovery evidence")
    for label, item in services.items():
        if any(item[key] != backup[label][key] for key in ("release_id", "app_root", "plist_sha256", "manifest_sha256")):
            raise ValueError("rollback recovery identity differs from original backup")
    restored = services[MAIN_LABEL]
    pid = restored["pid"]
    if (type(pid) is not int or pid <= 0 or pid == backup[MAIN_LABEL]["pid"]
        or restored["previous_pid"] != backup[MAIN_LABEL]["pid"]):
        raise ValueError("invalid restored PID for one retry")
    return pid, {"first_attempt_sha256": sha(first_raw), "rollback_recovery_sha256": sha(recovery_raw),
                 "restored_main_pid": pid}


def package_controls(package: Path) -> dict[str, str]:
    controls = {}
    for path in package.iterdir():
        if path.name == "app":
            continue
        children = [path] if not path.is_dir() else sorted(path.rglob("*"))
        for child in children:
            if child.is_symlink():
                raise ValueError("release control symlink")
            if child.is_file():
                controls[child.relative_to(package).as_posix()] = sha(child.read_bytes())
    return controls


def preflight(root: Path, expected_stage_sha: str | None, *, retry: bool = False) -> tuple[list[dict], dict]:
    plan = json.loads((root / "receipt/CANDIDATE.json").read_bytes())
    original = verified_restore_plan(root)
    if any(item["restore_needed"] for item in original):
        raise ValueError("original LaunchAgents must both be loaded at preflight")
    backup = json.loads((root / "receipt/BACKUP.json").read_bytes())["services"]
    for item in original:
        saved = backup[item["label"]]
        state = state_of(item["label"])
        if state is None or any(f"{key} => {value}\n" not in state for key, value in {
            "V4_RELEASE_ID": saved["release_id"], "V4_RELEASE_MANIFEST_SHA256": saved["manifest_sha256"],
            "V4_RELEASE_MANIFEST_PATH": str(Path(saved["app_root"]).parent / "startup-manifest.json"),
        }.items()):
            raise ValueError("original runtime manifest identity drift")
    found_main = state_of(MAIN_LABEL)
    pid = re.search(r"^\s*pid = (\d+)$", found_main or "", re.M)
    old_pid, retry_evidence = recovered_pid(root, backup) if retry else (backup[MAIN_LABEL]["pid"], {})
    if pid is None or int(pid[1]) != old_pid:
        raise ValueError("original or recovered Main PID changed after verification")
    stage_pin = plan["stage_manifest_sha256"]
    if expected_stage_sha is not None and expected_stage_sha != stage_pin:
        raise ValueError("Stage manifest differs from the reviewed pin")
    if sha(BOARD.read_bytes()) != BOARD_SHA:
        raise ValueError("08:40 diagnostic script drift")
    candidates = Path(backup[MAIN_LABEL]["app_root"]).parents[1]
    targets = {MAIN_LABEL: candidates / MAIN_ID, STAGE_LABEL: candidates / NEW_STAGE_ID}
    for target in targets.values():
        if target.is_symlink() or (not target.is_dir() if retry else target.exists()):
            raise ValueError("unexpected installed release state for this activation mode")
    main_dir = Path(plan["main_candidate_path"])
    stage_dir = root / "stage-candidate"
    paths = {
        MAIN_LABEL: (main_dir, "main", MAIN_SHA, plan["main_forward_sha256"]),
        STAGE_LABEL: (stage_dir, "stage", stage_pin, plan["stage_forward_sha256"]),
    }
    for item in original:
        label = item["label"]
        staged, role, pin, forward_sha = paths[label]
        target = targets[label]
        settings = verify_manifest(staged, target, role, pin, label, forward_sha)
        if retry:
            verify_manifest(target, target, role, pin, label, forward_sha)
            if package_controls(staged) != package_controls(target):
                raise ValueError(f"{role} installed package controls drifted since first attempt")
        item.update(staged=staged, role=role, target=target, manifest_sha256=pin,
                    forward_sha=forward_sha, settings=settings, original_mode=item["active"].stat().st_mode & 0o777)
    main_item, stage_item = original
    config = json.loads((stage_dir / "app/stage_center_tick_config.json").read_bytes())
    expected_binding = {"app_root": str(main_item["target"] / "app"), "release_id": MAIN_ID,
                        "manifest_sha256": MAIN_SHA,
                        "manifest_path": str(main_item["target"] / "startup-manifest.json")}
    if config["research_owner_binding"] != expected_binding or config.get("v5_130_fixture_mode"):
        raise ValueError("Stage is not pinned to the reviewed Main release")
    if stage_item["settings"]["StartCalendarInterval"] != plistlib.loads(stage_item["backup"].read_bytes())["StartCalendarInterval"]:
        raise ValueError("unexpected Stage natural schedule change")
    registration_result = registration(main_dir / "app")
    if not retry and shutil.disk_usage(candidates).free < 512 * 1024 * 1024:
        raise ValueError("insufficient candidate copy space")
    return original, {"status": "RETRY_PREFLIGHT_PASS" if retry else "PREFLIGHT_PASS", "old_main_pid": old_pid,
                      "stage_manifest_sha256": stage_pin, "main_manifest_sha256": MAIN_SHA,
                      "board_script_sha256": BOARD_SHA, "registration": registration_result,
                      "stage_owner_binding": expected_binding, **retry_evidence}


def wait_bindings(pairs: list[dict], old_main_pid: int) -> list[dict]:
    for attempt in range(15):
        reports = []
        for item in pairs:
            state = state_of(item["label"])
            app = item["target"] / "app"
            if state is None or any(f"{key} => {value}\n" not in state for key, value in {
                "V4_APP_ROOT": str(app), "V4_RELEASE_ID": item["target"].name,
                "V4_RELEASE_MANIFEST_PATH": str(item["target"] / "startup-manifest.json"),
                "V4_RELEASE_MANIFEST_SHA256": item["manifest_sha256"],
            }.items()) or f"working directory = {app}\n" not in state:
                break
            match = re.search(r"^\s*pid = (\d+)$", state, re.M)
            pid = int(match[1]) if match else None
            if item["label"] == MAIN_LABEL:
                if pid is None or pid == old_main_pid:
                    break
                process = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="],
                                         text=True, capture_output=True)
                if process.returncode or " -m ops.run_v4_macos_scheduler_daemon " not in process.stdout:
                    break
            if sha(item["active"].read_bytes()) != item["forward_sha"]:
                raise ValueError("installed LaunchAgent hash mismatch")
            reports.append({"label": item["label"], "role": item["role"], "pid": pid,
                            "release_id": item["target"].name, "manifest_sha256": item["manifest_sha256"]})
        else:
            return reports
        if attempt + 1 < 15:
            time.sleep(1)
    raise RuntimeError("new scheduler bindings were not confirmed")


def board_replay(root: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="v5-130-0840-", dir=root) as folder:
        out = Path(folder) / "isolated"
        completed = subprocess.run(
            [sys.executable, "-B", str(BOARD), "--date", "2026-12-07", "--cutoff", "08:40",
             "--stage-a-only", "--out", str(out)], cwd=BOARD.parent,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": folder},
            capture_output=True, text=True, timeout=90,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"08:40 board replay exit {completed.returncode}")
        raw = (out / "candidate_freeze_receipt.json").read_bytes()
        receipt = json.loads(raw)
        if (receipt["date"] != "2026-12-07" or receipt["cutoff_cst"] != "2026-12-07T08:40:00+08:00"
            or receipt["governance"] != GOVERNANCE or receipt["data_use"] != DATA_USE
            or sha((out / "candidate_freeze_no_outcomes.json").read_bytes()) != receipt["frozen_selection_sha256"]):
            raise ValueError("08:40 board replay evidence mismatch")
        return {"exit_code": 0, "date": receipt["date"], "cutoff": receipt["cutoff_cst"],
                "governance": receipt["governance"], "data_use": receipt["data_use"],
                "candidate_freeze_sha256": receipt["frozen_selection_sha256"], "receipt_sha256": sha(raw)}


def activate(root: Path, items: list[dict], preflight_result: dict, *, reuse: bool = False) -> dict:
    domain = f"gui/{os.getuid()}"
    if not reuse:
        for item in items:
            subprocess.run(["/bin/cp", "-cRp", item["staged"], item["target"]], check=True)
            verify_manifest(item["target"], item["target"], item["role"], item["manifest_sha256"],
                            item["label"], item["forward_sha"])
    try:
        for item in items:
            unload_and_wait(item["label"])
        for item in items:
            atomic_restore(item["target"] / "forward.plist", item["active"], mode=item["original_mode"])
        for item in reversed(items):
            launchctl("bootstrap", domain, str(item["active"]))
        bindings = wait_bindings(items, preflight_result["old_main_pid"])
        actual_registration = registration(items[0]["target"] / "app")
        board = board_replay(root)
        wait_bindings(items, preflight_result["old_main_pid"])
    except BaseException as failure:
        try:
            apply_rollback(verified_restore_plan(root))
        except BaseException as rollback_failure:
            return {"status": "ROLLBACK_UNVERIFIED", "failure": repr(failure),
                    "rollback_failure": repr(rollback_failure)}
        return {"status": "ROLLED_BACK_VERIFIED", "failure": repr(failure)}
    return {"status": "STARTUP_AND_ISOLATED_BOARD_PASS", "launch_bindings": bindings,
            "registration": actual_registration, "board_replay": board,
            "natural_0830_0833": "NOT_RUN", **GOVERNANCE}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--retry", action="store_true")
    parser.add_argument("--expected-stage-sha")
    args = parser.parse_args()
    root = args.run_dir
    if not root.is_absolute() or ((args.apply or args.retry) and not args.expected_stage_sha):
        parser.error("An absolute run directory and the reviewed Stage SHA are required for cutover")
    items, evidence = preflight(root, args.expected_stage_sha, retry=args.retry)
    if not args.apply:
        print(json.dumps(evidence, ensure_ascii=False))
        return 0
    # An exclusive receipt ensures two invocation attempts cannot overlap.
    name = "CUTOVER_RETRY.json" if args.retry else "CUTOVER.json"
    with (root / "receipt" / name).open("xb") as handle:
        handle.write(encode({**evidence, "status": "CUTOVER_STARTED"}))
        handle.flush()
        os.fsync(handle.fileno())
        try:
            result = activate(root, items, evidence, reuse=args.retry)
        except BaseException as error:
            result = {"status": "PACKAGE_INSTALL_FAILED_BEFORE_SERVICE_CHANGE", "failure": repr(error)}
        result = {**evidence, **result}
        handle.seek(0)
        handle.write(encode(result))
        handle.truncate()
        handle.flush()
        os.fsync(handle.fileno())
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "STARTUP_AND_ISOLATED_BOARD_PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
