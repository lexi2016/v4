"""Start Y exactly once after Stage A, persist QA checkpoint, and package results."""
from argparse import ArgumentParser
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from resource import RUSAGE_CHILDREN, RUSAGE_SELF, getrusage
from zipfile import ZIP_DEFLATED, ZipFile
import json
import os
import sys
import time

import numpy as np

from bound import (FEATURE_DTYPE, GUARDS, HORIZONS, WY_LABELS, file_sha, json_bytes, load_frozen,
                   now, profile, save)
from qa import schedule
from stage_b import CAUSES, Tally, endpoint, evaluate, init
from stats import main_descriptive, main_primary, holm, tail

SOURCE = Path(__file__).resolve().parent
CORE = {
    "primary": "ACT081_PRIMARY_HYPOTHESES_RESULTS.json",
    "descriptive": "ACT081_DESCRIPTIVE_SLICES.json",
    "receipt": "ACT081_DENOMINATOR_AND_QA_RECEIPT.json",
    "summary": "ACT081_EXECUTIVE_SUMMARY.md",
    "manifest": "ACT081_PACKAGE_MANIFEST.json",
}


def verify_mechanisms():
    assert holm({"a": .01, "b": .03, "c": .025, "d": .04}) == {"a":.04, "c":.07500000000000001, "b":.07500000000000001, "d":.07500000000000001}
    t = tail(np.arange(21., dtype=float))
    assert np.isclose(t["ES05"], .05/1.05) and np.isclose(t["equivalent_days"],1.05)
    price = np.array([10., 10., 12., 13., 14., 15.])
    present = np.ones(6, bool)
    action = np.zeros(6, bool)
    proxy = np.zeros(6, bool)
    c, y, m, _, _ = endpoint(np.array([0,4]), 2, price, price, price, price, price-.1, action, present, proxy)
    assert c.tolist() == [0,1] and np.isclose(y[0],.198) and np.isclose(m[0],-.01) and np.isnan(y[1])
    present[1] = False
    action[2] = True
    c, *_ = endpoint(np.array([0]), 2, price, price, price, price, price, action, present, proxy)
    assert c.tolist() == [2]
    present[1] = True
    c, *_ = endpoint(np.array([0]), 2, price, price, price, price, price, action, present, proxy)
    assert c.tolist() == [4]
    return ["Holm order", "fractional ES05", "endpoint cost and censor", "MAE", "entry priority", "action priority"]


def rows_from_frozen(z, entries, metadata):
    for e, led in zip(entries, metadata["source_ledger"], strict=True):
        code = e["code"]
        if led["code"] != code:
            raise ValueError("frozen A source order mismatch")
        data = z.read(code + ".NPY")
        if sha256(data).hexdigest() != led["feature_member_sha256"]:
            raise ValueError("frozen A feature member changed")
        rows = np.load(BytesIO(data), allow_pickle=False)
        if rows.dtype != FEATURE_DTYPE or len(rows) != led["counts"]["BASE_50M"]:
            raise ValueError("frozen A dtype or denominator mismatch")
        yield e, rows, led["raw_prefix_sha256"]


