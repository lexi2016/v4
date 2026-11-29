"""Single-attempt ACT-083-02 entry point. Use --synthetic-only for no real input access."""
import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import resource
import shutil
import subprocess
import sys
from threading import Event, Thread
from time import monotonic
import traceback
from zoneinfo import ZoneInfo

for _name in ("OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_name] = "1"

import numpy as np

from act83_contracts import (BLOCK, COMMON_START, CUTOFF, INDEX, REPS, ROOT, SEED, SOURCES,
                       EvidenceIO, admitted, attest_market_inputs, decode_frozen_legacy, read_market, require)
from features import HYST, RAW, build_features, switch_receipts
from statistics83 import (MAIN_KEYS, M, attach_legacy_outcomes, attach_live_outcomes, cell_id,
                          cross_resample, decide, diagnostics, form_groups, inference, per_cell, prepare_events)

ACTION = "ACT-083-02-R1"
ORIGINAL_ACTION = "ACT-083-02"
REPORT = "ACT083_02_R1_DEV40_ZERO_FIT_DIAGNOSTIC_REPORT_20261129.json"
SUMMARY = "ACT083_02_R1_DEV40_ZERO_FIT_DIAGNOSTIC_SUMMARY_20261129.md"
ORIGINAL_REPORT = "ACT083_02_DEV40_ZERO_FIT_DIAGNOSTIC_REPORT_20261129.json"
ORIGINAL_SUMMARY = "ACT083_02_DEV40_ZERO_FIT_DIAGNOSTIC_SUMMARY_20261129.md"
OUTPUT_DIR = ROOT / "result"
ATTEMPT = OUTPUT_DIR / "R1_SINGLE_ATTEMPT_STARTED.json"
DISPATCH = {
    "path": ROOT.parent / "ACT083_02_R1_DISPATCH_CANONICAL.txt",
    "drive_id": "1wWJndh4LJppSK61t3UM3KAZxlVOvuT-b9_MMLueefhM",
    "drive_revision": "AHj4eMTmbch4uoBPywVXmvqce-wzmFX5rt8Rp6w0x4fKDA_9kbK7jQ7xL82GHvY6gSvfR7ya2OeNmFzUqCv_4Cmu8w-sObpTXX4P7Jkzus0",
    "bytes": 4012,
    "sha256": "33e6c0b96c4d578a77cd2429bf9fe7ca29040792fedda2db80f3c668feba9f47",
}
ORIGINAL_DELIVERY = {
    "report": (ORIGINAL_REPORT, "1m9W-9pWf6CCuxkU55KRZq3IFc0NIsUh9", 24114,
               "236fe7ab3ea2b21e58c39923452c9b9f53c442f518f6113d1d8f9b224f1cf167"),
    "summary": (ORIGINAL_SUMMARY, "1vVOMvoyqLERRocCHEtU-bV18JWFO4uy8", 1898,
                "5b5c023914457a9254b9a002918fd9bc03e62bf475e73cb736a50da4c9998b01"),
}
ORIGINAL_LOCAL = {
    "pre_outcome_gate": ("runner", "H1-H3-H11 exact input gate", False, 13173,
                         "66624b3d7237ecd9ca445493ac6541d83eb1b05d1faeceae6c79343b5af77655"),
    "worker_bootstrap": ("runner_gate_recovery", "all 40 shared bootstrap cells", True, 16503,
                         "591cffb56e3d6c40716693a44709aec5f31482b6456aa7c71b4285b68a91c4f3"),
}
GOVERNANCE = dict(FIT=0, tune=0, training=0, FIT_ALLOWED=False, NO_GO=True, RESEARCH_ONLY=True,
                  production_allowed=False, orders=0, orders_sent=False, buy_gate_updated=False,
                  V21_read_only=True, P5_15="0/0/0/0", SEALED_OOT_V2_TOUCH=0, KEY_LEAK=0,
                  DEV_BACKFLOW=0, SOURCE_ANSWERS_MODIFIED=0, PIT="CANNOT_CONFIRM",
                  cutoff_inclusive=CUTOFF, large_input_downloads=0, large_input_uploads=0,
                  raw_OHLCV_duplicate_materialization=0)
NUMERICAL_STAGES = ("D-only features", "outcome-free mother event registry", "single live reference outcomes",
                    "all 40 shared bootstrap cells", "audit aggregates and frozen order verdict")
SCRIPT_FILES = ("act83_contracts.py", "features.py", "statistics83.py", "run83.py", "selftest83.py")


def timestamp():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="milliseconds")


