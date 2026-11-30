"""Filesystem fence for local native capture and collector-drop admission."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat

from v4_core.config import V4Config
from v4_core.contracts.publication import trade_date

MARKER_NAME = ".v4-native-capture-scope.json"
MARKER_SCHEMA = "v4.native_capture_scope.v1"
PURPOSE = "ISOLATED_NATIVE_CAPTURE"


def _trusted_workspace() -> Path:
    checkout = Path(__file__).resolve().parents[2]
    expected_parents = {"r16_v4_core": "source", "runtime_source": "rollout"}
    task = checkout.parent.parent
    authority = Path.home() / ".codex" / "isolated-runs"
    if (expected_parents.get(checkout.name) != checkout.parent.name
            or not task.is_relative_to(authority) or task == authority
            or authority.resolve() != authority):
        raise ValueError("CAPTURE_TRUSTED_ISOLATED_WORKSPACE_REQUIRED")
    return task


def _path_kind(path: Path, *, directory: bool, required: bool = False) -> None:
    if path.resolve() != path:
        raise ValueError("CAPTURE_SCOPE_PATH_ESCAPES")
    try:
        info = path.lstat()
    except FileNotFoundError:
        if required:
            raise ValueError("CAPTURE_SCOPE_PATH_UNAVAILABLE") from None
        return
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("CAPTURE_SCOPE_PATH_UNTRUSTED")


def _check_marker(home: Path, workspace: Path) -> None:
    path = home / MARKER_NAME
    _path_kind(path, directory=False, required=True)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise ValueError("CAPTURE_SCOPE_MARKER_UNTRUSTED")
        raw = handle.read(4097)
    if len(raw) > 4096:
        raise ValueError("CAPTURE_SCOPE_MARKER_INVALID")
    marker = json.loads(raw)
    expected = {"schema": MARKER_SCHEMA, "workspace": str(workspace), "home": str(home),
                "purpose": PURPOSE, "production_allowed": False}
    if not isinstance(marker, dict) or marker != expected or marker["production_allowed"] is not False:
        raise ValueError("CAPTURE_SCOPE_MARKER_INVALID")


def require_capture_home(value: str | Path, day: str, *, roles: frozenset[str] = frozenset()) -> Path:
    day = trade_date(day)
    workspace = _trusted_workspace()
    home = Path(value).expanduser().absolute()
    if home.parent != workspace or home.name in {"source", "rollout"}:
        raise ValueError("CAPTURE_HOME_OUTSIDE_TRUSTED_WORKSPACE")
    _path_kind(workspace, directory=True, required=True)
    _path_kind(home, directory=True, required=True)
    _check_marker(home, workspace)
    data, logs = home / "data", home / "logs"
    incoming = data / "native_inputs"
    day_input = incoming / day
    inbox = day_input / "inbox"
    publications = data / "publications"
    day_publications = publications / day
    paths = [data, logs, logs / "writer_assertions", incoming, day_input, day_input / "staged",
             inbox, inbox / "payloads", publications, day_publications]
    for role in roles:
        kind, slot = role.split("/")
        paths.extend((day_publications / kind, day_publications / kind / slot))
    for path in paths:
        _path_kind(path, directory=True)
    files = [day_input / "manifest.json", day_input / ".r16-writer.lock", inbox / ".r16-writer.lock"]
    for role in roles:
        kind, slot = role.split("/")
        files.append(day_publications / kind / slot / ".r16-writer.lock")
    for path in files:
        _path_kind(path, directory=False)
        if path.exists() and path.stat().st_nlink != 1:
            raise ValueError("CAPTURE_SCOPE_PATH_UNTRUSTED")
    return home


def require_capture_config(cfg: V4Config, day: str, *, roles: frozenset[str]) -> None:
    if not cfg.native_workflows or cfg.api_port != 18874:
        raise ValueError("CAPTURE_REQUIRES_ISOLATED_18874")
    home = require_capture_home(cfg.base_dir, day, roles=roles)
    if cfg.data_dir != home / "data" or cfg.logs_dir != home / "logs":
        raise ValueError("CAPTURE_CONFIG_ESCAPES_HOME")
