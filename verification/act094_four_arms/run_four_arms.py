#!/usr/bin/env python3
"""Run the isolated ACT094 fixed T+10 experiment within the ACT093 read envelope."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from math import fsum
from pathlib import Path
import resource
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "act093_evo"))
import run_evo as prior
from bound_data import ALIGN, FIRST, LAST, bind_sources, file_sha
from ranking import trim_excess
import rules_evo as old
from canary import require, synthetic_checks
from portfolio import CONTROLS, IND, LEGACY, cohort_plans, lift, metrics, pearson, run_controlled
from signals import HOT_T03, NEW, collect, signal_batches

OUT = HERE.parents[2] / "output"
ARCHIVE = Path("/Users/lexi/Desktop/待删除文件夹/ACT093_EVO_20261202/output")
ORIGINAL = prior.prior.ORIGINAL
GUARDS = dict(RESEARCH_ONLY=True, S_FIT=0, B_FIT=0, PRODUCTION_ALLOWED=False, buy_gate_updated=False,
              orders_sent=False)
DISPATCH_SHA = "32a66d15a08b93fcb570a6519f5f6a960a22b381963dc193b4322de565d85639"
FREEZE = HERE / "ACT094_METHOD_FREEZE.md"
FREEZE_SHA = "dc27e244f0fb990e08b562a3e4e5b8dea2f2569741cdb7b20ae855d40b985523"
ANCHOR = "ACT093_EVO_20261202.json"
ANCHOR_SHA = "62d91172d7e7898a1f5aa962a5f87607ad9a9890c888c99596e7e38a46e83603"
STEM = "ACT094_V43_FOUR_ARMS_20261202"
CANARY = "ACT094_CANARY.json"
SETUP = "ACT094_PREFLIGHT.json"
PROFILE = "ACT094_SCOPE.sb"
INTERMEDIATE = "ACT094_COMPUTED.json"
V1 = prior.ART / "ACT086_FROZEN_CONTRACT_20261201"
V1_SOURCE = Path("/Users/lexi/.codex/worktrees/act086-frozen-contract-20261201/verification/act086_frozen_contract/run_act086_forward_paper_recorder.py")
WINDOWS = {"main": FIRST, "pft": ALIGN}


def require_output():
    if OUT.resolve() != OUT or not OUT.is_dir() or prior.PHANTOM.exists():
        raise ValueError("unexpected ACT094 output or logical input root")


def sandbox():
    profile = prior.sandbox(OUT)
    allow = f'(subpath {json.dumps(str(HERE), ensure_ascii=False)})'
    anchor = f'(literal {json.dumps(str(ARCHIVE / ANCHOR), ensure_ascii=False)})'
    return profile + f"\n(allow file-read-data {allow} {anchor})\n"


def protected_v1():
    files = {
        "contract": V1 / "ACT086_FROZEN_MECHANICAL_CONTRACT_V1.json",
        "recorder": V1_SOURCE,
        "manifest": V1 / "ACT086_FORWARD_FREEZE.json",
    }
    pins = {k: file_sha(p) for k, p in files.items()}
    for k, name in (("recorder", V1_SOURCE.name),):
        if file_sha(HERE.parent / "act086_frozen_contract" / name) != pins[k]:
            raise ValueError("canonical and isolated V1 recorder bytes differ")
    return pins


def static_pins():
    if (file_sha(FREEZE) != FREEZE_SHA or file_sha(OUT / "ACT094_DRIVE_DISPATCH.txt") != DISPATCH_SHA
            or file_sha(OUT / prior.CONTRACT) != prior.CONTRACT_SHA
            or file_sha(OUT / prior.PROJECTION) != prior.PROJECTION_SHA):
        raise ValueError("ACT094 frozen scope or static projection changed")
    a = OUT / ANCHOR
    if a.resolve() != ARCHIVE / ANCHOR or a.stat().st_size != 3377621 or file_sha(a) != ANCHOR_SHA:
        raise ValueError("ACT093 signed exact result changed")
    return json.loads((OUT / prior.CONTRACT).read_bytes())


def source_pins():
    c = static_pins()
    pins = protected_v1()
    if pins != c["sources"]["v1_sha256"]:
        raise ValueError("ACT086 V1 protected bytes differ from dispatch")
    return pins


def readonly_inputs():
    c = static_pins()
    if GUARDS != prior.GUARDS or {k: c["guards"][k] for k in GUARDS} != GUARDS:
        raise ValueError("ACT094 guards differ from frozen 0-FIT lane")
    _, mapping, refs, raw = prior.load_pins(OUT)
    anchor = json.loads((OUT / ANCHOR).read_bytes())
    if {k: anchor[k] for k in GUARDS} != GUARDS:
        raise ValueError("incorrect ACT093 signed guard mode")
    if (anchor["inputs"]["Dot_V580_projection_sha256"] != prior.PROJECTION_SHA
            or anchor["inputs"]["Dot_V580_original_sha256"] != prior.DOT_SHA
            or anchor["qa"]["original_consolidated_dot_BYTES_read"]
            or anchor["qa"]["provisional_status_bytes_read"]):
        raise ValueError("ACT093 signed projection QA changed")
    for name, h in anchor["inputs"]["source_code_sha256"].items():
        if file_sha(HERE.parent / "act093_evo" / name) != h:
            raise ValueError(f"ACT093 original code byte mismatch: {name}")
    setup = json.loads((OUT / SETUP).read_bytes())
    if (setup["protected_v1_before"] != c["sources"]["v1_sha256"] or
            setup["sandbox_profile_sha256"] != file_sha(OUT / PROFILE) or
            (OUT / PROFILE).read_text() != sandbox()):
        raise ValueError("sandbox execution preflight does not match frozen aperture")
    state, entries, candidates, _, probes, sealed = bind_sources(prior.PHANTOM / "logical_child")
    source, _ = prior.act092.module_refs()
    deny = {"original_Dot_non_L2_metadata_denied": raw,
            "canonical_repo_write_denied": prior.ART.parent,
            "canonical_V1_source_read_denied": V1_SOURCE,
            "provisional_status_projection_read_denied": OUT / "ST_ASOF_PROJECTION.json",
            "provisional_status_directory_read_denied": OUT / "status_source",
            "sandbox_run_source_write_denied": HERE}
    for label, path in deny.items():
        operation = "file-write-data" if label.endswith("write_denied") else "file-read-data"
        probes[label] = source.sandbox_check(operation, path) == 1
    probes["ACT094_output_write_allowed"] = source.sandbox_check("file-write-data", OUT) == 0
    if not all(probes.values()):
        raise PermissionError(f"ACT094 sandbox closure failed: {[name for name, ok in probes.items() if not ok]}")
    if (state["pins"] != {k: anchor["inputs"][k] for k in state["pins"]}
            or sealed != anchor["inputs"]["ACT084_sealed_tape_sha256"]
            or len(entries) != 4451 or sum(e["valid_prefix_bytes"] for e, _ in entries) != 416898976
            or state["dates"][-1] != LAST or len(state["dates"][state["dates"].index(ALIGN):]) != 959):
        raise ValueError("ACT094 native window or frozen ancestor signal input changed")
    return mapping, refs, anchor, state, entries, candidates, probes, sealed


def canary(state, entries, candidates, probes, anchor):
    checks = synthetic_checks()
    px, facts, benchmark, receipt = collect(state, entries, candidates, 3, examples=True)
    report = benchmark[10]
    days = state["dates"]
    for d, count in enumerate(report["paired_counts"]):
        gross = [q["close"][d+10] / q["open"][d+1] for q in px.values() if q["buy"][d+1] and q["sell"][d+10]]
        if len(gross) != count or not np.isclose(sum(gross), report["gross"][d], rtol=1e-15, atol=1e-15):
            raise ValueError("direct subset D+10 cash endpoint parity failed")
    checks.append("D+10 direct paired endpoints on four actual locked prefixes")
    verified = 0
    for c, q in px.items():
        r = facts[c]["R60"][60:]
        ok = q["good"][60:] & q["good"][:-60]
        require(np.array_equal(np.isfinite(r), ok) and np.array_equal(r[ok], q["close"][60:][ok]/q["close"][:-60][ok]-1.),
                "R60 uses exact whole-market date endpoints on " + c, checks)
        verified += int(ok.sum())
    require(verified > 0, "real R60 endpoints observed", checks)
    require(receipt["symbols"] == 4 and receipt["latest_record_date"] <= LAST
            and receipt["prohibited_2024_plus_bytes"] == 0 and receipt["synthetic_bars"] == 0,
            "real sample obeys known byte/date contract", checks)
    for fee, px_ref in anchor["windows"]["pft"].items():
        pft = px_ref["10"]
        for a in (old.ELITE, old.FIRST, old.ALL):
            covered = pft[a]["signal_dates_paired"]
            tape = anchor["ledger"][f"{fee}_H10_{a}"]["account_daily"]
            rows = tape[days.index(ALIGN):]
            actual = [float(x[11]) - float(x[12]) for x in rows if x[11] is not None]
            require(len(tape) == len(days) and len(actual) == covered
                    and np.isclose(fsum(actual)/covered, pft[a]["excess_vs_all_A_T10"], rtol=0., atol=1e-14),
                    "signed PFT nominal ledger independently recomputes " + a + f" {fee}bp", checks)
    ORIGINAL.write_json(OUT / CANARY, dict(status="CANARY_PASS", checks=checks, source=receipt, sandbox=probes))
    print(f"ACT094 CANARY_PASS checks={len(checks)} symbols={receipt['symbols']}", flush=True)


def cash_tape(book, days, bm):
    return dict(account_daily=list(ORIGINAL.daily_rows(book, days, bm)),
                attempts=book["attempts"], rejected=book["rejected"],
                cash_identity_error_cny=book["largest_cash_identity_error"],
                terminal_positions=book["closing_inventory_count"],
                trade_delay_sessions=book["delayed_total_sessions"], shortlist_sha256=book["shortlist_sha256"])


def tape_check(actual, expected, label):
    if any(actual[k] != expected[k] for k in actual):
        bad = [k for k in actual if actual[k] != expected[k]]
        raise ValueError(f"signed cash audit diverged: {label} {bad}")
    return dict(status="EXACT_EQUAL", daily_rows=len(actual["account_daily"]), fields=len(actual),
                replay_audit_sha256=sha256(json.dumps(actual, sort_keys=True).encode()).hexdigest())


def exact_replays(fee, state, mapping, benchmark, px, cohort, promoted, refs, anchor):
    days, breadth = state["dates"], state["breadth"]
    bp = str(fee)
    ind = LEGACY.run_book(IND, fee, days, breadth, cohort[IND], px, mapping)
    actual = cash_tape(ind, days, benchmark)
    detail = {IND: tape_check(actual, refs["ACT088"]["arm_and_fee_audit"][f"{bp}_{IND}"], IND)}
    detail[IND]["windows"] = {}
    for name, start in WINDOWS.items():
        a = LEGACY.summarize(ind, days, benchmark, fee, start)
        signed = refs["ACT088"]["windows"][name][bp][IND]
        if a != signed:
            raise ValueError(f"{IND} failed signed ACT088 {bp}bp {name}")
        detail[IND]["windows"][name] = dict(status="EXACT_EQUAL", fields=len(a), metrics=a)
    for arm in (old.ELITE, old.FIRST, old.ALL):
        book, _, engine = old.run_one(arm, 10, fee, days, breadth, cohort[arm], px, mapping, promoted)
        tape = cash_tape(book, days, benchmark)
        detail[arm] = tape_check(tape, anchor["ledger"][f"{fee}_H10_{arm}"], arm)
        detail[arm].update(engine_sha256=engine, windows={})
        if arm == old.ELITE:
            detail[arm]["ACT091"] = tape_check(tape, refs["ACT091"]["arm_and_fee_audit"][f"{fee}_{prior.TIE091}"], arm)
        for name, start in WINDOWS.items():
            metrics = LEGACY.summarize(book, days, benchmark, fee, start)
            metrics["top1_daily_excess_trim"] = trim_excess(book, days, benchmark, start)
            if arm == old.ELITE and metrics != refs["ACT091"]["windows"][name][bp][prior.TIE091]:
                raise ValueError(f"ACT091 ELITE {bp}bp {name} failed metric parity")
            metrics["high_slice"] = prior.high_slice(days, breadth, book, benchmark, start)
            signed = anchor["windows"][name][bp]["10"][arm]
            if metrics != signed:
                raise ValueError(f"ACT093 {arm} {bp}bp {name} failed metric parity")
            detail[arm]["windows"][name] = dict(status="EXACT_EQUAL", fields=len(metrics), metrics=metrics)
    detail[HOT_T03] = dict(status="FIXED_RULE_EXECUTED_NO_SIGNED_NUMERIC_ORACLE")
    return detail


def digest_bench(benchmark, refs, anchor):
    if anchor["benchmark_by_horizon"]["10"] != benchmark:
        raise ValueError("ACT093 signed H10 benchmark failed exact equality")
    # Earlier reports share the same date/denominator tape; names differ in ACT088.
    expected = {k: refs["ACT088"]["benchmark"][k] for k in benchmark if k in refs["ACT088"]["benchmark"]}
    if any(benchmark[k] != values for k, values in expected.items()):
        raise ValueError("ACT088 signed H10 benchmark failed exact equality")
    return sha256(json.dumps(benchmark, sort_keys=True).encode()).hexdigest()


def compute(mapping, refs, anchor, state, entries, candidates, probes, sealed, workers):
    start = time.monotonic()
    check = json.loads((OUT / CANARY).read_bytes())
    if check["status"] != "CANARY_PASS" or check["sandbox"] != probes:
        raise ValueError("actual bounded canary artifact and sandbox evidence required")
    dates, breadth = state["dates"], state["breadth"]
    px, facts, benchmarks, receipt = collect(state, entries, candidates, workers)
    if receipt != anchor["qa"]["source"]:
        raise ValueError("ACT094 native prefix budget/date evidence differs from signed ACT093")
    bm = prior.benchmark_view(dates, benchmarks[10], 10)
    bm_hash = digest_bench(bm, refs, anchor)
    veto, promoted, hot = old.heat_state(px, facts, mapping, len(dates))
    incumbent, _, _ = old.prepared(candidates, px, facts, breadth, veto, promoted)
    incumbent[IND] = candidates
    proposals, hot60 = signal_batches(facts, mapping, breadth, hot["hot_L2_daily"])
    cohorts = cohort_plans(incumbent, proposals, breadth)
    inventory = {key: sum(map(len, rows)) for key, rows in proposals.items()}
    output = {name: {} for name in WINDOWS}
    exact, audits, engine_hashes = {}, {}, {}
    for fee in LEGACY.COSTS:
        bp = str(fee)
        bench = np.asarray(bm["net_by_cost"][bp])
        exact[bp] = exact_replays(fee, state, mapping, bench, px, incumbent, promoted, refs, anchor)
        audits[bp] = {}
        results = {}
        for label, (base, rows) in cohorts.items():
            book, audit, h = run_controlled(base, rows, fee, dates, breadth, px, mapping, promoted)
            audit["nonempty_candidate_dates"] = sum(map(bool, rows))
            audit["candidate_rows"] = sum(map(len, rows))
            audit["tagged_candidate_rows"] = sum(bool(o[2] & NEW) for batch in rows for o in batch)
            tape = cash_tape(book, dates, bench)
            audit["cash_audit_sha256"] = sha256(json.dumps(tape, sort_keys=True).encode()).hexdigest()
            audit["daily_nav_and_nominal"] = [[d[1], d[10], d[11]] for d in tape["account_daily"]]
            audit["attempts"] = book["attempts"]
            audit["rejected"] = book["rejected"]
            audit["settlement_offsets"] = {str(k): int(v) for k, v in
                                           Counter(s-d for d, s, _ in book["closed"]).items()}
            results[label] = book
            audits[bp][label] = audit
            engine_hashes[label] = h
        for w, first in WINDOWS.items():
            out = {arm: metrics(b, dates, breadth, bench, fee, first) for arm, b in results.items()}
            first_i = dates.index(first)
            for arm, book in results.items():
                m = out[arm]
                m["daily_nav_return_pearson"] = {base: pearson(book, results[base], first_i)
                                                 for base in (old.FIRST, old.ALL)}
                if "+" in arm:
                    parent = arm.split("+", maxsplit=1)[1]
                    m["increment_vs_same_protocol_baseline"] = lift(book, results[parent], m, out[parent], first_i)
            output[w][bp] = out
        print(f"ACT094 {bp}bp T+10 exact controls={len(exact[bp])-1} matched books={len(results)}", flush=True)
    result = dict(task="ACT-094", status="COMPUTED_SELF_QA_PASS", **GUARDS,
                  inputs=dict(**state["pins"],
                              dispatch_file_id="1ChuUkwZ11hGtbT9xvz13gPcAQbJxyaNvpKoDMkt8Dfc",
                              dispatch_transcription_sha256=DISPATCH_SHA,
                              method_sha256=FREEZE_SHA, parent_base_commit="d9ddd768dfcebd32a359a14b5c739fde3f5a5705",
                              ACT093_file_id="1JyqFjk_uxo1qIw9bB_eX-n5l7xo6jh9n",
                              ACT093_sha256=ANCHOR_SHA, ACT093_bytes=3377621,
                              Dot_V580_file_id=prior.DOT_ID, Dot_V580_original_sha256=prior.DOT_SHA,
                              Dot_V580_projection_sha256=prior.PROJECTION_SHA, source_static_L2_only=True,
                              ACT084_frozen_signal_tape_sha256=sealed,
                              source_code_sha256={p.name: file_sha(p) for p in sorted(HERE.glob("*.py"))}),
                  methodology=FREEZE.read_text(),
                  qa=dict(protected_v1_before=json.loads((OUT / SETUP).read_bytes())["protected_v1_before"],
                          sandbox=probes, sandbox_profile_sha256=file_sha(OUT / PROFILE),
                          canary_sha256=file_sha(OUT / CANARY), benchmark_H10_exact_sha256=bm_hash,
                          baseline_exact_replay=exact, source=receipt, engine_trace_sha256=engine_hashes,
                          original_consolidated_dot_BYTES_read=0, provisional_status_bytes_read=0,
                          banned_horizon_jobs=0, historical_ST_gated=False, PIT_certified=False),
                  dates=dates, breadth=breadth.tolist(), benchmark_H10=bm,
                  decision_trace_mask_new_bit=NEW,
                  daily_audit_fields=["close_NAV", "nominal_pair_trade_count", "equal_weight_net_T10_or_null"],
                  accounts_audit=audits, windows=output,
                  candidate_rows_by_arm=inventory, hot60_group_daily=hot60,
                  resources=dict(workers=workers, compute_wall_seconds=time.monotonic()-start,
                                 max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
                  promotion_status="RESEARCH_ONLY_NO_FORMAL_PROMOTION_GATE")
    ORIGINAL.write_json(OUT / INTERMEDIATE, result)


def fmt(value, pct=True):
    return "N/A" if value is None else (f"{value:+.4%}" if pct else f"{value:.3f}")


def report(d):
    v = d["windows"]
    head = ["# ACT-094 四臂固定 T+10 消融", "",
            "2019-01-02 至 2023-12-29 主窗 1,214 日，2020-01-17 至 2023-12-29 PFT 959 日。10 槽，新增 ≤2 槽，单 L2 ≤3 槽，共享 CD5。S_FIT=B_FIT=0。后续市场读取 0 B。",
            "",
            "下表对照与叠加同受 CD5。原签名 ELITE、FIRST、ALL、IND 各两窗两成本完全复现，单独记录于 JSON。HOT_T03_2SLOT 实跑，缺独立签名数值对照。叠加增量为同协议对应底座差。",
            "",
            "| 试验 | 主窗 40/20bp 超额 | PFT 40/20bp 超额 | PFT 40bp 去 Top1% / 有效日 | PFT 40bp MaxDD / CAGR | PFT 40bp 日 NAV 相关 FIRST/ALL | PFT 40bp 叠加超额 / 净值增量 | 研究处理 |",
            "|---|---:|---:|---:|---:|---:|---:|---|"]
    for k, p in v["pft"]["40"].items():
        mid = [v["main"][fee][k]["excess_vs_all_A_T10"] for fee in ("40", "20")]
        pft = [v["pft"][fee][k]["excess_vs_all_A_T10"] for fee in ("40", "20")]
        correlations = [p["daily_nav_return_pearson"][base]["value"] for base in (old.FIRST, old.ALL)]
        lift = p.get("increment_vs_same_protocol_baseline")
        delta = (f"{fmt(lift['paired_excess_delta'])} / {fmt(lift['net_account_total_return_delta'])}"
                 if lift else "·")
        verdict = "匹配对照" if k in CONTROLS else "样本内研究"
        head.append(f"| {k} | {' / '.join(map(fmt, mid))} | {' / '.join(map(fmt, pft))} | "
                    f"{fmt(p['top1_daily_excess_trim']['trimmed_excess_T10'])} / {p['signal_dates_paired']} | "
                    f"{fmt(p['MaxDD'])} / {fmt(p['account_CAGR'])} | "
                    f"{' / '.join(fmt(x, False) for x in correlations)} | {delta} | {verdict} |")
    head += ["", "两种成本均仅用 D+10 可执行收盘配对。因不可执行而产生的强制结算顺延只计入 NAV 账本，逐组登记，未使用动态或 D+30 退出。",
             "", "无预注册晋级门，四臂均保留研究状态，维持生产关闭。静态 L2 是授权投影。"]
    return "\n".join(head) + "\n"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("stage", choices=("preflight", "canary", "compute", "finalize"))
    p.add_argument("--workers", type=int, default=12)
    a = p.parse_args()
    require_output()
    if a.stage == "preflight":
        v1_before = source_pins()
        ORIGINAL.write_new(OUT / PROFILE, sandbox())
        ORIGINAL.write_json(OUT / SETUP, dict(protected_v1_before=v1_before,
                                              sandbox_profile_sha256=file_sha(OUT / PROFILE),
                                              runtime=sys.executable, base=str(HERE.parents[1])))
        return
    if a.stage == "finalize":
        report_data = json.loads((OUT / INTERMEDIATE).read_bytes())
        after = source_pins()
        if after != report_data["qa"]["protected_v1_before"]:
            raise ValueError("postrun V1 protection digest mismatch")
        report_data["qa"]["protected_v1_after"] = after
        report_data["qa"]["protected_v1_unchanged"] = True
        report_data["inputs"]["runtime"] = sys.executable
        ORIGINAL.write_json(OUT / (STEM + ".json"), report_data)
        ORIGINAL.write_new(OUT / (STEM + ".md"), report(report_data))
        return
    if not 1 <= a.workers <= 14:
        raise ValueError("invalid ACT094 worker budget")
    mapping, refs, anchor, state, entries, candidates, probes, sealed = readonly_inputs()
    if a.stage == "canary":
        canary(state, entries, candidates, probes, anchor)
    else:
        compute(mapping, refs, anchor, state, entries, candidates, probes, sealed, a.workers)


if __name__ == "__main__":
    main()
