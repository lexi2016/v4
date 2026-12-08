"""Manual HK-044 stage entry point. No network, scheduler or trading writes."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from datetime import datetime
from pathlib import Path
import sqlite3
import sys

from . import journal, scan
from .evidence import HKT, canonical, digest, file_sha, keyed, require, session_date, verify_market_packet

SOURCE = Path(__file__).resolve().parent
DEFAULT_CONFIG = SOURCE.parent.parent / "config" / "hk044_forward" / "w13.json"
GUARD = {
    "STRICT_PIT": True, "RESEARCH_ONLY": True, "WATCH_ONLY": True, "TOUCH_2026_PLUS_HIST": 0,
    "NO_GO": True, "orders_sent": False, "production_allowed": False, "buy_gate_updated": False,
    "host_scheduler_writes": 0,
}


def read_packet(path):
    data = path.read_bytes()
    packet = json.loads(data)
    require(isinstance(packet, dict), "packet must be a JSON object")
    return digest(data), packet


def fingerprint(config_path, config_sha):
    records = {f"ops/hk044_forward/{path.name}": file_sha(path) for path in sorted(SOURCE.glob("*.py"))}
    root = SOURCE.parent.parent
    for relative in ("v3_shared_data/shared_data/hk_0_2.py", "v3_shared_data/shared_data/hk_history_resolution.py",
                     "v3_shared_data/shared_data/hk_security_master.py"):
        records[relative] = file_sha(root / relative)
    records[f"config/{config_path.name}"] = config_sha
    return {"files": records, "freeze_sha256": digest(canonical(records).encode())}


def proof_chain(packet, paths):
    proofs = {file_sha(path) for path in paths}
    expected = {packet["raw_sha256"]}
    if packet["phase"] == "night":
        expected |= {packet[key] for key in ("calendar_sha256", "eligibility_sha256", "manifest_sha256")}
        expected.add(packet["sfc"]["sha256"])
        if packet.get("previous_report_sha256"):
            expected.add(packet["previous_report_sha256"])
        if packet.get("lots_source"):
            expected.update(packet["lots_source"].values())
    for row in keyed(packet["rows"]).values():
        if row.get("profile_sha256"):
            expected.add(row["profile_sha256"])
        if row.get("evidence_sha256"):
            expected.add(row["evidence_sha256"])
        expected.update(point["evidence_sha256"] for point in row.get("path", []))
    require(expected <= proofs, "one or more packet evidence hashes lack a matching proof file")


def inspection(root):
    books = {}
    for name in journal.BOOKS:
        db_path = (root / f"{name}.sqlite3").resolve()
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as db:
            require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "ledger integrity check failed")
            meta = json.loads(db.execute("SELECT payload FROM metadata WHERE id=1").fetchone()[0])
            books[name] = {**meta, "events": db.execute("SELECT COUNT(*) FROM events").fetchone()[0]}
    return books


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--ledgers", type=Path, required=True)
    parser.add_argument("phase", choices=("init", "inspect", "source-check", *(phase for phase in scan.MODEL_PHASES if phase != "night")))
    parser.add_argument("--session")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--packet", type=Path)
    source.add_argument("--no-source", action="store_true")
    parser.add_argument("--lane", choices=("paper", "radar", "both"), default="both")
    parser.add_argument("--night-packet", type=Path)
    parser.add_argument("--proof", action="append", type=Path, default=[])
    args = parser.parse_args(argv)
    try:
        config_sha, config = read_packet(args.config)
        require(config["redlines"] == GUARD and config["market"] == "HK_CONNECT", "unsafe freeze")
        freeze = fingerprint(args.config, config_sha)
        if args.phase == "init":
            journal.initialize(args.ledgers, freeze["freeze_sha256"], config["execution"],
                               config["first_session"], config["redlines"])
            receipt = {**freeze, "status": "INITIALIZED", "books": inspection(args.ledgers)}
        elif args.phase == "inspect":
            books = inspection(args.ledgers)
            require(all(book["freeze_sha256"] == freeze["freeze_sha256"] for book in books.values()),
                    "current code or config differs from the ledger freeze")
            receipt = {**freeze, "status": "VERIFIED", "books": books}
        elif args.phase == "source-check":
            counts = {phase: sum(phase in signer["phases"] for signer in config["market_packet_authorities"].values())
                      for phase in ("auction", "entry", "exit-cts", "exit-match", "close", "radar-outcome")}
            receipt = {"status": "READY" if all(counts.values()) else "CANNOT_CONFIRM_LIVE_SOURCE",
                       "phase_authorities": counts, "freeze_sha256": freeze["freeze_sha256"]}
        else:
            require(args.session is not None and (args.packet is not None or args.no_source),
                    "stage requires a dated packet or an explicit no-source status")
            require((args.night_packet is not None) == (args.phase == "auction"),
                    "auction requires the identical D-1 packet")
            session = session_date(args.session)
            if args.no_source:
                basis = {"phase": args.phase, "session": session, "market": "HK_CONNECT",
                         "source_id": "HK044_LOCAL_GATE", "source_type": "LOCAL_NO_SOURCE", "rows": []}
                sha = digest(canonical(basis).encode())
                packet = {**basis, "raw_sha256": sha}
            else:
                sha, packet = read_packet(args.packet)
                proof_chain(packet, args.proof)
            if args.phase != "exit-intent":
                verify_market_packet(packet, config)
            night_packet = read_packet(args.night_packet) if args.night_packet else None
            outcome = scan.run(args.ledgers, args.phase, session, packet, sha, lambda: datetime.now(HKT),
                               config, freeze["freeze_sha256"], night_packet, lane=args.lane)
            receipt = {"status": "NOOP" if all(v == "NOOP_ALREADY_RECORDED" for v in outcome.values()) else "RECORDED",
                       "phase": args.phase, "session": session, "raw_sha256": packet["raw_sha256"],
                       "books": outcome, "freeze_sha256": freeze["freeze_sha256"]}
        print(canonical(receipt))
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as error:
        print(canonical({"status": "FAIL", "phase": args.phase, "error": str(error)}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
