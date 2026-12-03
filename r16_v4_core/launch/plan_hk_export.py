"""Supervised, read-only transfer of original HK owner receipts to the native intake."""
import argparse
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from time import sleep
from zoneinfo import ZoneInfo

_ENTRY = "launch/plan_hk_export.py"
_LABEL = "com.lexi.v4core.r21-plan-hk-export."
_ZONE = ZoneInfo("Asia/Shanghai")
_ROLES = {"1720": "hk/1720", "1730": "hk/1730"}
_SAFE = {"production_switch": "NO_GO", "RESEARCH_ONLY": True,
         "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def _bind_release(root):
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise ValueError("PLAN_HK_EXPORT_PYTHON_ISOLATION_REQUIRED")
    seal, commit = (os.environ[key] for key in ("V4_RELEASE_MANIFEST_SHA256", "V4_CANDIDATE_COMMIT_SHA"))
    manifest = root / "release_manifest.json"
    if manifest.resolve() != manifest or manifest.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("PLAN_HK_EXPORT_RELEASE_UNBOUND")
    raw = manifest.read_bytes()
    if sha256(raw).hexdigest() != seal:
        raise ValueError("PLAN_HK_EXPORT_RELEASE_UNBOUND")
    pins = json.loads(raw)["files"]
    for name in (_ENTRY, "launch/plan_tick.py"):
        member = root / name
        if member.resolve() != member or sha256(member.read_bytes()).hexdigest() != pins.get(name):
            raise ValueError("PLAN_HK_EXPORT_ENTRY_UNBOUND")
    sys.path.insert(0, str(root))
    from launch.plan_tick import _PinnedFinder, _RUNTIME_PACKAGES, _admitted_home, _runtime_pins, pin_release

    release = pin_release(root, seal, commit)
    home = _admitted_home(root, release, natural=True)
    sys.meta_path.insert(0, _PinnedFinder(root, release["files"], _runtime_pins(root, release), _RUNTIME_PACKAGES))
    return home, release


def audit_hook(stage, old_reads, protected, legacy):
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def allowed(value, *, write=False, directory=False):
        if isinstance(value, int):
            return True
        path = Path(os.path.abspath(os.fsdecode(value)))
        if path.resolve() != path:
            return False
        if write:
            return path.is_relative_to(stage) or directory and path in {stage.parent, stage.parent.parent}
        return (path not in legacy and not any(path.is_relative_to(root) for root in protected)
                or any(path.is_relative_to(root) for root in old_reads))

    def check(event, args):
        denied = (event.startswith(("socket.", "subprocess.", "ctypes.", "sqlite3.", "urllib.", "os.exec", "os.spawn"))
                  or event in {"os.system", "os.fork", "os.forkpty", "os.posix_spawn", "os.kill",
                               "os.symlink", "os.link", "pty.spawn", "webbrowser.open"})
        if event == "open":
            denied = not allowed(args[0], write=bool(args[2] & write_flags))
        elif event in {"os.listdir", "os.scandir"}:
            denied = not allowed(args[0])
        elif event == "os.mkdir":
            denied = not allowed(args[0], write=True, directory=True)
        elif event in {"os.remove", "os.unlink", "os.rmdir", "os.chmod", "os.chown", "os.truncate"}:
            denied = not allowed(args[0], write=True)
        elif event == "os.rename":
            denied = not all(allowed(value, write=True) for value in args[:2])
        elif event == "import":
            name = args[0].split(".")[0]
            denied = name != "v4_core" and name not in sys.stdlib_module_names
        if denied:
            raise PermissionError("PLAN_HK_EXPORT_IO_DENIED")

    return check


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("slot", choices=tuple(_ROLES))
    parser.add_argument("--inspect", action="store_true")
    args = parser.parse_args()
    entry = Path(__file__).absolute()
    root = entry.parents[1]
    if entry != root / _ENTRY:
        raise ValueError("PLAN_HK_EXPORT_ENTRY_UNBOUND")
    home, release = _bind_release(root)
    from v4_core.contracts.session_calendar import SessionCalendar
    from v4_core.runner.cache_lanes import HK_CACHE_ROLE
    from v4_core.runner.hk_original_owner import (
        CACHE_STORE, OWNER_STATE, OriginalOwnerPending, active_cache_claim, stage_original,
    )
    from v4_core.runner.native_capture import bounded_error_reason
    from v4_core.runner.native_capture_scope import require_capture_home
    from v4_core.runner.plan import CLAIM_WINDOW
    from v4_core.runner.plan_ledger import PlanLedger
    from v4_core.runner.schedule import dispatch_evidence_deadline

    slot, now = args.slot, datetime.now(_ZONE)
    role, day = _ROLES[slot], now.date().isoformat()
    calendar_member = release["session_calendar"]
    calendar = SessionCalendar.load(root / calendar_member, release["files"][calendar_member], require_v2=True)
    require_capture_home(home, day, roles=frozenset({role}))
    if args.inspect:
        result = {"status": "SEALED_OWNER_POLICY", "role": role, "date": day, "calendar_sha256": calendar.sha256,
                  "candidate_commit_sha": release["candidate_commit_sha"], "owner_started": False, **_SAFE}
        print(json.dumps(result, sort_keys=True))
        return
    if os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != _LABEL + slot:
        raise ValueError("PLAN_HK_EXPORT_SUPERVISOR_UNBOUND")
    start = now.replace(hour=int(slot[:2]), minute=int(slot[2:]), second=0, microsecond=0)
    if not start <= now < start + CLAIM_WINDOW:
        print(json.dumps({"status": "NOT_RUN", "role": role, "trade_date": day,
                          "reason": "HK_ORIGINAL_OWNER_OUTSIDE_NATURAL_WINDOW", **_SAFE}, sort_keys=True))
        return
    deadline = dispatch_evidence_deadline(start, "hk_cache_write") if slot == "1730" else start + CLAIM_WINDOW
    owner = Path.home() / OWNER_STATE
    stage = home / "data" / "native_inputs" / day / "staged"
    compact = day.replace("-", "")
    if slot == "1720":
        old_reads = (owner / "dispatcher/receipts/live" / compact / "1720",
                     owner / "research_panel_daily/receipts" / f"hk-{compact}.json")
    else:
        market = calendar.session("HK_CONNECT", day)
        if market is None:
            raise ValueError("HK_ORIGINAL_OWNER_MARKET_SESSION_UNBOUND")
        target = calendar.next_session("HK_CONNECT", day).date.replace("-", "")
        old_reads = (owner / CACHE_STORE / "latest.json", owner / CACHE_STORE / "runs" / target / HK_CACHE_ROLE)
    sys.addaudithook(audit_hook(stage, old_reads, tuple(Path(path) for path in release["protected_roots"]),
                               frozenset(Path(path) for path in release["legacy_paths"])))
    reason = "HK_EXACT_OWNER_DROP_UNAVAILABLE"
    ledger = PlanLedger(home / "logs" / "plan_ledger", origin="NATURAL_ADMITTED_OWNER")
    while now < deadline:
        try:
            claim_at = active_cache_claim(ledger, day, start, now, os.environ["V4_RELEASE_MANIFEST_SHA256"]) \
                if slot == "1730" else None
            result = stage_original(owner, home, calendar, slot, now, claimed_at=claim_at,
                                    clock=lambda: datetime.now(_ZONE))
            print(json.dumps({**result, **_SAFE}, sort_keys=True))
            return
        except (OriginalOwnerPending, FileNotFoundError) as exc:
            reason = bounded_error_reason(exc)
        except (OSError, TypeError, ValueError, KeyError) as exc:
            print(json.dumps({"status": "CANNOT_CONFIRM", "role": role, "trade_date": day,
                              "reason": bounded_error_reason(exc), **_SAFE}, sort_keys=True))
            return
        sleep(0.6)
        now = datetime.now(_ZONE)
    print(json.dumps({"status": "NOT_READY", "role": role, "trade_date": day, "reason": reason, **_SAFE},
                     sort_keys=True))


if __name__ == "__main__":
    main()