def render_summary(primary, run_metrics):
    def pp(x):
        return "不可估" if x is None else f"{100*x:+.5f}%"
    def pv(x):
        return "不可估" if x is None else f"{x:.7g}"
    lines = ["# ACT-081 样本内后验经济性研究",
              "", f"三态裁决 **{primary['decision']}**。本轮主期限为 T+5，往返成本 0.20%。",
              "", "| 假说 | 绝对净均值 | 同日增量均值 | 年度双正 | Holm p 绝对 / 增量 | ES05 事件 / 对照 |",
              "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for hypothesis in ("H1", "H2"):
        r = primary[hypothesis]
        lines.append(f"| {hypothesis} | {pp(r['absolute_net_mean'])} | {pp(r['matched_increment_mean'])} | "
                     f"{r['annual_double_positive_years']}/5 | "
                     f"{pv(r['hac']['absolute']['holm_p'])} / {pv(r['hac']['increment']['holm_p'])} | "
                     f"{pp(r['matched_event_tail']['ES05'])} / {pp(r['matched_control_tail']['ES05'])} |")
    lines += ["", "主族只包含 H1 与 H2 的 T+5 绝对和同日增量检验。按桂历完整 1,826 日计算单侧 Newey–West HAC，"
              "以 Bartlett 核、lag 5 与四项 Holm 校正。周末、节假日及缺失经济回报的日期对影响函数贡献为零。",
              "", "Stage A 先按股逐条读取锁定的 32 B 原始记录并冻结 D-only 特征；Stage B 验签后另进程计算结果。",
              f"Stage A SHA-256 `{run_metrics['stage_a']['stage_a_features_sha256']}`。",
              "", "样本内研究，历史 PIT 状态为 CANNOT_CONFIRM。T+2/T+10、原始 B2、广度及周线 W/Y 仅作描述统计。",
              "", "2024+ 日期头探测 0 次、2024+ 行情读取 0 B，S_FIT=0，B_FIT=0。"]
    return "\n".join(lines).replace("桂历","公历")+"\n"


def write_package(run, state, boundaries, stage_a, result, description, receipt):
    out = run / "delivery"
    out.mkdir()
    save(out / CORE["primary"], result)
    save(out / CORE["descriptive"], description)
    save(out / CORE["receipt"], receipt)
    (out / CORE["summary"]).write_text(render_summary(result, receipt), encoding="utf-8")
    prereg = json.loads((run / "PREOUTCOME_FREEZE.json").read_bytes())
    drive = json.loads((run / "DRIVE_FROZEN_REVISIONS.json").read_bytes())
    files = {name: (out / name).read_bytes() for name in CORE.values() if name != CORE["manifest"]}
    for name in sorted(set(prereg["implementation_sha256"]) | set(boundaries["implementation_sha256"])):
        files["code/" + name] = (SOURCE / name).read_bytes()
    files["execution/PREOUTCOME_FREEZE.json"] = (run / "PREOUTCOME_FREEZE.json").read_bytes()
    files["execution/STAGE_B_IMPLEMENTATION_FREEZE.json"] = (run / "STAGE_B_IMPLEMENTATION_FREEZE.json").read_bytes()
    manifest = dict(task="ACT081", state=result["decision"], guards=GUARDS, pins=state["pins"],
                    drive_ids=[d["id"] for d in drive], drive_projection_sha256=prereg["drive_projection_sha256"],
                    stage_a_features_sha256=stage_a["stage_a_features_sha256"], stage_a_sealed_wall_time=stage_a["sealed_wall_time"],
                    stage_b_started_wall_time=receipt["stage_b"]["started_wall_time"],
                    execution="Python 3.14, NumPy; run_a.py then run_b.py under read-bounded macOS profiles",
                    delivery_scope="paired independent QA, aggregate results and minimal verifier; full Stage A feature projection retained locally only",
                    members={k:dict(bytes=len(v),sha256=sha256(v).hexdigest()) for k,v in files.items()})
    save(out / CORE["manifest"], manifest)
    files[CORE["manifest"]] = (out / CORE["manifest"]).read_bytes()
    zip_path = run / "ACT081_IS_OUTCOME_EVALUATION_PACK_20261130.zip"
    with ZipFile(zip_path, "x", compression=ZIP_DEFLATED, compresslevel=9) as z:
        for name, data in files.items():
            z.writestr(name, data)
    if zip_path.stat().st_size > 9_000_000:
        raise ValueError("package size gate failed")
    with ZipFile(zip_path) as z:
        assert not z.testzip() and set(z.namelist()) == set(files)
        assert all(sha256(z.read(n)).hexdigest() == sha256(v).hexdigest() for n,v in files.items())
    compact = {"decision":result["decision"],"zip":str(zip_path), "bytes":zip_path.stat().st_size,"sha256":file_sha(zip_path),
               "stage_a_features_sha256":stage_a["stage_a_features_sha256"]}
    for key in ("H1", "H2"):
        row = result[key]
        compact[key] = dict(absolute_net_mean=row["absolute_net_mean"], matched_increment_mean=row["matched_increment_mean"],
                            annual_double_positive_years=row["annual_double_positive_years"],
                            holm_absolute=row["hac"]["absolute"]["holm_p"], holm_increment=row["hac"]["increment"]["holm_p"],
                            paired_dates=row["coverage"]["paired_dates"])
    save(run / "LOCAL_ZIP_RECEIPT.json", compact)
    print(json.dumps(compact, ensure_ascii=False), flush=True)


def main(run, workers):
    kickoff = time.monotonic()
    boundaries = json.loads((run / "STAGE_B_IMPLEMENTATION_FREEZE.json").read_bytes())
    if any(file_sha(SOURCE / f) != expected for f,expected in boundaries["implementation_sha256"].items()):
        raise ValueError("Stage B implementation changed after registration")
    state = load_frozen(run)
    probes = profile(run, "B")
    mechanisms = verify_mechanisms()
    stage_a_path = run / "STAGE_A_FEATURES.zip"
    stage_a = json.loads((run / "STAGE_A_FREEZE.json").read_bytes())
    if (stage_a_path.stat().st_mode & 0o222 or not stage_a["stage_a_features_sha256"] == file_sha(stage_a_path)
            or stage_a["stage_a_outcome_computations"] != 0 or stage_a["denominator_failures"] != 0
            or stage_a["pid"] == os.getpid() or state["pins"] != boundaries["pinned_inputs"]):
        raise ValueError("separate immutable Stage A checkpoint required")
    rnd, stress = schedule(state["dates"])
    samples = sorted(rnd + stress)
    tally = Tally(len(state["dates"]), len(samples))
    with ZipFile(stage_a_path) as frozen:
        metadata = json.loads(frozen.read("FROZEN_A_METADATA.JSON"))
        if metadata["dates"] != state["dates"] or metadata["pins"] != state["pins"]:
            raise ValueError("frozen A cohort or source pin mismatch")
        started = now()
        save(run / "STAGE_B_ONE_OFFICIAL_ATTEMPT.json", {"wall_started":started, "pid":os.getpid(), "worker_count":workers,
                                                         "verified_stage_a_features_sha256":stage_a["stage_a_features_sha256"]})
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("fork"), initializer=init, initargs=(state, samples)) as pool:
            for i, observed in enumerate(pool.map(evaluate, rows_from_frozen(frozen, state["entries"], metadata), chunksize=1,
                                                  buffersize=workers*2), 1):
                tally.add(observed)
                if i % 500 == 0:
                    print(f"Stage B frozen cohorts {i}/{len(state['entries'])} | {time.monotonic()-kickoff:.1f}s", flush=True)
    audit = tally.check(np.array(metadata["denominator_by_d"]), samples)
    if audit["native_prefix_bytes_stage_b"] != stage_a["stage_a_native_prefix_bytes"]:
        raise ValueError("Stage A and B raw read byte sums differed")
    np.savez_compressed(run / "POST_OUTCOME_TALLY.npz", causes=tally.causes, net=tally.net, mae=tally.mae, mae_count=tally.mae_count,
                        proxies=tally.proxies, wy_coverage=tally.wy_coverage, denominator=tally.ledger, independent_qa=tally.qa)
    checkpoint = run / "POST_OUTCOME_TALLY.npz"
    date_vector = np.array(state["dates"])
    primary = main_primary(tally, date_vector, True)
    description = main_descriptive(tally, state["breadth"])
    u, w = getrusage(RUSAGE_SELF), getrusage(RUSAGE_CHILDREN)
    exclusive = {str(h):{name:int(tally.causes[i, :, :, :, j].sum()) for j, name in enumerate(CAUSES)}
                 for i, h in enumerate(HORIZONS)}
    audit.update(random_seed=boundaries["qa_seed"], random_dates=[state["dates"][i] for i in rnd],
                 stress_dates=[state["dates"][i] for i in stress], endpoint="D+1 open to D+5 close, net 0.20%",
                 independent_reference="full-cohort sampled membership and X via independent vector/scalar reference on the matched frozen native bytes; group tallies separately reconstructed",
                 synthetic_mechanisms=mechanisms)
    receipt = dict(task="ACT081", guards=GUARDS, stage_a=stage_a, stage_b={
        "started_wall_time":started, "finished_prepackage":now(), "pid":os.getpid(), "workers":workers,
        "wall_seconds":time.monotonic()-kickoff, "executable":sys.executable,
        "parent_cpu_seconds":u.ru_utime+u.ru_stime, "workers_cpu_seconds":w.ru_utime+w.ru_stime,
        "parent_peak_RSS_bytes":u.ru_maxrss, "largest_reaped_child_peak_RSS_bytes":w.ru_maxrss,
        "sandbox_probes":probes, "outcome_cost":.002, "primary_one_price_treatment":"INCLUDE_PROXY; execution feasibility CANNOT_CONFIRM",
        "physical_disk_io_bytes":"CANNOT_CONFIRM_OS_COUNTER_NOT_SAMPLED",
        "tally_checkpoint_sha256":file_sha(checkpoint), "tally_checkpoint_bytes":checkpoint.stat().st_size},
        independent_qa=audit, denominator_columns=metadata["denominator_order"], denominator_by_date=metadata["denominator_by_d"],
        signal_dates=state["dates"], per_horizon_combined_group_reason_counts=exclusive,
        note_combined_group_counts="Counts across H1/H2/B2 groups can overlap because H2 nests within H1; no duplicates within a single event/control group",
        relation_coverage={"daily_wy_relation":list(WY_LABELS), "weekly_wy_relation":list(WY_LABELS),
                           "global_cross_counts":tally.wy_coverage.sum(axis=0).tolist()},
        cleanup=json.loads((run / "PRE_B_CLEANUP_RECEIPT.json").read_bytes()),
        walk_forward_performed=False, outcome_reruns=0, sealed_2024_plus_opened=False,
        outcome_domain="Only D+1 opening, selected D+2/5/10 closing and authorized in-holding-window low for T+2/10 MAE",
        unknown_control_treatment="UNKNOWN remains in its parent denominator, distinct from known non-event; H2 valid non-LOW is known false independently of H1.")
    write_package(run, state, boundaries, stage_a, primary, description, receipt)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("run", type=Path, nargs="?")
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--mechanisms-only", action="store_true")
    args = parser.parse_args()
    if args.mechanisms_only:
        print(json.dumps(verify_mechanisms()))
    elif args.run and 1 <= args.workers <= 14:
        main(args.run.resolve(), args.workers)
    else:
        parser.error("valid run directory and worker count required")
