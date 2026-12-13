"""Read the installed research-only Hub and V4 source contracts, never run a job."""
from datetime import date
from pathlib import Path
from hashlib import sha256
import json
import sys


def inspect_v4(day):
    parsed = date.fromisoformat(day)
    if parsed.isoformat() != day:
        raise ValueError("ISO date required")
    stamp = day.replace("-", "")
    runtime = Path.home() / "Library/Application Support/com.top200.hub.research/runtime"
    if runtime.resolve(strict=True) != runtime:
        raise ValueError("runtime not local")
    sys.path.insert(0, str(runtime))
    import hub_receipts as receipts
    import hub_e1_sources as src
    import hub_workflow as flow
    import w6_control as control
    for module in (receipts, src, flow, control):
        if Path(module.__file__).resolve() != runtime / (module.__name__ + ".py"):
            raise ValueError("runtime ownership")
    _, reader = src.v4_reader()
    result = dict(trade_date=day, market="A", inspection_only=True, current=None,
                  dualcore=None, status="CANNOT_CONFIRM", input_pairs={})
    try:
        current = reader.read_candidate_input(src.DATA, stamp)
        if (current.trade_date == stamp and current.strict_schema == "v3" and current.codes
                and current.current_bytes_sha256 == current.current_sha256
                and len(current.codes) == len(set(current.codes))
                and all(code.startswith("A.") for code in current.codes)):
            result["current"] = dict(count=len(current.codes), sha256=current.current_bytes_sha256)
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, reader.CandidateInputError):
        pass
    ptr = src.DATA / "preselection_pools" / stamp / (day + ".v2_sources.json")
    try:
        raw, ident = receipts.snapshot(ptr, 65536)
        data = receipts.parse(raw)
        if (data["market"] == "A" and data["target_trade_date"] == day
                and data["owner"] == "V4_MAIN_0800" and data["RESEARCH_ONLY"] is True
                and all(data[k] is False for k in ("buy_gate_updated", "orders_sent", "production_allowed"))
                and date.fromisoformat(data["signal_date"]) < parsed
                and set(data["frozen_sources"]["pools"]) == {"B1-60", "OLD28_R1"}
                and (raw, ident) == receipts.snapshot(ptr, 65536)):
            result["dualcore"] = dict(scope="POINTER_ONLY", bytes=len(raw), sha256=sha256(raw).hexdigest())
    except (OSError, KeyError, TypeError, ValueError):
        pass
    now = flow.clock()
    for role in ("plan", "capture", "feed"):
        if day != now.date().isoformat():
            result["input_pairs"][role] = "NOT_TODAY"
            continue
        folder = Path.home() / "Desktop/学习/agents调试/_active_runs/TOP200_HUB/03_ISOLATED_STAGING"
        inbox = folder / "com.top200.hub.research" / "inputs"
        try:
            doc, raw, _ = receipts.pair(inbox / (day + "." + role + ".json"), role, day, now)
            if role == "capture" and (not result["current"]
                    or doc["candidate_sha256"] != result["current"]["sha256"]):
                raise ValueError("candidate mismatch")
            result["input_pairs"][role] = dict(scope="PAIR_ONLY", bytes=len(raw), sha256=sha256(raw).hexdigest())
        except (OSError, ValueError, KeyError, TypeError):
            result["input_pairs"][role] = "MISSING_OR_INVALID"
    return result


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(2)
    print(json.dumps(inspect_v4(sys.argv[1]), sort_keys=True))
    raise SystemExit(2)  # Diagnostic evidence is never an execution admission.