def encoder(value):
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()


def exclusive_write(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def freeze_source_manifest(audit, expected):
    manifest = {x: sha256(audit.read(ROOT / x)).hexdigest() for x in SCRIPT_FILES}
    pin = json.loads(audit.read(expected))
    require(manifest == pin["source_sha256"], "reviewed source hashes drifted before run")
    return manifest


def r1_execution_lineage(audit):
    """Admit the explicitly authorized R1 while retaining both historical processes."""
    dispatch = {**DISPATCH, "path": str(DISPATCH["path"])}
    audit.file("R1 dispatch canonical UTF-8", dispatch["path"], dispatch["sha256"], dispatch["bytes"])
    delivered, local = {}, {}
    for label, (filename, file_id, size, pin) in ORIGINAL_DELIVERY.items():
        path = ROOT.parent / "fail_stop_delivery" / filename
        raw = audit.file(f"original Drive FAIL_STOP {label}", path, pin, size)
        delivered[label] = {"drive_file_id": file_id, "sha256": pin, "bytes": size, "path": str(path)}
        if label == "report":
            prior = json.loads(raw)
            require(prior["action"] == ORIGINAL_ACTION and prior["status"] == "FAIL_STOP"
                    and prior["failed_stage"] == "all 40 shared bootstrap cells"
                    and prior["ACT083_02_EXECUTED"] is False
                    and prior["live_outcomes_were_attempted"] is True
                    and prior["final_statistics"]["published_return_rows"] == 0,
                    "original delivery report state differs from the R1 authorization")
    for label, (directory, stage, attempted, size, pin) in ORIGINAL_LOCAL.items():
        path = ROOT.parent / directory / "result" / ORIGINAL_REPORT
        prior = json.loads(audit.file(f"original local {label} failure", path, pin, size))
        require(prior["action"] == ORIGINAL_ACTION and prior["status"] == "FAIL_STOP"
                and prior["failed_stage"] == stage and prior["ACT083_02_EXECUTED"] is False
                and prior["live_outcomes_were_attempted"] is attempted,
                "original local attempts do not match the retained failure chain")
        local[label] = {"path": str(path), "sha256": pin, "bytes": size, "failed_stage": stage,
                        "live_outcomes_were_attempted": attempted, "ACT083_02_EXECUTED": False}
    return {"R1_dispatch": dispatch, "original_Drive_FAIL_STOP_anchors": delivered,
            "original_local_attempts": local, "original_ACT083_02_EXECUTED": False,
            "original_real_outcome_attempts": 1, "original_published_return_rows": 0}


class Clock:
    def __init__(self):
        self.start = monotonic()
        self.started_at = timestamp()
        self.record = {}

    @contextmanager
    def stage(self, label):
        start = monotonic()
        try:
            yield
        except Exception:
            self.record[label] = dict(wall_seconds=monotonic() - start, status="FAIL")
            raise
        self.record[label] = dict(wall_seconds=monotonic() - start, status="PASS")
        print(f"{label}: {self.record[label]['wall_seconds']:.3f} s", file=sys.stderr, flush=True)


class MemoryMonitor:
    """Sample the process-tree RSS as a distinct metric from each exact rusage high-water mark."""
    def __init__(self):
        self.stop = Event()
        self.peak_bytes = 0
        self.samples = 0
        self.failures = 0
        self.thread = Thread(target=self._track, daemon=True)

    def _track(self):
        while not self.stop.is_set():
            try:
                out = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,rss="],
                                     capture_output=True, text=True, timeout=2, check=True).stdout
                table = [tuple(map(int, x.split())) for x in out.splitlines() if x.strip()]
                found = {os.getpid()}
                while True:
                    expanded = found | {pid for pid, ppid, _ in table if ppid in found}
                    if expanded == found:
                        break
                    found = expanded
                self.peak_bytes = max(self.peak_bytes, 1024 * sum(rss for pid, _, rss in table if pid in found))
                self.samples += 1
            except (ValueError, OSError, subprocess.SubprocessError):
                self.failures += 1
            self.stop.wait(0.25)

    def start(self):
        self.thread.start()

    def finish(self):
        self.stop.set()
        self.thread.join(timeout=3)


