"""One sealed stage-snapshot process. It exits before the parent may publish."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from zoneinfo import reset_tzpath


def main() -> None:
    root, sdk, scratch = map(Path, sys.argv[1:4])
    request_sha, seal = sys.argv[4:]
    if (not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
            or any(not path.is_absolute() or path.resolve() != path for path in (root, sdk, scratch))
            or Path.cwd() != scratch):
        raise ValueError("FUTU_STAGE_WORKER_EXECUTION_UNBOUND")
    manifest = (root / "release_manifest.json").read_bytes()
    if sha256(manifest).hexdigest() != seal:
        raise ValueError("FUTU_STAGE_WORKER_RELEASE_SHA_MISMATCH")
    release = json.loads(manifest)
    worker = root / "v4_core/runner/futu_stage_worker.py"
    trusted = (worker, root / "v4_core/runner/native_capture.py", root / "v4_core/runner/native_capture_scope.py")
    if (Path(__file__) != worker or any(source.resolve() != source
            or sha256(source.read_bytes()).hexdigest() != release["files"][source.relative_to(root).as_posix()]
            for source in trusted)):
        raise ValueError("FUTU_STAGE_WORKER_EXECUTION_SHA_MISMATCH")
    reset_tzpath([str(scratch / "zoneinfo")])
    sys.path[:0] = [str(root), str(sdk)]
    from v4_core.contracts.publication import trade_date
    from v4_core.contracts.workflows import SAFE, SHA256, ZONE, timestamp
    from v4_core.runner.native_capture import (
        MEMBER_LIMIT, STAGE7_SNAPSHOT_CONNECT_TIMEOUT_SECONDS, STAGE_SNAPSHOT_A_LIMIT, _FUTU_WORKER_WIRE,
        _object, _open_futu_stage_snapshot, _pull_futu_stage_rows,
        _require_futu_stage_data_provenance, futu_stage_role, role_cutoff,
    )
    from v4_core.runner.native_capture_scope import pinned_capture_roles, pinned_futu_stage_policy
    from v4_core.runner.state import json_bytes

    home = scratch.parents[2]
    policy = pinned_futu_stage_policy(root, release, home, release.get("candidate_commit_sha", ""))
    if (sdk != home.parent / "futu-stage-sdk" or policy["sdk_root"] != str(sdk)
            or scratch.parent != home / "data" / "futu_stage_acquisition"):
        raise ValueError("FUTU_STAGE_WORKER_EXECUTION_UNBOUND")
    raw = sys.stdin.buffer.read(MEMBER_LIMIT + 1)
    if len(raw) > MEMBER_LIMIT or sha256(raw).hexdigest() != request_sha:
        raise ValueError("FUTU_STAGE_WORKER_REQUEST_UNBOUND")
    request = _object(raw)
    if (set(request) != {"schema", "role", "day", "scheduled_for", "d1_publication_id", "d1_composite_id",
                         "production_switch", "candidates", "totals"}
            or request["schema"] != _FUTU_WORKER_WIRE or request["production_switch"] != "NO_GO"
            or any(not isinstance(request[key], str) or not SHA256.fullmatch(request[key])
                   for key in ("d1_publication_id", "d1_composite_id"))):
        raise ValueError("FUTU_STAGE_WORKER_REQUEST_UNBOUND")
    day, role = trade_date(request["day"]), request["role"]
    start = timestamp(request["scheduled_for"], day)
    if (role not in policy["stage_roles_by_date"].get(day, [])
            or role not in pinned_capture_roles(root, release, home).get(day, ())
            or futu_stage_role(start) != role
            or start != role_cutoff(day, role)):
        raise ValueError("FUTU_STAGE_WORKER_SCOPE_UNBOUND")
    entitled = _require_futu_stage_data_provenance(day, role, policy)
    candidates, totals = request["candidates"], request["totals"]
    expected = {"HK"} if role == "stage/STAGE_1545_1555" else {"A", "HK"}
    if (not isinstance(candidates, dict) or not candidates or not candidates.keys() <= expected
            or not isinstance(totals, dict) or totals.keys() != {"A", "HK"}):
        raise ValueError("FUTU_STAGE_WORKER_SYMBOL_SCOPE_UNBOUND")
    eligible = {}
    for market, values in candidates.items():
        count, pattern = ((STAGE_SNAPSHOT_A_LIMIT, r"(SH|SZ)\.[0-9]{6}") if market == "A" else (100, r"HK\.[0-9]{5}"))
        if (not isinstance(values, list) or len(values) > count
                or type(totals[market]) is not int or totals[market] < len(values)):
            raise ValueError("FUTU_STAGE_WORKER_SYMBOL_SCOPE_UNBOUND")
        eligible[market] = {}
        for code, item in values:
            if (not isinstance(code, str) or not re.fullmatch(pattern, code) or code in eligible[market]
                    or not isinstance(item, dict) or set(item) != {"symbol", "name"}
                    or item["symbol"] != ".".join(reversed(code.split(".")))):
                raise ValueError("FUTU_STAGE_WORKER_SYMBOL_SCOPE_UNBOUND")
            eligible[market][code] = item
    if not any(eligible.values()):
        raise ValueError("FUTU_STAGE_WORKER_SYMBOL_SCOPE_UNBOUND")
    if entitled is not None and any(not codes.keys() <= entitled.get(market, frozenset())
                                     for market, codes in eligible.items()):
        raise ValueError("FUTU_STAGE_WORKER_SYMBOL_ENTITLEMENT_UNBOUND")
    cutoff = role_cutoff(day, role)
    stage_begin = role.rsplit("/", 1)[1].split("_")[1]
    lower = max(datetime.combine(start.date(), time(int(stage_begin[:2]), int(stage_begin[2:])), ZONE),
                start - timedelta(seconds=120), cutoff - timedelta(minutes=15))

    def clock():
        return datetime.now(ZONE)

    def ensure_window():
        if not start <= clock() < cutoff + timedelta(seconds=119):
            raise ValueError("FUTU_STAGE_COLLECTION_OUTSIDE_WINDOW")

    open_quote = _open_futu_stage_snapshot
    if role == "stage/STAGE_1445_1500":
        open_quote = partial(open_quote, connect_timeout=STAGE7_SNAPSHOT_CONNECT_TIMEOUT_SECONDS)
    result = _pull_futu_stage_rows(eligible, totals, day, cutoff, lower, clock=clock,
                                  open_quote=open_quote, ensure_budget=ensure_window)
    ensure_window()
    reply = json_bytes({"schema": _FUTU_WORKER_WIRE, "request_sha256": request_sha,
                        "release_manifest_sha256": seal, "pid": os.getpid(), "sdk_close_returned": True,
                        "result": result, **SAFE})
    if len(reply) > MEMBER_LIMIT:
        raise ValueError("FUTU_STAGE_WORKER_RESULT_TOO_LARGE")
    with (scratch / "reply.json").open("xb") as handle:
        handle.write(reply)


if __name__ == "__main__":
    main()
