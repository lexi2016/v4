"""Run and persist the isolated browser gate without taking the workflow writer lock."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import signal
import subprocess

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, ZONE
from v4_core.runner.state import publish_json

SCHEMA = "v4.preopen_board_gate.v1"
STATUSES = {"PASS", "PASS_WITH_STAGE7_GAP", "BLOCKED"}
_SANDBOX = (
    '(version 1)(allow default)(deny network*)'
    '(allow network-outbound (remote tcp "localhost:18874"))'
    '(allow network-bind network-inbound (local unix-socket (path-regex #"/SingletonSocket$")))'
)
_LIMIT = 16 * 1024


def read_gate(logs: Path, day: str, *, release_seal: str | None = None, commit: str | None = None) -> dict:
    day = trade_date(day)
    path = logs / "preopen_board_gate" / f"{day}.json"
    empty = {"schema": SCHEMA, "observation_date": day, "status": "NOT_RUN", **SAFE}
    try:
        if path.resolve() != path or path.stat().st_size > _LIMIT:
            return empty
        record = json.loads(path.read_bytes())
        if (record.get("schema") == SCHEMA and record.get("observation_date") == day
                and record.get("status") in STATUSES):
            if ((release_seal is not None and release_seal != record.get("release_manifest_sha256"))
                    or (commit is not None and commit != record.get("commit"))):
                return {**empty, "reason": "PREOPEN_GATE_RECEIPT_RELEASE_CHANGED"}
            return record
    except (OSError, ValueError, AttributeError):
        pass
    return empty


def _chrome(day: str, config: dict, protected_roots: tuple[str, ...]) -> dict:
    node, playwright = (Path(config[key]) for key in ("node", "playwright"))
    if not all(path.is_absolute() and path.resolve() == path and path.is_file() for path in (node, playwright)):
        raise ValueError("INVALID_BROWSER_TOOL_PATH")
    restrictions = "(deny file-read* file-write* " + " ".join(
        f"(subpath {json.dumps(str(Path(path)), ensure_ascii=False)})" for path in protected_roots
    ) + ")" if protected_roots else ""
    script = Path(__file__).with_name("preopen_board_gate.cjs")
    child = subprocess.Popen(
        ("/usr/bin/sandbox-exec", "-p", _SANDBOX + restrictions, str(node), str(script), day, str(playwright)),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
        env={key: value for key, value in os.environ.items() if key in {"HOME", "PATH", "TMPDIR", "LANG", "TZ"}},
    )
    try:
        stdout, _ = child.communicate(timeout=35)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.communicate()
        raise
    if child.returncode or len(stdout) > _LIMIT:
        raise ValueError("INVALID_BROWSER_GATE_OUTPUT")
    return json.loads(stdout)


def run_gate(logs: Path, day: str, config: dict, *, release_seal: str, commit: str,
             protected_roots=(), execute=_chrome, origin="NATURAL_OBSERVER") -> dict:
    day = trade_date(day)
    try:
        result = execute(day, config, tuple(protected_roots))
        if (result.get("observation_date") != day or result.get("status") not in STATUSES
                or result.get("status") != "BLOCKED" and set(result.get("checks", {})) !=
                {"d35c", "perfect_group", "stage7"}):
            raise ValueError("INVALID_BROWSER_GATE_RESULT")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired) as error:
        result = {"status": "BLOCKED", "reason": f"PREOPEN_GATE_{type(error).__name__.upper()}"}
    record = {
        **result, "schema": SCHEMA, "observation_date": day, "origin": origin,
        "verified_at": datetime.now(ZONE).isoformat(), "commit": commit, "release_manifest_sha256": release_seal,
        **SAFE,
    }
    target = logs / "preopen_board_gate" / f"{day}.json"
    if target.resolve() != target:
        raise ValueError("PREOPEN_GATE_RECEIPT_PATH_UNBOUND")
    publish_json(target, record)
    return record