def _system_snapshot():
    def get(args):
        try:
            return subprocess.run(args, capture_output=True, text=True, check=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None

    pressure = get(["/usr/bin/memory_pressure", "-Q"])
    free = next((x for x in (pressure or "").splitlines() if "free percentage" in x), None)
    cpu, ram = get(["/usr/sbin/sysctl", "-n", "hw.ncpu"]), get(["/usr/sbin/sysctl", "-n", "hw.memsize"])
    return dict(host_cpu_logical=int(cpu) if cpu else os.cpu_count(), host_ram_bytes=int(ram) if ram else None,
                system_memory_pressure_free_percentage_line=free,
                destination_disk_available_bytes=shutil.disk_usage(ROOT).free,
                load_average=list(os.getloadavg()),
                CPU_and_RAM_model=platform.machine(), OS=platform.platform())


def compute_receipt(clock, audit, monitor, sys_snapshot, workers, shard_receipts, marker_bytes):
    r = resource.getrusage(resource.RUSAGE_SELF)
    k = resource.getrusage(resource.RUSAGE_CHILDREN)
    rss_multiplier = 1 if sys.platform == "darwin" else 1024
    elapsed = monotonic() - clock.start
    cpu_total = r.ru_utime + r.ru_stime + k.ru_utime + k.ru_stime
    core_count = sys_snapshot["host_cpu_logical"]
    return dict(started_at_Asia_Shanghai=clock.started_at, compute_usage_sampled_at_before_result_seal_Asia_Shanghai=timestamp(),
                wall_seconds_before_result_seal=elapsed,
                effective_numeric_stages_wall_seconds=sum(clock.record[s]["wall_seconds"] for s in NUMERICAL_STAGES
                                                         if s in clock.record and clock.record[s]["status"] == "PASS"),
                stages=clock.record, python=sys.version.split()[0], python_executable=sys.executable,
                numpy=np.__version__, host=sys_snapshot, configured_pool_processes=workers,
                observed_worker_processes=len({i["pid"] for i in shard_receipts}),
                per_shard_actual=shard_receipts, math_threads_per_process=1,
                parent_user_CPU_seconds=r.ru_utime, parent_system_CPU_seconds=r.ru_stime,
                waited_child_user_CPU_seconds=k.ru_utime, waited_child_system_CPU_seconds=k.ru_stime,
                bootstrap_worker_shard_user_CPU_seconds=sum(i["user_seconds"] for i in shard_receipts),
                bootstrap_worker_shard_system_CPU_seconds=sum(i["system_seconds"] for i in shard_receipts),
                total_parent_plus_waited_child_CPU_seconds=cpu_total,
                average_logical_core_equivalents=cpu_total / elapsed,
                average_fraction_of_host_logical_CPU_capacity=cpu_total / elapsed / core_count if core_count else None,
                parent_peak_RSS_bytes=r.ru_maxrss * rss_multiplier,
                largest_observed_bootstrap_worker_peak_RSS_bytes=max(
                    (x["peak_RSS_raw"] * rss_multiplier for x in shard_receipts), default=None),
                sampled_concurrent_process_tree_peak_RSS_bytes=monitor.peak_bytes or None,
                process_tree_RSS_sample_interval_seconds=0.25, RSS_samples=monitor.samples,
                RSS_sampling_failures=monitor.failures,
                RSS_scope="individual getrusage high-water marks; tree is sum of sampled ps RSS, shared pages may be double-counted",
                bytes_read_logical_total=sum(audit.bytes.values()), bytes_read_logical_by_source=audit.bytes,
                bytes_read_scope="explicit payload reads plus decompressed member bytes; excludes OS/library reads",
                bytes_written_logical_including_result_marker=marker_bytes,
                bytes_written_scope="this process's result files and persistent attempt marker; excludes logs and framework",
                device_IO_bytes="CANNOT_CONFIRM", no_fit_no_tuning_no_training=True)


def compact_state_journal(data):
    days, _, rows, branch, *_ = data
    return dict(fields=["D", "raw_state", "candidate_state", "streak", "confirmed_state",
                        "stale_flag", "unknown_reason", "raw_M5_branch"],
                entries=[[d, *r, b] for d, r, b in zip(days, rows, branch, strict=True)],
                scope="valid SSE sessions only; state and audit values without quote fields")


def markdown(report):
    lines = [f"# PFT V4 · {ACTION} 单次 0-FIT 诊断", "", f"**程序裁决 {report['status']}**", "",
             f"唯一主检验为 `STATE_HYSTERESIS_3D × {COMMON_START}~{CUTOFF} × T+10 × L1/L2 共40格`。",
             "FIT=0，调参=0，训练=0，V2.1 冻结只读，P5.15=0/0/0/0，SEALED_OOT_V2_TOUCH=0，PIT=CANNOT_CONFIRM，NO_GO。",
             "固定开发集描述性研究，参考成交路径未验证真实可成交性。",
             ""]
    if report["status"] == "FAIL_STOP":
        lines.extend(["## 阻断", "", f"- 阶段 {report.get('failed_stage')}", f"- 错误 {report['error']}",
                      "- 程序未发布收益或统计裁决。", ""])
    else:
        m = report["results"]
        d = report["decision"]
        b = report["cross_resampling"]
        f = m["mother_event_registry"]
        v = m["legacy_V21"]
        scopes = report["state_switches"]
        common = scopes["common_window"]["new"]
        full = scopes["old_comparable_full_history"]["new"]
        ratio = lambda x: "不可判" if x is None else f"{x:.2%}"
        lines.extend(["## 状态与实耗", "",
            f"- 共同窗母事件 {f['common_window_n']:,}，全史 {f['full_history_n']:,}。L1 与 L2 共用同一母事件身份。",
            f"- 共同窗 ≤5 日短往返占比为 RAW {ratio(common[RAW]['short_round_trip_ratio'])}，HYST {ratio(common[HYST]['short_round_trip_ratio'])}。全史辅助对照分别为 {ratio(full[RAW]['short_round_trip_ratio'])} 和 {ratio(full[HYST]['short_round_trip_ratio'])}。",
            f"- 足量格 {d['enough_cells_n']}，通过全部八项的格 {len(d['all_eight_cells'])}，所有足量格剔除前三贡献股后均可判且非正={d['all_enough_post_exclusion_nonpositive_and_decidable']}。",
            f"- 固定种子 {b['seed']}，B={b['B']}，股票簇与 {b['block_sessions']} 日市场移动块独立重抽样，40 格共用索引。",
            "", "## 主检验 40 格", "",
            "| 层 | 市场态 | 分组 | T+10可见/总数 | 股数 | 均值 | 去前三均值 | 尾跌上界 | BY q | 检验 |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---|"])
        for c in m["L1_L2_main"]:
            t = c["cross_resampling"]
            lines.append(f"| {c['layer']} | {c['market_state']} | {c['stratum']} | {c['observed_n']}/{c['total_n']} | "
                         f"{c['t10_stocks']} | {ratio(c['mean'])} | {ratio(c['after_top3_exclusion']['mean'])} | "
                         f"{ratio(c['standard_tail']['conservative_upper_bound'])} | {t['BY_q']:.4f} | {t['status']} |")
        q = v["frozen_overall"]
        cs = v["common_support"]["stock_D_HYST_state"]["shared_keys"]
        lines.extend(["", "## V2.1 冻结只读对照", "",
            f"- 原账本 {v['original_all_n']} 笔，T+10 可见 {v['original_T10_visible_n']} 笔，{v['distinct_stocks']} 股，映射守恒。T+10 净均值 {ratio(q['mean'])}，标准尾跌下界 {ratio(q['standard_tail']['lower_bound'])}，保守上界 {ratio(q['standard_tail']['conservative_upper_bound'])}。",
            f"- 同股票、D 日、HYST 态共享支持 {cs} 个键。原入场、退出、冷却路径保持原值。上证采用相同实际起止日，现金为零。",
            "- DEV40 为既有冻结前复权档案，版本日期 2026-11-26。归档缺少独立逐日因子断点证据，历史断点可识别性为 CANNOT_CONFIRM。",
            "- RAW、全史、其他收益期限、M5 分支、L3/L4、绝对下跌护栏与逐格独立冷却为辅助披露。",
            ""])
    if report["R1_execution_lineage"] is not None:
        previous = report["R1_execution_lineage"]["original_Drive_FAIL_STOP_anchors"]
        accounting = report["real_outcome_execution_accounting"]
        lines.extend(["## 冻结回执承接", "",
            f"- 前次 FAIL_STOP 报告 Drive ID {previous['report']['drive_file_id']}，摘要 Drive ID {previous['summary']['drive_file_id']}。两份本地原件已按派工单的精确字节数和 SHA-256 核验。",
            f"- 前次公开收益行 {accounting['original_published_return_rows']}。本次 R1 的真实收益阶段启动 {accounting['R1_outcome_attempts']} 次，完成诊断 {accounting['completed_unique_R1_diagnostics']} 次。", ""])
    c = report["compute_usage"]
    lines.extend(["## 本地算力和清理回执", "",
        f"- 封装前壁钟 {c['wall_seconds_before_result_seal']:.3f} 秒，有效数值计算 {c['effective_numeric_stages_wall_seconds']:.3f} 秒。",
        f"- 本进程与已等待子进程共用 CPU {c['total_parent_plus_waited_child_CPU_seconds']:.3f} 秒，平均 {c['average_logical_core_equivalents']:.3f} 核，实际重抽样进程 {c['observed_worker_processes']} 个。",
        f"- 主进程峰值 RSS {c['parent_peak_RSS_bytes']:,} 字节，逻辑输入 {c['bytes_read_logical_total']:,} 字节，逻辑写入 {c['bytes_written_logical_including_result_marker']:,} 字节。物理设备 I/O 未取得。",
        "- 中间计算留在内存。交付写入采用同目录原子改名；成功写入后的本批临时文件数为 0。运行凭据、源版本与失败证据按原边界保留。",
        ""])
    return "\n".join(lines).encode()


def seal_result(report):
    usage = report["compute_usage"]
    marker = usage["bytes_written_logical_including_result_marker"]
    total = marker
    for _ in range(8):
        usage["bytes_written_logical_including_result_marker"] = total
        raw, note = encoder(report), markdown(report)
        candidate = marker + len(raw) + len(note)
        if candidate == total:
            break
        total = candidate
    else:
        raise ValueError("encoded byte ledger did not converge")
    require(len(raw) <= 8_500_000 and len(note) <= 30_000,
            "encoded output size is not stable or exceeds delivery ceilings")
    temp_report = OUTPUT_DIR / f".{REPORT}.pending"
    temp_summary = OUTPUT_DIR / f".{SUMMARY}.pending"
    exclusive_write(temp_report, raw)
    exclusive_write(temp_summary, note)
    os.replace(temp_report, OUTPUT_DIR / REPORT)
    os.replace(temp_summary, OUTPUT_DIR / SUMMARY)
    require(not temp_report.exists() and not temp_summary.exists(), "atomic delivery staging files remain")
    return (len(raw), sha256(raw).hexdigest()), (len(note), sha256(note).hexdigest())


def execute(workers, manifest):
    from selftest83 import run_synthetic

    clock, audit = Clock(), EvidenceIO()
    worker_receipts = []
    lineage = None
    sys_snapshot = _system_snapshot()
    OUTPUT_DIR.mkdir(mode=0o700, exist_ok=True)
    marker = encoder(dict(action=ACTION, started_at=clock.started_at, R1_runner_process_attempt_locked=True,
                         pid=os.getpid(), marker_version=1, configured_workers=workers,
                         R1_dispatch_canonical_sha256=DISPATCH["sha256"]))
    exclusive_write(ATTEMPT, marker)
    monitor = MemoryMonitor()
    monitor.start()

    report = dict(action=ACTION, research_status="FROZEN_EXPLORATORY_DESCRIPTIVE_AUDIT", governance=GOVERNANCE,
                  one_live_attempt_marker=str(ATTEMPT), unique_primary_design={"mode": HYST, "start": COMMON_START,
                    "end": CUTOFF, "horizon": 10, "L1_cells": 20, "L2_cells": 20, "M": M, "seed": SEED,
                    "block": BLOCK, "B": REPS})
    try:
        with clock.stage("signoff and frozen synthetic evidence"):
            report["runner_source_sha256"] = freeze_source_manifest(audit, manifest)
            lineage = r1_execution_lineage(audit)
            r2 = admitted(audit)
            report["frozen_source_references"] = json.loads(audit.read(SOURCES / "SOURCE_REFERENCES.json"))
            report["01B_R2_existing_synthetic_results"] = r2["synthetic"]
            report["writer_candidate_synthetic_results"] = run_synthetic(audit, r2)
        with clock.stage("H1-H3-H11 exact input gate"):
            members, encoded_legacy, volume, ix, pins, adj, engine, evaluation, transitive = attest_market_inputs(audit, r2)
            chains, source_rows = read_market(audit, members, volume, ix, pins, engine)
            report["pinned_member_rows_through_cutoff"] = source_rows
            report["frozen_transitive_reader"] = transitive
            report["QFQ_adjustment_basis"] = adj
            report["source_csv_column_signatures"] = {"/".join(k): n for k, n in
                Counter(tuple(v) for v in audit.member_columns.values()).items()}
            report["custody_zero_overlap"] = r2["custody_zero_overlap"]
            require(max(v["last"] for v in source_rows.values()) <= CUTOFF, "source reading extended cutoff")
            legacy = decode_frozen_legacy(encoded_legacy, set(chains) - {INDEX})
            report["H1_H2_H3_H11"] = {k: "PASS" for k in ("H1", "H2", "H3", "H11")}
            report["original_operators_reexecuted"] = 0
        with clock.stage("D-only features"):
            data = build_features(chains, engine)
            days, codes = data[:2]
            first_dev = min(chains[c].days[0] for c in codes)
            report["calendar"] = dict(day=DAYS_DEFINITION, stock_Kline="frozen valid positive OHLCV observed stock bars",
                effective_market_dates=len(days), effective_market_first=days[0], effective_market_last=days[-1],
                original_union_scope_comparator_first_stock_Kline=first_dev,
                numeric_read_inclusive_cutoff=CUTOFF, future_numeric_rows_decoded=0)
            report["state_switches"] = switch_receipts(days, data[2], first_dev, engine, *data[-3:])
            report["state_switch_basis"] = {
                "verdict_scope": "common_window",
                "calendar_difference": "Published S2B-07 used the index/stock raw-date union with MARKET_MISSING barriers; new contract uses valid SSE sessions.",
                "old_comparator_source": "Outcome-free projection from the pinned raw state and confirmation functions over the effective SSE calendar, original daily logs unavailable within the allowed pointer.",
                "published_S2B07_union_reference_not_directly_compared": {"SWITCH_RAW": [981, 476], "SWITCH_2D_CONFIRM": [671, 190]},
                "ratio_rule": "Effective direct regime changes (ignore legacy UNCONFIRMED_PAUSE, reset across invalid/UNKNOWN), exact A→B→A run starts within 5 effective market sessions.",
            }
            report["daily_causal_state_audit"] = compact_state_journal(data)
        with clock.stage("outcome-free mother event registry"):
            mothers, candidates, independent, label = prepare_events(chains, data, legacy, engine)
            common = [r for r in mothers if r["D"] >= COMMON_START]
            groups = form_groups(common, HYST)
            require(len(set(r["id"] for r in mothers)) == len(mothers), "mother event registry repeats keys")
            mapped = attach_legacy_outcomes(legacy, chains, label)
        with clock.stage("single live reference outcomes"):
            evaluated_n, maximum_end = attach_live_outcomes(mothers, independent, chains, days, evaluation)
            require(maximum_end is None or maximum_end <= CUTOFF, "matured outcome breached cutoff")
            report["total_distinct_ACT083_live_prices_to_path_events"] = evaluated_n
            report["actual_maximum_forward_observed_date"] = maximum_end
        with clock.stage("all 40 shared bootstrap cells"):
            reps, evidence, worker_receipts = cross_resample(groups, days, codes, workers)
            report["cross_resampling"] = evidence
        with clock.stage("audit aggregates and frozen order verdict"):
            table = [dict(cell_id=cell_id(key), layer=key[0], market_state=key[1], stratum=key[2],
                          **per_cell(groups[key], days, evaluation)) for key in MAIN_KEYS]
            inference(table, reps)
            short = report["state_switches"]["common_window"]["new"][HYST]["short_round_trip_ratio"]
            report["decision"] = decide(table, short)
            report["results"] = diagnostics(mothers, common, len(candidates), independent, mapped, data,
                                            days, codes, evaluation, table)
            report["status"] = report["decision"]["status"]
            report["ACT083_02_EXECUTED"] = True
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        result_may_started = "single live reference outcomes" in clock.record
        report = dict(action=ACTION, status="FAIL_STOP", governance=GOVERNANCE,
                      one_live_attempt_marker=str(ATTEMPT), error=f"{type(exc).__name__}: {exc}",
                      failed_stage=next((k for k, v in clock.record.items() if v["status"] == "FAIL"), "CANNOT_CONFIRM"),
                      live_outcomes_were_attempted=result_may_started, ACT083_02_EXECUTED=False)
    monitor.finish()
    report["R1_execution_lineage"] = lineage
    report["live_outcomes_were_attempted"] = "single live reference outcomes" in clock.record
    report["ACT083_02_R1_EXECUTED"] = report.pop("ACT083_02_EXECUTED")
    report["real_outcome_execution_accounting"] = {
        "original_action_outcome_attempts": lineage["original_real_outcome_attempts"] if lineage else None,
        "R1_outcome_attempts": int(report["live_outcomes_were_attempted"]),
        "completed_unique_R1_diagnostics": int(report["ACT083_02_R1_EXECUTED"]),
        "original_published_return_rows": lineage["original_published_return_rows"] if lineage else None,
        "R1_published_primary_cells": len(report["results"]["L1_L2_main"]) if report["ACT083_02_R1_EXECUTED"] else 0,
    }
    report["attestation"] = audit.attestations
    report["compute_usage"] = compute_receipt(clock, audit, monitor, sys_snapshot, workers, worker_receipts, len(marker))
    report["temporary_cleanup"] = {
        "temporary_market_data_or_indexes_written": 0,
        "atomic_staging_paths": [str(OUTPUT_DIR / f".{name}.pending") for name in (REPORT, SUMMARY)],
        "status": "PUBLISHED_BY_RENAME_AND_PATHS_CHECKED_ABSENT_BEFORE_EXIT",
        "remaining_temporary_file_n": 0,
        "retained_evidence": [str(ATTEMPT)],
    }
    artifacts = seal_result(report)
    print(json.dumps(dict(status=report["status"], files=dict(zip((REPORT, SUMMARY), artifacts, strict=True))), ensure_ascii=False))
    return 1 if report["status"] == "FAIL_STOP" else 0


DAYS_DEFINITION = "effective SSE 000001.SH sessions only, positive complete OHLC, positive volume; no quote interpolation"


def main():
    parser = argparse.ArgumentParser()
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--synthetic-only", action="store_true")
    choice.add_argument("--execute-once", action="store_true")
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--source-manifest", type=Path, default=ROOT / "WRITER_SOURCE_MANIFEST.json")
    args = parser.parse_args()
    if args.synthetic_only:
        from selftest83 import run_synthetic
        print(json.dumps(run_synthetic(), ensure_ascii=False))
        return 0
    require(2 <= args.workers <= min(os.cpu_count() or 2, REPS), "multi-core process budget outside measured host")
    return execute(args.workers, args.source_manifest)


if __name__ == "__main__":
    raise SystemExit(main())
