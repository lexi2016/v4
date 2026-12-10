"""Wait for the exact natural Stage Center close-stage process and retain its OS exit."""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from uuid import uuid4
from zoneinfo import ZoneInfo


NODE = "STAGE_1445_1500"
LABEL = "com.lexi.stage-center.scheduler"
ZONE = ZoneInfo("Asia/Shanghai")
SAFE = {"RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
        "orders_sent": False, "production_switch": "NO_GO"}
_SHA = re.compile(r"[0-9a-f]{64}")


def _file(path, expected, limit):
    info = path.lstat()
    if (not isinstance(expected, str) or not _SHA.fullmatch(expected)
            or path.resolve() != path or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid() or info.st_mode & 0o022 or not 0 < info.st_size <= limit):
        raise ValueError("STAGE7_SLOT_ENTRY_UNBOUND")
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) != info.st_size or sha256(raw).hexdigest() != expected:
        raise ValueError("STAGE7_SLOT_ENTRY_DIGEST_CHANGED")
    return raw


def stage_binding(entry, env):
    _file(entry, env["V4_STAGE7_OS_SUPERVISOR_SHA256"], 128 * 1024)
    app = Path(env["V4_APP_ROOT"])
    manifest_path = Path(env["V4_RELEASE_MANIFEST_PATH"])
    manifest_sha = env["V4_RELEASE_MANIFEST_SHA256"]
    if not app.is_absolute() or app.resolve() != app or manifest_path != app.parent / "startup-manifest.json":
        raise ValueError("STAGE7_SLOT_RELEASE_PATH_UNBOUND")
    manifest = json.loads(_file(manifest_path, manifest_sha, 4 * 1024 * 1024))
    if (manifest.get("app_root") != str(app) or manifest.get("release_id") != env["V4_RELEASE_ID"]
            or any(manifest.get(key) is not SAFE[key] for key in
                ("RESEARCH_ONLY", "production_allowed", "buy_gate_updated", "orders_sent"))):
        raise ValueError("STAGE7_SLOT_RELEASE_IDENTITY_UNBOUND")
    entries = manifest["application_inventory"]["entries"]
    indexed = {item["path"]: item["sha256"] for item in entries}
    runner, config = "ops/run_stage_center_nodes.py", "stage_center_tick_config.json"
    _file(app / runner, indexed[runner], 2 * 1024 * 1024)
    validated_config = json.loads(_file(app / config, indexed[config], 2 * 1024 * 1024))
    receipt_root = Path(validated_config["receipt_root"])
    if not receipt_root.is_absolute() or receipt_root.resolve() != receipt_root or not receipt_root.is_dir():
        raise ValueError("STAGE7_SLOT_RECEIPT_ROOT_UNBOUND")
    command = [sys.executable, "-B", str(app / runner), "--config", str(app / config)]
    return command, receipt_root


def _stage7_window(now):
    start = now.astimezone(ZONE).replace(hour=15, minute=0, second=0, microsecond=0)
    return start <= now < start + timedelta(minutes=1)


def wait_stage7(command, *, env, cwd, started):
    with subprocess.Popen([*command, "--node", NODE], env=env, cwd=cwd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, encoding="utf-8") as child:
        stdout, stderr = child.communicate()
        code = child.returncode
    day = started.astimezone(ZONE).strftime("%Y%m%d")
    try:
        result = json.loads(stdout)
    except (TypeError, ValueError):
        result = {}
    if not isinstance(result, dict):
        result = {}
    nodes = result.get("nodes")
    node = nodes[0] if isinstance(nodes, list) and len(nodes) == 1 and isinstance(nodes[0], dict) else {}
    try:
        evaluated = datetime.fromisoformat(result["evaluated_at"])
        valid_eval = evaluated.utcoffset() is not None and started <= evaluated and _stage7_window(evaluated)
    except (KeyError, TypeError, ValueError):
        valid_eval = False
    bound = (valid_eval and result.get("trade_date") == day and node.get("node_id") == NODE
             and node.get("dispatch_mode") == "NATURAL"
             and all(result.get(key) is SAFE[key] for key in ("production_allowed", "buy_gate_updated", "orders_sent")))
    return {"schema": "stage_center.stage7_slot_process_receipt.v1", "trade_date": day, "stage_id": NODE,
            "started_at": started.isoformat(), "finished_at": datetime.now(ZONE).isoformat(),
            "scope": "STAGE_CENTER_NATURAL_CLOSE_NODE" if bound else "STAGE_CENTER_CHILD_OUTPUT_UNBOUND",
            "origin": "NATURAL", "slot_os_exit_code": code if bound else None,
            "stage_owner_process_exit_code": code, "stage_owner_process_pid": child.pid,
            "supervisor_pid": os.getpid(), "stage_owner_result_status": result.get("status"),
            "futu_sdk_process_exit_code": None, "futu_sdk_exit_scope": "SEPARATE_NATIVE_FUTU_OWNER",
            "stage_owner_stdout_sha256": sha256(stdout.encode()).hexdigest(),
            "stage_owner_stderr_sha256": sha256(stderr.encode()).hexdigest(), **SAFE}, stdout, stderr


def _publish(receipt_root, receipt):
    from infrastructure.owned_io import SafeRoot

    encoded = (json.dumps(receipt, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode()
    relative = f"slot_os_receipts/{receipt['trade_date']}/{NODE}/{uuid4().hex}.json"
    SafeRoot(receipt_root).write_bytes(relative, encoded, require_absent=True)
    return receipt_root / relative, sha256(encoded).hexdigest()


def main():
    if sys.argv[1:] not in ([], ["--inspect"]):
        return 2
    entry = Path(__file__).absolute()
    env = dict(os.environ)
    command, receipt_root = stage_binding(entry, env)
    if sys.argv[1:] == ["--inspect"]:
        print(json.dumps({"status": "SEALED_STAGE7_SUPERVISOR", "stage_id": NODE,
                          "stage_manifest_sha256": env["V4_RELEASE_MANIFEST_SHA256"], **SAFE}, sort_keys=True))
        return 0
    now = datetime.now(ZONE)
    natural_supervisor = os.getppid() == 1 and env.get("XPC_SERVICE_NAME") == LABEL
    if not natural_supervisor or not _stage7_window(now):
        os.execv(sys.executable, command)
    receipt, stdout, stderr = wait_stage7(command, env=env, cwd=env["V4_APP_ROOT"], started=now)
    sys.stdout.write(stdout)
    sys.stderr.write(stderr)
    receipt["stage_release_manifest_sha256"] = env["V4_RELEASE_MANIFEST_SHA256"]
    sys.path.insert(0, env["V4_APP_ROOT"])
    path, digest = _publish(receipt_root, receipt)
    print(json.dumps({"path": str(path), "sha256": digest, **receipt}, sort_keys=True), file=sys.stderr)
    code = receipt["stage_owner_process_exit_code"]
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main())
