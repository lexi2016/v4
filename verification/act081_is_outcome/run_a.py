"""Freeze ACT081 Stage A; only the X projection and accounting leave this process."""
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_CHILDREN, RUSAGE_SELF, getrusage
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import io
import json
import os
import re
import shutil
import sys
import time

import numpy as np

import stage_a
from bound import FEATURE_DTYPE, GUARDS, file_sha, json_bytes, load_frozen, now, profile, save


def zip_entry(target, name, data):
    if not re.fullmatch(r"[0-9A-Z_.]+", name):
        raise ValueError("unsafe frozen feature member name")
    info = ZipInfo(name, (2026, 11, 30, 0, 0, 0))
    info.compress_type = ZIP_DEFLATED
    target.writestr(info, data, compresslevel=1)


def main(run, workers, canary):
    kick = time.monotonic()
    state = load_frozen(run)
    probes = profile(run, "A")
    entries = state["entries"][:canary] if canary else state["entries"]
    predicted = sum(e["legal_records"] for e in entries) * FEATURE_DTYPE.itemsize
    capacity_need = 2 * predicted + 100_000_000
    # A theoretical all-rows upper bound, before any raw data is opened.
    free = shutil.disk_usage(run).free
    if free < capacity_need:
        raise OSError("Stage A scratch budget not available")
    if canary:
        ledgers = {}
        stage_a.init(state)
        for entry in entries:
            rows, check = stage_a.build(entry)
            if not np.all(np.diff(rows["d"].astype(int)) > 0):
                raise ValueError("synthetic/canary day order failure")
            ledgers[check["code"]] = check["counts"]
        save(run / "STAGE_A_CANARY.json", {"wall_seconds": time.monotonic() - kick,
                                          "read_only_feature_rows": ledgers, "data_outcome_reads": 0})
        return
    save(run / "STAGE_A_ATTEMPT.json", dict(wall_started=now(), source_entry_count=len(entries),
                                          theoretical_write_limit=predicted, free_bytes_before=free, workers=workers))
    frozen = run / "STAGE_A_FEATURES.zip"
    parent_counts = Counter()
    raw_bytes = record_bytes = 0
    source_ledger = []
    with ZipFile(frozen, mode="x", compression=ZIP_DEFLATED, compresslevel=1) as out:
        count_by_d = np.zeros((len(state["dates"]), 8), dtype=np.int64)
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("fork"), initializer=stage_a.init,
                                 initargs=(state,)) as pool:
            for i, (rows, check) in enumerate(pool.map(stage_a.build, entries, chunksize=1, buffersize=workers * 2), 1):
                if not np.all(np.diff(rows["d"].astype(int)) > 0) or check["read_ahead_bytes"]:
                    raise ValueError("Stage A invalid member")
                parent_counts.update(check["counts"])
                raw_bytes += check["bytes"]
                day = rows["d"]
                masks = (np.ones(len(rows), dtype=bool), rows["h1"] == 1, rows["h1_control"] == 1, rows["h1_known"] == 0,
                         rows["h2"] == 1, rows["h2_control"] == 1,
                         (rows["p750_bucket"] <= 2) & (rows["h2_known"] == 0), rows["p750_bucket"] <= 2)
                for v, mask in enumerate(masks):
                    count_by_d[day[mask], v] += 1
                buffer = io.BytesIO()
                np.save(buffer, rows, allow_pickle=False)
                content = buffer.getvalue()
                record_bytes += len(content)
                check["feature_member_sha256"] = sha256(content).hexdigest()
                zip_entry(out, check["code"] + ".NPY", content)
                source_ledger.append(check)
                if i % 500 == 0:
                    print(f"Stage A frozen stock streams {i}/{len(entries)} | {time.monotonic()-kick:.1f}s", flush=True)
        if not (np.array_equal(count_by_d[:, 0], count_by_d[:, 1:4].sum(axis=1))
                and np.array_equal(count_by_d[:, 7], count_by_d[:, 4:7].sum(axis=1))):
            raise ValueError("Stage A denominator ledger did not close")
        metadata = dict(dates=state["dates"], source_ledger=source_ledger, pins=state["pins"],
                        denominator_order=["BASE_50M", "H1_EVENT", "H1_CONTROL", "H1_UNKNOWN",
                                           "H2_EVENT", "H2_CONTROL", "H2_UNKNOWN_WITH_VALID_RANK", "H2_RANK_ELIGIBLE"],
                        denominator_by_d=count_by_d.tolist(), feature_dtype=FEATURE_DTYPE.descr)
        zip_entry(out, "FROZEN_A_METADATA.JSON", json_bytes(metadata))
    frozen.chmod(0o400)
    usage, workers_usage = getrusage(RUSAGE_SELF), getrusage(RUSAGE_CHILDREN)
    receipt = dict(task="ACT081", sealed_wall_time=now(), pid=os.getpid(), guards=GUARDS, sandbox_probes=probes,
                   stage_a_features_sha256=file_sha(frozen), stage_a_zip_bytes=frozen.stat().st_size,
                   stage_a_feature_member_bytes=record_bytes, stage_a_native_prefix_bytes=raw_bytes,
                   stage_a_physically_buffered_read_ahead_bytes=0, stage_a_outcome_computations=0,
                   stage_a_sources=len(source_ledger), counts=dict(parent_counts), denominator_failures=0,
                   wall_seconds=time.monotonic()-kick, executable=sys.executable, workers=workers,
                   parent_cpu_seconds=usage.ru_utime+usage.ru_stime,
                   workers_cpu_seconds=workers_usage.ru_utime+workers_usage.ru_stime,
                   parent_peak_RSS_bytes=usage.ru_maxrss,
                   largest_reaped_child_peak_RSS_bytes=workers_usage.ru_maxrss)
    save(run / "STAGE_A_FREEZE.json", receipt)
    (run / "STAGE_A_FREEZE.json").chmod(0o400)
    print(json.dumps({k: receipt[k] for k in ("stage_a_features_sha256", "stage_a_zip_bytes", "counts", "wall_seconds")},
                     ensure_ascii=False), flush=True)


if __name__ == "__main__":
    cli = ArgumentParser()
    cli.add_argument("run", type=Path)
    cli.add_argument("--workers", type=int, default=12)
    cli.add_argument("--canary", type=int, default=0)
    opts = cli.parse_args()
    if not (1 <= opts.workers <= 14 and opts.canary >= 0):
        cli.error("invalid resource options")
    main(opts.run.resolve(), opts.workers, opts.canary)
