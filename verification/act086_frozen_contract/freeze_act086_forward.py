"""Record the exact tested ACT086 forward implementation and checked calendar horizon."""
import argparse
from datetime import date, datetime, timedelta
from pathlib import Path

from prepare_act086 import SSE_CALENDAR, SZSE_CALENDAR, sha, write
from run_act086_forward_paper_recorder import DEFAULT_INTERFACE, DEFAULT_OWNER, LOCAL, day_number, runtime_versions

SIGNED_PROGRAMS = ("run_act086_forward_paper_recorder.py", "build_act086_forward_snapshot.py",
                   "make_act086_review_sample.py", "prepare_act086.py", "export_act086_evidence.py")
OWNER_READER = "ops/research_panel_logical.py"
CALENDAR_END = date(2026, 12, 31)


def freeze(args):
    started = datetime.now(LOCAL)
    if started.date() != date(2026, 12, 1):
        raise ValueError("ACT086 December 1 release window elapsed; recheck the first complete session")
    remaining = (CALENDAR_END-started.date()).days
    sessions = [day_number(d) for i in range(1, remaining+1)
                if (d := started.date()+timedelta(days=i)).weekday() < 5]
    if len(sessions) != 22 or sessions[0] != 20261202 or sessions[19] != 20261229:
        raise ValueError("December calendar does not match the checked holiday notices")
    own = Path(__file__).resolve().parent
    write(args.output, {
        "task": "ACT086", "version": 1, "status": "SIGNED_RECORDING_RELEASE",
        "frozen_at_shanghai": started.isoformat(),
        "contract_sha256": sha(args.contract),
        "recording_source_sha256": {rel: sha(own / rel) for rel in SIGNED_PROGRAMS},
        "tested_fixture_source_sha256": sha(own / "test_act086_forward_paper.py"),
        "runtime_versions": runtime_versions(),
        "canonical_owner_source_sha256": {OWNER_READER: sha(args.owner / OWNER_READER)},
        "canonical_interface_sha256": sha(args.interface),
        "calendar_sources": [SSE_CALENDAR, SZSE_CALENDAR],
        "calendar_evidence": "Checked 2026 exchange holiday schedules. Remaining weekdays Dec 2–31 and no listed December holiday. No calendar inferred beyond 2026.",
        "first_complete_trade_date": sessions[0],
        "sessions": sessions,
        "engineering_only_first_20_signal_sessions": sessions[:20],
        "no_backfill_before_or_after_freeze": True,
        "owner_execution_input_evidence": "HOLD_NEEDS_EVIDENCE until the real stable-basis raw/adjusted input and its chronology are independently confirmed",
        "sha_signature_kind": "externally recorded SHA-256 byte freeze",
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--owner", type=Path, default=DEFAULT_OWNER)
    parser.add_argument("--interface", type=Path, default=DEFAULT_INTERFACE)
    freeze(parser.parse_args())
