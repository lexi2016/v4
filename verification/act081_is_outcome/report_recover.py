"""Serialize the one immutable Stage B checkpoint. Native OHLCVA access is denied."""
from datetime import datetime
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from zipfile import ZipFile
import json
import os
import sys
import time

import numpy as np

from bound import GUARDS, HORIZONS, WY_LABELS, file_sha, load_frozen, module_refs, now, save
from qa import schedule
from run_b import SOURCE, verify_mechanisms, write_package
from stage_b import CAUSES, Tally
from stats import main_descriptive, main_primary


def python_scalars(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {k: python_scalars(v) for k,v in value.items()}
    if isinstance(value, list):
        return [python_scalars(x) for x in value]
    return value


def main(run):
    kickoff = time.monotonic()
    original = json.loads((run / "STAGE_B_IMPLEMENTATION_FREEZE.json").read_bytes())
    if any(file_sha(SOURCE / name) != digest for name,digest in original["implementation_sha256"].items()):
        raise ValueError("original Stage B implementation changed")
    state = load_frozen(run)
    inp,_ = module_refs()
    probes = dict(native_market_read_denied=inp.sandbox_check("file-read-data", inp.ROOT / "000001.SZ.day") == 1,
                  network_denied=inp.sandbox_check("network-outbound") == 1,
                  stage_a_write_denied=inp.sandbox_check("file-write-data", run / "STAGE_A_FEATURES.zip") == 1,
                  checkpoint_write_denied=inp.sandbox_check("file-write-data", run / "POST_OUTCOME_TALLY.npz") == 1)
    if not all(probes.values()):
        raise PermissionError("report recovery must be physically read-only on market data/results")
    one = json.loads((run / "STAGE_B_ONE_OFFICIAL_ATTEMPT.json").read_bytes())
    receipt_a = json.loads((run / "STAGE_A_FREEZE.json").read_bytes())
    failure = json.loads((run / "PACKAGING_FAILURE_EVIDENCE.json").read_bytes())
    stage_path = run / "STAGE_A_FEATURES.zip"
    checkpoint = run / "POST_OUTCOME_TALLY.npz"
    if not (file_sha(stage_path) == receipt_a["stage_a_features_sha256"] == one["verified_stage_a_features_sha256"]
            and file_sha(checkpoint) == failure["verified_checkpoint_sha256"]):
        raise ValueError("immutable recovery evidence mismatch")
    with ZipFile(stage_path) as handle:
        metadata = json.loads(handle.read("FROZEN_A_METADATA.JSON"))
    random_dates, stress_dates = schedule(state["dates"])
    samples = sorted(random_dates + stress_dates)
    ledger = np.asarray(metadata["denominator_by_d"])
    tally = Tally(len(state["dates"]), len(samples))
    with np.load(checkpoint, allow_pickle=False) as data:
        for checkpoint_key, tally_key in (("causes","causes"),("net","net"),("mae","mae"),("mae_count","mae_count"),
                                          ("proxies","proxies"),("wy_coverage","wy_coverage"),
                                          ("denominator","ledger"),("independent_qa","qa")):
            dest = getattr(tally, tally_key)
            if data[checkpoint_key].shape != dest.shape or data[checkpoint_key].dtype != dest.dtype:
                raise ValueError("checkpoint shape or dtype mismatch")
            dest[:] = data[checkpoint_key]
    # The original runner saved this checkpoint only after passing the full
    # denominator, stock/day QA, independent control tallies, and byte count.
    tally.native_bytes = receipt_a["stage_a_native_prefix_bytes"]
    tally.qa_members = int(ledger[samples,0].sum())
    tally.qa_compares = len(state["entries"]) * len(samples)
    audit = tally.check(ledger, samples)
    audit.update(random_seed=original["qa_seed"], random_dates=[state["dates"][i] for i in random_dates],
                 stress_dates=[state["dates"][i] for i in stress_dates], endpoint="D+1 open to D+5 close, net 0.20%",
                 independent_reference="all stocks on sampled dates, separate vector/scalar feature and money outcomes, same-day group tallies",
                 synthetic_mechanisms=verify_mechanisms())
    primary = python_scalars(main_primary(tally, np.asarray(state["dates"]), True))
    descriptive = python_scalars(main_descriptive(tally, state["breadth"]))
    counts = {str(h): {name: int(tally.causes[i, :, :, :, j].sum()) for j, name in enumerate(CAUSES)}
              for i,h in enumerate(HORIZONS)}
    own = getrusage(RUSAGE_SELF)
    wall = checkpoint.stat().st_mtime - datetime.fromisoformat(one["wall_started"]).timestamp()
    receipt = dict(task="ACT081", guards=GUARDS, stage_a=receipt_a, stage_b={
        "started_wall_time":one["wall_started"], "aggregate_checkpoint_wall_time":datetime.fromtimestamp(
            checkpoint.stat().st_mtime, datetime.now().astimezone().tzinfo).isoformat(),
        "pid":one["pid"], "workers":one["worker_count"], "official_stage_b_attempts":1,
        "started_to_aggregate_checkpoint_wall_seconds":wall, "executable":sys.executable,
        "parent_cpu_seconds":"CANNOT_CONFIRM_RUSAGE_NOT_PERSISTED_ON_PACKAGING_ERROR",
        "workers_cpu_seconds":"CANNOT_CONFIRM_RUSAGE_NOT_PERSISTED_ON_PACKAGING_ERROR",
        "parent_peak_rss_bytes":"CANNOT_CONFIRM_RUSAGE_NOT_PERSISTED_ON_PACKAGING_ERROR",
        "largest_child_peak_rss_bytes":"CANNOT_CONFIRM_RUSAGE_NOT_PERSISTED_ON_PACKAGING_ERROR",
        "original_sandbox_profile_sha256":original["sandbox_sha256"]["B"],
        "original_sandbox_probes_passed":"REACHED_VERIFIED_CHECKPOINT_AFTER_REQUIRED_PROBES",
        "primary_one_price_treatment":"INCLUDE_PROXY; execution feasibility CANNOT_CONFIRM",
        "transaction_cost":.002, "physical_disk_io_bytes":"CANNOT_CONFIRM_OS_COUNTER_NOT_SAMPLED",
        "tally_checkpoint_sha256":failure["verified_checkpoint_sha256"], "tally_checkpoint_bytes":checkpoint.stat().st_size},
        recovery={"occurrence":failure["reason"], "market_bytes_read":0, "outcome_recomputations":0, "changed_parameters":0,
                  "sandbox_probes":probes, "prepackage_wall_seconds":time.monotonic()-kickoff,
                  "cpu_seconds":own.ru_utime+own.ru_stime, "peak_rss_bytes":own.ru_maxrss},
        independent_qa=audit, signal_dates=state["dates"], denominator_columns=metadata["denominator_order"],
        denominator_by_date=metadata["denominator_by_d"], per_horizon_combined_group_reason_counts=counts,
        note_combined_group_counts="H2 members may overlap H1 across groups; groups individually close without duplication",
        relation_coverage={"daily_wy_relation":list(WY_LABELS), "weekly_wy_relation":list(WY_LABELS),
                           "global_cross_counts":tally.wy_coverage.sum(axis=0).tolist()},
        cleanup=json.loads((run / "PRE_B_CLEANUP_RECEIPT.json").read_bytes()),
        walk_forward_performed=False, outcome_reruns=0, sealed_2024_plus_opened=False,
        outcome_domain="D+1 open, D+2/5/10 close and in-window D+2/10 MAE lows",
        unknown_control_treatment="UNKNOWN remains in the parent denominator. H1/H2 controls require a known false event. H2 valid non-LOW is known false.")
    package_config = dict(original)
    package_config["implementation_sha256"] = {**original["implementation_sha256"], "report_recover.py":file_sha(Path(__file__))}
    write_package(run, state, package_config, receipt_a, primary, descriptive, receipt)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
