"""Read-only ACT-088-GO parent replay and in-memory exact decision trace."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sys
from time import monotonic


PARENT_RUN = "ACT088_V4_2_EVO_20261202.4R8nrr60"
ARTIFACTS = Path("/Users/lexi/Desktop/学习/v4_app/artifacts")
PARENT = Path("/Users/lexi/Desktop/待删除文件夹/ACT093_EVO_20261202/worktree/verification/act088_evo_ablation")
RUN_ROOT = Path(__file__).resolve().parents[3]
POOL = Path("/Users/lexi/Desktop/待删除文件夹/ACT107A_QGQM_D1_IDENTITY_DRIFT_20261202/contracts/pool.json")
POOL_SHA = "f656f2c3356cd6fe07bc29983f730598fa8a1e9d8f82ab49e797a2cc96affec3"
REFERENCE = "ACT088_GO_V4_2_EVO_ABLATION_20261202.json"
ARM = "V4.2-QGQM"
REFERENCE_SHA = "4e41b416ce4f771dafda242b0b3d2a3cf440174953662427ee3ab7103609b170"
PINS = {
    "ACT084_frozen_signal_input_sha256": ("ACT084_REFINED_MODE_ACCOUNT_20261201.S3kE26jJ/FROZEN_SIGNAL_INPUTS.zip",
                                          "9eef4ea7cde8db2356e8a813846bbc9d461ff5f29780bb72a3ec3183d64a282b"),
    "ACT083_tape_sha256": ("ACT083_GOLDEN_PORTFOLIO_20261201.ZYdBOoer/STAGE_A_FEATURES.zip",
                          "7cfb5b7ce40d5a12b648de84b768c6fd10fca4063f8c28356f1ae2d6b6bfaabf"),
    "ACT082_feature_sha256": ("ACT082_MULTI_TACTIC_20261130.e3BUPBcT/STAGE_A_FEATURES.zip",
                              "3b46eb6bb94ae3091e76ab5e1db4a4c1a38d7c850f42b571259d8cf6a4999281"),
}
CODE = {
    "bound_data.py": "38c80e7929ea1172130091ef6d09fa2edcce3eaa7411d33df07e2427df6d1302",
    "run_ablation.py": "186f2dcf992930b2e70fe9c7f9a5374b1e914894540f5dfad382a18a7ed6c11c",
    "simulation.py": "59362822edfc800416a5f1dc4949d35e36a00e8966d02c0b541abcdbf91833ed",
}


def digest(path):
    with path.open("rb") as handle:
        return sha256(handle.read()).hexdigest()


def require(flag, why):
    if not flag:
        raise ValueError(why)


def write(path, item):
    with path.open("x", encoding="utf-8") as out:
        json.dump(item, out, sort_keys=True, ensure_ascii=False, allow_nan=False)
        out.write("\n")


def parent_modules():
    for name, expected in CODE.items():
        require(digest(PARENT / name) == expected, f"parent code pin failed: {name}")
    sys.path.insert(0, str(PARENT))
    import run_ablation
    import simulation
    return run_ablation, simulation


def profile():
    run, _ = parent_modules()
    out = ARTIFACTS / PARENT_RUN / "go"
    lines = run.sandbox(out).splitlines()
    writable = f'(allow file-write* (subpath {json.dumps(str(out), ensure_ascii=False)}))'
    require(lines.count(writable) == 1, "unexpected parent sandbox profile")
    lines.remove(writable)
    cache = json.dumps(str(RUN_ROOT / "temp_cache"), ensure_ascii=False)
    wrapper = json.dumps(str(Path(__file__).resolve().parent), ensure_ascii=False)
    extras = " ".join(f"(literal {json.dumps(str(p), ensure_ascii=False)})"
                      for p in (POOL, RUN_ROOT / "controller/writer_fixtures.json"))
    lines += [f"(allow file-write* (subpath {cache}))",
              f"(allow file-read-data (subpath {cache}) (subpath {wrapper}) {extras})"]
    return "\n".join(lines)


def trace_book(sim, *args):
    """Observe frozen locals on function return and preserve every original operation."""
    schedule = {}
    internal = {}

    def observer(frame, event, result):
        if event != "return":
            return
        if frame.f_code is sim.shortlist.__code__ and result is not None:
            context = frame.f_locals
            eligible = context["eligible"]
            require(result == eligible[:context["slots"]], "parent shortlist no longer pure rank/cap")
            schedule[context["d"]] = (list(eligible), list(result), context["slots"])
        if frame.f_code is sim.run_book.__code__ and result is not None:
            internal["fills"] = list(frame.f_locals["fills"])

    require(sys.getprofile() is None, "profiler already active")
    sys.setprofile(observer)
    try:
        book = sim.run_book(ARM, 40, *args)
    finally:
        sys.setprofile(None)
    return book, schedule, internal["fills"]


def execute(workers, outcomes):
    started = monotonic()
    require(digest(POOL) == POOL_SHA, "frozen allowed-pool hash changed")
    proof = json.loads(POOL.read_bytes())
    allowed = set(proof["allowed_security_ids"])
    require(len(allowed) == proof["allowed_pool_count"] == 3875 and proof["all_intersections_zero"],
            "frozen allowed pool evidence")
    if outcomes:
        fixture_path = RUN_ROOT / "controller/writer_fixtures.json"
        fixtures = json.loads(fixture_path.read_bytes())
        require(set(fixtures) == {"T1", "T2", "T3"} and all(x["status"] == "PASS" for x in fixtures.values()),
                "T1–T3 required before candidate outcome projection")
    go = ARTIFACTS / PARENT_RUN / "go"
    for field, (path, sha) in PINS.items():
        require(digest(ARTIFACTS / path) == sha, f"parent source pin failed: {field}")
    require(digest(go / REFERENCE) == REFERENCE_SHA, "published parent report pin failed")
    ref = json.loads((go / REFERENCE).read_bytes())
    require(all(ref["inputs"][key] == sha for key, (_, sha) in PINS.items()), "source reference diverged")
    run, sim = parent_modules()
    state, entries, candidates, counts, probes, _ = run.bind_sources(go)
    native, _ = run.module_refs()
    require(native.sandbox_check("file-write-data", go / REFERENCE) == 1,
            "frozen GO path is writable")
    require(probes["sealed_recorder_read_denied"], "sealed path is readable")
    require(sum(counts.values()) == 19776 and len(counts) == 2958, "CORE candidate oracle changed")
    mapping = run.dot_l2(go / "dot_v580_binding.json")
    print("Frozen source and sandbox verified", flush=True)
    prices, bench_input, guard = run.load_prices(state, entries, counts, workers)
    require(all(ref["guard_receipt"][k] == v for k, v in guard.items()), "parent byte guard drift")
    dates = state["dates"]
    bench = sim.net_ratio(bench_input["sum_gross_ratio"] / bench_input["paired"], sim.COSTS[40])
    book, schedule, fills = trace_book(sim, dates, state["breadth"], candidates, prices, mapping)
    oracle = ref["arm_and_fee_audit"]["40_" + ARM]
    summary = sim.summarize(book, dates, bench, 40, dates[0])
    require(summary == ref["windows"]["main"]["40"][ARM] and summary["nominal_exits"] == 899
            and summary["signal_dates_paired"] == 293 and summary["net_return_T10"] == 0.009734352523901469,
            "parent summary drift")
    checks = {
        "shortlist": book["shortlist_sha256"] == oracle["shortlist_sha256"],
        "daywise": list(run.daily_rows(book, dates, bench)) == oracle["account_daily"],
        "attempts": book["attempts"] == oracle["attempts"],
        "rejections": book["rejected"] == oracle["rejected"],
        "cash_identity": book["largest_cash_identity_error"] == oracle["cash_identity_error_cny"],
        "terminal": book["closing_inventory_count"] == oracle["terminal_positions"],
        "delay": book["delayed_total_sessions"] == oracle["trade_delay_sessions"],
    }
    require(all(checks.values()), f"parent exact replay drift: {checks}")
    receipt = dict(status="PARENT_REPLAY_EXACT", pins=PINS, source_code=CODE, reference_sha256=REFERENCE_SHA,
                   checks=checks, guard=guard, probes=probes, shortlist_sha256=book["shortlist_sha256"],
                   paired_days=293, nominal_exits=899, T10_net40=summary["net_return_T10"],
                   raw_core_rows=sum(counts.values()), raw_core_days=sum(map(bool, candidates)),
                   raw_core_stocks=len(counts), seconds=monotonic() - started)
    receipt_path = RUN_ROOT / "temp_cache" / "parent_replay.json"
    if receipt_path.exists():
        previous = json.loads(receipt_path.read_bytes())
        require({k: v for k, v in previous.items() if k != "seconds"} ==
                {k: v for k, v in json.loads(json.dumps(receipt)).items() if k != "seconds"},
                "previous exact replay receipt disagrees")
    else:
        write(receipt_path, receipt)
    print("PARENT_REPLAY_EXACT", json.dumps({k: receipt[k] for k in
          ("paired_days", "nominal_exits", "T10_net40", "shortlist_sha256", "seconds")}), flush=True)

    # No candidate projection is materialized until the exact parent pass.
    # Read and compare a decisions-only trace before projecting any candidate outcomes.
    fill_keys = {(signal, code) for signal, code, _ in fills}
    require(len(fill_keys) == len(fills), "duplicated parent fill")
    raw_count = Counter()
    result_rows, decision_rows, meta = [], [], []
    for d, (eligible, selected, slots) in sorted(schedule.items()):
        if not eligible:
            continue
        keys = {row[1] for row in selected}
        scores = Counter(sim.rank_key(row)[:2] for row in eligible)
        choices = Counter(sim.rank_key(row)[:2] for row in selected)
        raw_count["groups"] += len(scores)
        raw_count["exchange_groups"] += sum(0 < choices[key] < n for key, n in scores.items())
        meta.append([dates[d], slots, len(selected), len(eligible), len(candidates[d])])
        for rank, row in enumerate(eligible, 1):
            _, code, mask, tight = row
            priority, _, tail = sim.rank_key(row)
            require(tail == code and isfinite(tight), "unexpected exact rank-key structure")
            is_selected = code in keys
            decision = [dates[d], code, mask, priority, tight, rank, is_selected]
            decision_rows.append(decision)
            if not outcomes:
                continue
            if code not in allowed or not 20200102 <= dates[d] <= 20231229:
                result_rows.append(decision + ["OUTSIDE_SCOPE", "OUTSIDE_SCOPE", None, None, None, None])
                continue
            q = prices[code]
            if not is_selected and not 0 < choices[(priority, tight)] < scores[(priority, tight)]:
                opening = "NO_PLANNED_SLOT"
            elif (d, code) in fill_keys:
                opening = "PARENT_BOUGHT"
            elif q["one_price_up"][d + 1]:
                opening = "ONE_PRICE_UP"
            elif not q["buy"][d + 1]:
                opening = "SOURCE_UNKNOWN"
            elif is_selected:
                opening = "PARENT_NO_SPENDABLE_CASH"
            else:
                opening = "PARENT_BUY_PROXY"
            maturity = d + sim.HORIZON
            exit_date, ratio = None, None
            if opening == "NO_PLANNED_SLOT":
                exit_status = "NO_PLANNED_SLOT"
            elif maturity >= len(dates):
                exit_status = "RIGHT_CENSORED"
            elif opening in ("ONE_PRICE_UP", "PARENT_NO_SPENDABLE_CASH"):
                exit_status = "NO_POSITION"
            elif opening == "SOURCE_UNKNOWN":
                exit_status = "ENTRY_UNKNOWN"
            else:
                close_i = next((i for i in range(maturity, len(dates)) if q["sell"][i]), None)
                if close_i is None:
                    exit_status = "RIGHT_CENSORED_UNRESOLVED_EXIT"
                else:
                    exit_date = dates[close_i]
                    ratio = float(q["close"][close_i] / q["open"][d + 1])
                    exit_status = "D10" if close_i == maturity else "DEFERRED"
            leg = float(q["leg"][d])
            result_rows.append(decision + [opening, exit_status, exit_date, ratio, bool(q["s1_recent"][d]),
                                           leg if isfinite(leg) else None])
    payload = dict(columns=["date", "code", "mask", "priority", "tight", "base_rank", "selected_parent", "entry",
                            "exit", "exit_date", "ratio", "s1_recent", "leg_ratio"],
                   rows=result_rows, parent_days=meta, raw_group_counts=dict(raw_count), tactics=sim.TACTICS,
                   calendar=dates, raw_candidate_dates=[dates[i] for i, rows in enumerate(candidates) if rows])
    schedule_record = {k: v for k, v in payload.items() if k not in ("rows", "columns")}
    schedule_record["rows"] = decision_rows
    decisions = RUN_ROOT / "temp_cache" / "parent_decision_schedule.json"
    normalized = json.loads(json.dumps(schedule_record))
    if outcomes:
        require(json.loads(decisions.read_bytes()) == normalized, "frozen decisions drift before outcomes")
        require([row[:7] for row in result_rows] == decision_rows, "candidate projection changed decisions")
        payload["decisions_sha256"] = digest(decisions)
        payload["fixtures_sha256"] = digest(fixture_path)
        write(RUN_ROOT / "temp_cache" / "parent_decision_trace.json", payload)
    else:
        write(decisions, normalized)
    print("PARENT_CANDIDATE_TRACE", len(decision_rows), dict(raw_count), "OUTCOMES" if outcomes else "DECISIONS_ONLY",
          flush=True)


def main():
    arg = argparse.ArgumentParser()
    arg.add_argument("--profile", action="store_true")
    arg.add_argument("--workers", type=int, default=10, choices=range(1, 15))
    arg.add_argument("--with-outcomes", action="store_true")
    args = arg.parse_args()
    if args.profile:
        print(profile())
    else:
        execute(args.workers, args.with_outcomes)


if __name__ == "__main__":
    main()
