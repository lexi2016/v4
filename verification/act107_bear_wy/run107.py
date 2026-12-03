"""Run only A research or assemble two final artifacts from independent evidence."""
import argparse
from datetime import datetime, timezone
import gzip
import json
import resource
import sys
import time

import numpy as np

import scope107 as sc
from history107 import fail_closed_labels
from qa107 import checks
from report107 import integrate
from study107 import collect, evaluate, WINDOWS

native = sc.native
WORKERS_DEFAULT = 10


def utc():
    return datetime.now(timezone.utc).isoformat()


def bootstrap():
    conf = sc.contract()
    entries, _, _ = sc.a_manifest()
    profile = sc.sandbox_profile(entries, conf)
    native.emit(sc.PROFILE, profile)
    print("A read sandbox", sc.PROFILE.name, native.digest(profile), flush=True)


def evidence_pins():
    return dict(ACT106=sc.ACT106[0], historical_inputs={k: sha for k, (_, sha) in sc.source_paths().items()},
                native_dependencies={k: v for k, v in native.PINS.items() if k != "NATIVE_PREFIX_INDEX.json"})


def freeze(workers):
    conf = sc.contract()
    guard = sc.sandbox_guard()
    entries, dates, _ = sc.a_manifest()
    _, previous = fail_closed_labels(dates)
    v1 = native.v1(conf)
    checks()
    scope = dict(task="ACT-107", utc=utc(), code_sha256=sc.code_pins(),
                 source_pins=evidence_pins(), scope_sha256=native.digest(sc.SCOPE.read_bytes()),
                 dispatch_sha256=conf["dispatch"]["sha256"], before=v1, rules="METHOD_FREEZE.md",
                 profile_sha256=native.digest(sc.PROFILE.read_bytes()), workers=workers, runtime=sys.executable,
                 python=sys.version.split()[0], numpy=np.__version__, sandbox=guard,
                 G1_identity=previous, symbols=len(entries), record_count=conf["A_source"]["bounded_records"],
                 date_windows=WINDOWS, release_sha256=sc.BASE, branch=sc.BRANCH)
    body = native.json_bytes(scope)
    native.emit(sc.LOCK, body)
    print("PREOUTCOME_LOCK", native.digest(body), "symbols", len(entries), "G1", previous["status"], flush=True)


def compute(lock_sha):
    tick = time.monotonic()
    lock = sc.pinned_json(sc.LOCK, lock_sha)
    conf = sc.contract()
    guard = sc.sandbox_guard()
    native.require(lock["code_sha256"] == sc.code_pins()
                   and lock["scope_sha256"] == native.digest(sc.SCOPE.read_bytes())
                   and lock["source_pins"] == evidence_pins()
                   and lock["profile_sha256"] == native.digest(sc.PROFILE.read_bytes())
                   and lock["runtime"] == sys.executable
                   and lock["branch"] == sc.BRANCH and lock["release_sha256"] == sc.BASE
                   and lock["sandbox"] == guard, "preoutcome method or authority drift")
    native.require(native.v1(conf) == lock["before"], "V1 changed before A work")
    entries, dates, daily = sc.a_manifest()
    history, g1 = fail_closed_labels(dates)
    native.require(g1 == lock["G1_identity"], "preoutcome labels changed")
    g1["keyed_symbols_in_ACT106"] = len(history.keys() & {e["code"] for e in entries}) if history else None

    def canary(examples):
        body = native.json_bytes(dict(task="ACT-107", status="PASS", preoutcome_lock_sha256=lock_sha,
                                      read_count=len(examples), representative_symbols=examples,
                                      checks=["exact native file identity before/after", "range bytes and date-key SHA",
                                              "signed date boundary and market calendar", "price/action/feature decode"]))
        native.emit(sc.CANARY, body)
        print("CANARY_PASS", len(examples), native.digest(body), flush=True)

    prices = collect(entries, dates, daily, lock["workers"], canary)
    read = prices[-1]
    native.require((read["bytes"], read["rows"]) == (164254016, 5132938)
                   and len(entries) == 5256 and native.v1(conf) == lock["before"], "A G0 scan or V1 failed")
    read.update(files=len(entries), native_pread_per_file=1, native_metadata_identity_checks_per_file=2,
                latest_date=max(e["last_signed_date"] for e in entries), prohibited_2024_plus_bytes=0,
                pre_window_numeric_bytes=0, date_only_extra_probes=0, market_data_20261203_bytes_read=0,
                HK_market_source_reads=0, native_write_count=0)
    print("A_SCAN_PASS", read["files"], read["bytes"], "elapsed", round(time.monotonic()-tick, 2), flush=True)
    windows, gates = evaluate(entries, dates, prices, history if g1["status"] == "CONFIRMED" else None, "PASS")
    v1_after = native.v1(conf)
    native.require(v1_after == lock["before"], "V1 changed after A outcome computation")
    metadata = dict(task="ACT-107", completion="A_WRITER_CANDIDATE", pass_signal_required=sc.PASS_SIGNAL,
                    guards=native.GUARDS, A_G0="PASS", HISTORICAL_ST_PIT_STATUS=sc.ST, ST_filter_applied=False,
                    source_status="ACT106 bounded historical snapshot; complete daily PIT listing/ST and ex-date knowledge CANNOT_CONFIRM",
                    max_date_allowed=native.END, universe_size=len(entries), inventory=sc.BOARD_COUNTS,
                    physical_read=read, protected_v1=dict(before=lock["before"], after=v1_after),
                    scope=lock, preoutcome_lock_sha256=lock_sha, G1_source_identity=g1, windows=windows, G=gates,
                    named_A_sources=entries,
                    market_temperature=dict(source="ACT106 effective_date_adjusted SHA-pinned; exact above/known parity",
                                            columns=["date", "close_above_MA60", "known_MA60", "band"],
                                            rows=[[r["date"], r["breadth"]["above"], r["breadth"]["known"],
                                                   r["market_temperature"]] for r in daily]),
                    resources=dict(wall_seconds=time.monotonic()-tick, workers=lock["workers"], runtime=sys.executable,
                                   max_parent_RSS_B=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                                   max_child_RSS_B=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss))
    blob = gzip.compress(native.json_bytes(metadata), compresslevel=5, mtime=0)
    native.emit(sc.A_RESULT, blob)
    print("A_EVIDENCE_READY", len(blob), native.digest(blob), "elapsed", round(time.monotonic()-tick, 2), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("phase", choices=("profile", "freeze", "compute", "integrate", "check"))
    cli.add_argument("--workers", type=int, default=WORKERS_DEFAULT)
    cli.add_argument("--lock-sha")
    cli.add_argument("--a-sha")
    cli.add_argument("--hk-sha")
    args = cli.parse_args()
    if args.phase == "profile":
        bootstrap()
    elif args.phase == "freeze":
        native.require(1 <= args.workers <= 14, "workers out of allowed range")
        freeze(args.workers)
    elif args.phase == "compute":
        native.require(args.lock_sha and len(args.lock_sha) == 64, "missing exact lock SHA")
        compute(args.lock_sha)
    elif args.phase == "integrate":
        integrate(args.a_sha, args.hk_sha)
    else:
        checks()
        print("SYNTHETIC_CHECKS_PASS", flush=True)


if __name__ == "__main__":
    main()
