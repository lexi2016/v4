"""Exact ZSXQ client containment contract for an operator-supplied local broker."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import stat

from v4_core.runner.zsxq_owner_export import GROUPS, KNOWN_BINARY_SHA256


MCP_HOST = "mcp.zsxq.com"
MCP_AUTHORITY = f"{MCP_HOST}:443"
READ_ONLY_METHOD = "group +topics"
SANDBOX = Path("/usr/bin/sandbox-exec")
_CLI_MEMBER = ("@zsxq", "cli-darwin-arm64", "bin", "zsxq-cli")
_HEADER_LIMIT = 4096
_HEADER_NAME = re.compile(r"[a-zA-Z0-9-]+")


def _local_path(path: Path) -> Path:
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("ZSXQ_BROKER_PATH_UNBOUND")
    return path


def _quoted(value: Path) -> str:
    return json.dumps(str(_local_path(value)), ensure_ascii=False)


def confined_profile(executable: Path, scratch: Path, broker_port: int, *, user_home: Path,
                     protected_roots: tuple[Path, ...], legacy_files: tuple[Path, ...]) -> str:
    """Constrain execution and allow only outbound localhost on the broker port."""
    if type(broker_port) is not int or not 49152 <= broker_port <= 65535:
        raise ValueError("ZSXQ_BROKER_PORT_UNBOUND")
    scratch = _local_path(scratch)
    if (not scratch.is_dir() or scratch.stat().st_uid != os.getuid()
            or scratch.stat().st_mode & 0o077
            or user_home.is_relative_to(scratch)
            or any(scratch.is_relative_to(root) or root.is_relative_to(scratch) for root in protected_roots)
            or any(executable.is_relative_to(root) for root in protected_roots)
            or any(path.is_relative_to(scratch) for path in legacy_files)
            or executable in legacy_files):
        raise ValueError("ZSXQ_BROKER_SCRATCH_OR_EXECUTABLE_UNBOUND")
    exe, private = _quoted(executable), _quoted(scratch)
    scopes = " ".join([*(f"(subpath {_quoted(path)})" for path in protected_roots),
                       *(f"(literal {_quoted(path)})" for path in legacy_files)])
    # Seatbelt accepts a loopback port. The fixed proxy URL below chooses IPv4.
    return (
        f'(version 1)(allow default)(deny network*)(deny process-exec)(deny mach-lookup)'
        f'(deny file-read* file-write*)'
        f'(allow network-outbound (remote ip "localhost:{broker_port}"))'
        f'(allow file-read* (literal "/") (subpath "/System/Library") (subpath "/usr/lib")'
        f' (subpath "/usr/share/zoneinfo") (literal "/dev/null") (literal "/dev/urandom"))'
        f'(deny file-read* (subpath {_quoted(user_home)}) (subpath "/Library/Keychains") {scopes})'
        f'(allow file-read* (literal {exe}) (subpath {private}))(allow file-write* (subpath {private}))'
        f'(allow process-exec (literal {exe}))'
    )


@dataclass(frozen=True)
class TopicProcessContract:
    argv: tuple[str, ...]
    environment: tuple[tuple[str, str], ...]
    executable_sha256: str
    sandbox_sha256: str
    profile_sha256: str
    broker_authority: str


def prepare_topic_process(executable: Path, group_id: str, scratch: Path, broker_port: int, *,
                          user_home: Path, protected_roots: tuple[Path, ...],
                          legacy_files: tuple[Path, ...]) -> TopicProcessContract:
    """Validate a contract without spawning or supplying any credential capability."""
    executable = _local_path(executable)
    if not protected_roots or len(set(legacy_files)) != 41 or len(legacy_files) != 41:
        raise ValueError("ZSXQ_BROKER_PROTECTED_SCOPE_UNBOUND")
    if group_id not in GROUPS or executable.parts[-4:] != _CLI_MEMBER:
        raise ValueError("ZSXQ_BROKER_TOPIC_SCOPE_UNBOUND")
    info = executable.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022)
            or not os.access(executable, os.X_OK)):
        raise ValueError("ZSXQ_BROKER_EXECUTABLE_UNTRUSTED")
    with executable.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    if digest != KNOWN_BINARY_SHA256:
        raise ValueError("ZSXQ_BROKER_EXECUTABLE_SHA_MISMATCH")
    profile = confined_profile(executable, scratch, broker_port, user_home=user_home,
                               protected_roots=protected_roots, legacy_files=legacy_files)
    argv = (str(SANDBOX), "-p", profile, str(executable), "group", "+topics",
            "--group-id", group_id, "--limit", "30", "--json")
    environment = (("HOME", str(scratch)), ("TMPDIR", str(scratch)), ("PATH", "/usr/bin:/bin"),
                   ("HTTPS_PROXY", f"http://127.0.0.1:{broker_port}"), ("NO_PROXY", ""))
    with SANDBOX.open("rb") as stream:
        sandbox_sha = file_digest(stream, "sha256").hexdigest()
    return TopicProcessContract(argv, environment, digest, sandbox_sha, sha256(profile.encode()).hexdigest(), MCP_AUTHORITY)


def connect_authority(request: bytes) -> tuple[str, int]:
    """Accept one CONNECT for the fixed provider without proxy authorization."""
    if len(request) > _HEADER_LIMIT or not request.endswith(b"\r\n\r\n"):
        raise ValueError("ZSXQ_BROKER_CONNECT_FRAME_INVALID")
    try:
        first, *headers = request[:-4].decode("ascii").split("\r\n")
    except UnicodeError as error:
        raise ValueError("ZSXQ_BROKER_CONNECT_FRAME_INVALID") from error
    if first != f"CONNECT {MCP_AUTHORITY} HTTP/1.1":
        raise ValueError("ZSXQ_BROKER_CONNECT_DESTINATION_DENIED")
    parsed = {}
    for header in headers:
        name, colon, value = header.partition(":")
        key = name.lower()
        if (not colon or not _HEADER_NAME.fullmatch(name) or key in parsed
                or key not in {"host", "user-agent", "proxy-connection"}
                or any(not 32 <= ord(char) < 127 for char in value)):
            raise ValueError("ZSXQ_BROKER_CONNECT_HEADER_DENIED")
        parsed[key] = value.strip()
    if parsed.get("host") != MCP_AUTHORITY:
        raise ValueError("ZSXQ_BROKER_CONNECT_DESTINATION_DENIED")
    return MCP_HOST, 443


def provider_boundary(*, injected: bool = False, attempted: int = 0, completed: int = 0) -> dict:
    """Describe only events this caller can observe. TLS and native descendants are opaque."""
    return {
        "scope": "INJECTED_ADAPTER_OUTPUT" if injected else "PROVIDER_NOT_ADMITTED",
        "configured_method": READ_ONLY_METHOD,
        "configured_authority": MCP_AUTHORITY,
        "adapter_attempts": attempted,
        "adapter_completions": completed,
        "native_descendant_events": {"status": "CANNOT_CONFIRM", "process_exec": None,
                                     "socket_connect": None, "http_methods": None, "futu_history_calls": None},
        "capability_gaps": ["OAUTH_KEYCHAIN_EXACT_METHOD_CAPABILITY_UNBOUND",
                            "TLS_METHOD_AND_NATIVE_DESCENDANT_OBSERVATION_UNBOUND"],
    }
