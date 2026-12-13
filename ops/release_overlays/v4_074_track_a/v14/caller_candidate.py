"""Build an in-memory candidate from the pinned Main 08:00 caller. Never install it."""
from project import ACTIVE, HERE, digest
import difflib
import types

RELATIVE = 'ops/run_v4_macos_scheduler.py'
BASE = '5a25bdc67a1712d458d368daa9b54266083b0db40bf4c9583a5fa206cb1e57eb'
START = '        if (slot == "0800" and not args.dry_run and not args.repair_expected_old_input_sha256'
STOP = '    except Exception as error:  # launchd boundary'
BODY = '''        if (slot == "0800" and not args.dry_run and not args.repair_expected_old_input_sha256
                and os.environ.get("V4_SCHEDULER_LANE_FD")):
            # Dispatch has its own immutable receipt. Report both outcomes to the
            # daemon, without changing the dispatch ledger or attempting a retry.
            result = {**result, "dispatch_status": result["status"]}
            try:
                ExecutionLedger(args.ledger_root).validate_scheduler_lane(business_date, slot)
            except SchedulerLaneExpired:
                freeze = {"status": "EXPIRED", "reason": "SCHEDULER_SLOT_EXPIRED"}
            except Exception as exc:
                freeze = {"status": "CANNOT_CONFIRM", "failure": type(exc).__name__, "phase": "LANE"}
            else:
                try:
                    from ops.dualcore_freeze import issue
                    freeze = issue(args.data_root, business_date)
                    if not isinstance(freeze, dict) or not isinstance(freeze.get("status"), str):
                        raise ValueError("DUALCORE_RESULT_INVALID")
                except Exception as exc:
                    freeze = {"status": "CANNOT_CONFIRM", "failure": type(exc).__name__, "phase": "SIGN"}
            result["dualcore_freeze"] = freeze
            if result["dispatch_status"] in ZERO_EXIT_STATUSES or result["dispatch_status"] == "EXPIRED":
                state = freeze["status"]
                if state in ("FROZEN", "PARTIAL"):
                    legs = freeze.get("legs")
                    owner = freeze.get("owner_sources")
                    def is_pin(value):
                        return (isinstance(value, str) and len(value) == 64
                                and all(c in "0123456789abcdef" for c in value))
                    if not (isinstance(legs, dict) and set(legs) == {"B1-60", "OLD28_R1"}
                            and is_pin(legs["B1-60"])
                            and (is_pin(legs["OLD28_R1"]) if state == "FROZEN"
                                 else legs["OLD28_R1"] == "BLOCKED_NON_R1")
                            and isinstance(owner, dict) and is_pin(owner.get("sha256"))
                            and type(owner.get("bytes")) is int and owner["bytes"] > 0):
                        state = "INCOMPLETE_SIGNER_RESULT"
                if state in ("NOOP_NON_TRADING_DAY", "NOT_DUE", "EXPIRED"):
                    result["dualcore_observation"] = "NOOP"
                    if result["dispatch_status"] == "SUCCEEDED":
                        result["status"] = "NON_TRADING_DAY" if state == "NOOP_NON_TRADING_DAY" else "EXPIRED"
                elif state not in ("FROZEN", "PARTIAL"):
                    result.update(status="FAILED", failure_class="DUALCORE_UNCONFIRMED",
                                  reason="DUALCORE_" + state)
'''

def build():
    source = ACTIVE[0] / RELATIVE
    assert source.resolve() == source
    raw = source.read_bytes()
    assert digest(raw) == BASE
    original = raw.decode()
    assert original.count(START) == original.count(STOP) == 1
    revised = original[:original.index(START)] + BODY + original[original.index(STOP):]
    patch = ''.join(difflib.unified_diff(original.splitlines(True), revised.splitlines(True),
                                         'a/'+RELATIVE, 'b/'+RELATIVE))
    return revised, patch

def candidate():
    source, patch = build()
    assert patch == (HERE/'caller.patch').read_text()
    module = types.ModuleType('ops.tested_candidate')
    module.__file__ = str(ACTIVE[0]/RELATIVE)
    exec(compile(source, '<isolated-v14-caller>', 'exec'), module.__dict__)
    return module

if __name__ == '__main__':
    source, patch = build()
    with (HERE/'caller.patch').open('x') as f:
        f.write(patch)
    print('caller baseline', BASE, 'candidate', digest(source.encode()))
