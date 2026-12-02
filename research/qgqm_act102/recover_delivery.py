"""Restore ACT-102 presentation only from the ended single run's generated artifacts.

The official job finished market computation and sealed its score/event archive before its
uncompressed CSV presentation exceeded the Drive size bound. This entry point leaves the
official claim, implementation, fixtures, sampled universe and sealed scoring rows intact.
"""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime
import gzip
import json
import os
from pathlib import Path
import resource
import sys
import time
from types import SimpleNamespace

import numpy as np

from delivery import CODEC, LIMIT, fingerprint, report, stable, unpack, write_json
from market import sha
from runner import BATCH, C, CODE, OUT, RUN, SPEC, D, INPUTS, LEGACY_SHA, PROTOCOL, INFERENCE, ZERO_GOVERNANCE, code_module
from study import AGE_BINS, SEED, SEED_TEXT, SUPPORT_CODES, YEARS, _aggregate, bucket_members, legacy_diagnostic, stability
from delivery import NAMES


def expect(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(path):
    return json.loads(path.read_bytes())


def read_ended_ledger(path):
    cards = {}
    events = []
    scores = []
    nodes = []
    with gzip.open(path, "rb") as handle:
        for raw in handle:
            row = json.loads(raw)
            subject = row.pop("record_type")
            if subject == "D_POST_EVENT":
                events.append(row)
                continue
            expect(subject == "D_LEDGER", "unrecognized sealed ledger object")
            key = row["episode_id"]
            card = row["D_card"]
            expect(key not in cards, "duplicate immutable ledger key")
            expect(row["D_sha256"] == sha(stable(card)), "changed immutable D card")
            expect(card["D"] >= "2019-01-02" and card["D"] <= "2023-12-29", "ledger date out of scope")
            cards[key] = row
            if row["score_audit"] is not None:
                expect(row["acceptance"]["primary_E"], "score row outside E")
                scores.append(row["score_audit"])
            pivots = card["geometry"]
            nodes.append(SimpleNamespace(key=key, security=row["security"], day=row["D"], at=card["D_session_idx"],
                                         start=pivots["pivot_low_0"]["pivot_session_idx"],
                                         anchors=tuple((p["pivot_type"], p["pivot_session_idx"]) for p in pivots.values()),
                                         eligible=card["eligibility_status"] == "ELIGIBLE_AT_D"))
    expect(nodes and scores, "original sealed ledger was incomplete")
    return cards, events, scores, nodes


def packed_csv_recovery(original, new, cards, events, selected):
    csv.field_size_limit(16_000_000)
    rows = []
    payloads = []
    counts = Counter()
    rows_by_episode = {}
    with original.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = reader.fieldnames
        for row in reader:
            counts[row["record_type"]] += 1
            if row["record_type"] == "PAYLOAD_BLOCK":
                payloads.extend(json.loads(unpack(row["exact_payload"])))
            else:
                if row["record_type"] == "D_ATTEMPT_CARD":
                    rows_by_episode[row["episode_id"]] = row["payload_record_id"]
                expect(int(row["payload_record_id"]) == len(rows), "original payload mapping gap")
            rows.append(row)
    flat = [r for r in rows if r["record_type"] != "PAYLOAD_BLOCK"]
    expect(len(payloads) == len(flat), "original payload stream count")
    overview = {}
    seen_cards = set()
    post_events = []
    for row, data in zip(flat, payloads, strict=True):
        kind = row["record_type"]
        security = row["security_id"]
        expect(security in selected, "original CSV security outside U_V22")
        if kind == "SECURITY_SUMMARY":
            expect(security not in overview, "duplicate security summary")
            overview[security] = data["security_overview"]
        elif kind == "D_ATTEMPT_CARD":
            key = row["episode_id"]
            expect(key not in seen_cards, "duplicate D card")
            f = cards[key]
            expect(row["D_card_sha256"] == f["D_sha256"], "original D sha mismatches sealed ledger")
            expect(stable(data) == stable({"D_card": f["D_card"], "causal_acceptance": f["acceptance"],
                                           "post_D_audit": f["post_D_audit"]}), "original D card or post-D audit differs")
            seen_cards.add(key)
        else:
            post_events.append(data["event"])
    expect(list(overview) == selected, "security summary and selected order differ")
    expect(seen_cards == set(cards), "D card set mismatch")
    expect(stable(post_events) == stable(events), "original independent event tape differs")

    # Every removed scalar is an exact copy of a field in the unchanged payload. Keep the
    # readable five-dimension scalars and preserve relational episode joins by short reference.
    omitted = {"known_at", "w_D", "episode_id"}
    compact_fields = ["episode_ref" if k == "episode_id" else k for k in fields if k not in {"known_at", "w_D"}]
    with new.open("x", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=compact_fields, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({**{key: value for key, value in row.items() if key not in omitted},
                             "episode_ref": rows_by_episode.get(row["episode_id"], "")})
    expect(new.stat().st_size <= LIMIT, "compact complete CSV exceeds 9,500,000 bytes")
    with new.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for old, restored in zip(rows, reader, strict=True):
            expect(all(old[k] == restored[k] for k in fields if k not in omitted), "compact CSV changed a retained cell")
            kind = old["record_type"]
            if kind in ("SECURITY_SUMMARY", "PAYLOAD_BLOCK"):
                expect(not old["episode_id"] and not old["known_at"] and not old["w_D"], "noncard event context changed")
                continue
            from_payload = payloads[int(restored["payload_record_id"])]
            if kind == "D_ATTEMPT_CARD":
                value = from_payload["D_card"]
                clock = (value["t_D"], value["w_D"] or "")
            else:
                value = from_payload["event"]
                clock = (value["known_at"], "")
            expect(value["episode_id"] == old["episode_id"], "removed episode ID cannot be restored")
            expect((old["known_at"], old["w_D"]) == clock, "removed causal clock cannot be restored")
            expect(restored["episode_ref"] == rows_by_episode[old["episode_id"]], "episode cross-reference mismatch")
    return overview, {
        "limit_bytes": LIMIT, "original_csv_bytes": original.stat().st_size, "final_csv_bytes": new.stat().st_size,
        "security_summary_rows": len(overview), "D_card_rows": len(seen_cards), "D_post_event_rows": len(events),
        "payload_blocks": counts["PAYLOAD_BLOCK"], "exact_payload_decode": CODEC,
        "projection": "Original episode_id, known_at and w_D recover exactly from each unchanged payload. "
                      "episode_ref joins to the zero-based payload_record_id on the corresponding D_ATTEMPT_CARD. "
                      "All other cells are byte-identical. Domain, row order, per-card hash and event order are unchanged.",
        "full_cell_reconstruction": "PASS", "reconstructed_original_row_count": len(rows),
    }


def restore_diagnostics(scores, cards, nodes, selected, allow_e2):
    rows = sorted(scores, key=lambda row: (cards[row["episode"]]["D_card"]["D_session_idx"], row["episode"]))
    e_ids = [r["episode"] for r in rows]
    a1 = [r["episode"] for r in rows if r["A1"]]
    a2_pred = [r["episode"] for r in rows if r["A2_pred"]]
    a2 = [r["episode"] for r in rows if r["A2"]]
    common = sorted(set(a1).intersection(a2))
    diagnostic = {
        "E_V22": len(e_ids), "E_ids": e_ids, "A1": len(a1), "A1_ids": a1,
        "A2_pred": len(a2_pred), "A2_pred_ids": a2_pred, "A2": len(a2), "A2_ids": a2,
        "A1_intersect_A2": len(common), "A1_intersect_A2_ids": common,
        "pred_coverage_2": len(a2_pred) / len(e_ids) if e_ids else None,
        "eligible_total": sum(node.eligible for node in nodes), "attempt_total": len(nodes),
        "inference_status": INFERENCE, "seed_utf8": SEED_TEXT, "seed_value": SEED,
    }
    rng = np.random.Generator(np.random.PCG64(SEED))
    e2 = {"initial_rng_state": rng.bit_generator.state,
          "definition": "Replay only missing display distribution from same-run immutable per-security score means."}
    stratified = bucket_members(cards, rows)
    for number, name, ref in ((1, "delta1", .01), (2, "delta2", .005)):
        loso = {s: _aggregate([r for r in rows if r["security"] != s], name, 0)["security_equal_weight_mean"]
                for s in sorted(selected)}
        loyo = {y: _aggregate([r for r in rows if r["D"][:4] != y], name, 0)["security_equal_weight_mean"]
                for y in YEARS}
        years = {}
        for y in YEARS:
            year_rows = [r for r in rows if r["D"][:4] == y]
            years[y] = _aggregate(year_rows, name, len(year_rows))
        aggregate = _aggregate(rows, name, len(e_ids))
        will_draw = (aggregate["security_equal_weight_mean"] is not None and
                     aggregate["support_securities"] >= 20 and aggregate["coverage"] >= .30)
        expect(not will_draw or allow_e2, "deterministic display-only E2 reproduction authorization absent")
        before = rng.bit_generator.state
        run = stability(rng, aggregate, [*loso.values(), *loyo.values()], ref)
        after = rng.bit_generator.state
        codes = Counter(r[f"support_reason_{number}"] for r in rows)
        d = {
            **aggregate, **run, "support_reasons": {k: codes[k] for k in SUPPORT_CODES}, "LOSO": loso, "LOYO": loyo,
            "year_slices": years,
            "by_age_bin": {a: _aggregate([{**r, "age_value": r[name + "_by_age_bin"].get(a)} for r in rows],
                                        "age_value", len(e_ids)) for a in AGE_BINS},
            "strata": {axis: {key: {"E_g": len(bucket), **_aggregate(bucket, name, len(bucket))}
                             for key, bucket in by_axis.items()} for axis, by_axis in stratified.items()},
            "equal_age_weights": _aggregate(rows, name + "_age_equal", len(e_ids)),
        }
        if number == 2:
            d["weak_B0_minus_P"] = _aggregate(rows, "delta2_weak_B0_minus_P", len(e_ids))
            d["current_label_states"] = dict(Counter(r["post_D_Y_status"] for r in rows))
        diagnostic[name] = d
        input_scores = list(aggregate["security_means"].items())
        e2[name] = {
            "ordered_security_mean_input_sha256": sha(stable(input_scores)),
            "ordered_security_count": len(input_scores), "before_rng_state": before, "after_rng_state": after,
            "original_run_expected_calls_from_end_reached_and_frozen_gating": 2_000 if will_draw else 0,
            "original_call_count_evidence": "Completed sealed ledger proves the original runner returned from diagnose after this frozen E2 branch. "
                                            "Original call counter and bit stream were not separately persisted.",
            "display_recovery_actual_calls": run["rng_calls"],
            "original_distribution_direct_byte_comparison": "CANNOT_CONFIRM" if will_draw else "NOT_APPLICABLE",
            "restored_distribution_sha256": sha(stable(run["sampling_distribution_run_order"])),
            "recovery_quantile": run["q_0_025"],
        }
    e2["final_rng_state"] = rng.bit_generator.state
    return diagnostic, e2


def main():
    start = time.perf_counter()
    allow_e2 = sys.argv[1:] == ["--restore-deterministic-e2"]
    original_dir = RUN / "original_execution_delivery"
    original_dir.mkdir()
    original = OUT / NAMES["csv"]
    original = original.rename(original_dir / original.name)
    claim = RUN / "once_claim.json"
    market_claim = RUN / "market_execution_claim.json"
    preseal = RUN / "fixture_input_and_implementation_seal.json"
    sealed = RUN / "frozen_causal_ledger_and_scores.jsonl.gz"
    trace = RUN / "official.stderr"
    expect("portrait CSV exceeds its 9,500,000-byte bound" in trace.read_text(), "wrong recovery trigger")
    expect(original.stat().st_size > LIMIT, "original CSV did not exceed limit")
    expect(all(x.is_file() for x in (claim, market_claim, preseal, sealed)), "single-run evidence absent")
    scope = read(C / "scope.json")
    s = read(preseal)
    expect(all(fingerprint(Path(__file__).parent / n) == s["code"][n] for n in CODE), "drift in official source after gate")
    expect(fingerprint(preseal)["sha256"] == read(market_claim)["preseal_sha256"], "execution seal was not linked")
    pool = read(RUN / "pool_freeze.json")
    selected = pool["selected_ids"]
    expect(selected == read(market_claim)["universe"], "new confirmation uses a different universe")
    expect(pool["selected_pool_sha256"] == read(market_claim)["selected_pool_sha256"], "dataset lock differs")
    expect(set(selected) <= set(read(D / "pool.json")["allowed_security_ids"]), "universe exceeds signed allowed pool")
    source = read(C / "source_gate.json")
    legacy = code_module("act102_recovery_legacy_aggregate", Path(__file__).parent.parent / "qgqm_act100/pipeline.py", LEGACY_SHA)
    cards, events, score_rows, nodes = read_ended_ledger(sealed)
    expect(all(n.security in set(selected) for n in nodes), "sealed result includes unapproved securities")
    expected_score = {key for key, row in cards.items() if row["acceptance"]["primary_E"]}
    expect(expected_score == {r["episode"] for r in score_rows}, "E membership does not match frozen scores")
    overview, csv_audit = packed_csv_recovery(original, OUT / NAMES["csv"], cards, events, selected)
    pure = time.perf_counter()
    diagnostic, e2 = restore_diagnostics(score_rows, cards, nodes, selected, allow_e2)
    legacy_result = legacy_diagnostic(nodes, legacy.Graph)
    pure_elapsed = time.perf_counter() - pure
    e2.update(sealed_score_ledger=fingerprint(sealed), seed_utf8=SEED_TEXT, seed_value=SEED,
              NumPy=np.__version__, original_market_runs=1, D_predictions_reexecuted=0, scoring_reexecuted=0,
              market_row_reads=0, universe_redraws=0, fixtures_reexecuted=0)
    write_json(RUN / "same_run_delivery_restore_evidence.json", {
        "time": datetime.now().astimezone().isoformat(),
        "recovery_code": fingerprint(Path(__file__)), "original_csv": fingerprint(original),
        "original_exception": fingerprint(trace), "complete_same_run_ledger": fingerprint(sealed),
        "E2": e2, "csv": csv_audit,
    })
    gates = {cid: read(RUN / f"{cid}_result.json") for cid, _, _ in SPEC}
    expect(all(g["status"] == "PASS" for g in gates.values()), "original gate not 8/8")
    original_wall = trace.stat().st_mtime - scope["local_start_epoch"]
    fixture_compute = sum(g["seconds"] for g in gates.values())
    deadline = sealed.stat().st_birthtime - market_claim.stat().st_mtime
    source_rss = source["peak_rss_bytes"] / 1e6
    recovery_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6
    counts = Counter()
    for security in selected:
        counts.update(overview[security]["bar_statuses"])
    presence = sum(n for k, n in counts.items() if k not in ("LEGAL_NO_TRADE_SUSPENSION", "MISSING_DAILY_OBSERVATION"))
    timings = {
        "wall_seconds_to_local_receipt": time.time() - scope["local_start_epoch"],
        "wall_scope": "Local dispatch through recovered CSV and diagnostic verification, before final metadata and upload",
        "original_wall_seconds_to_presentation_exit": original_wall,
        "pure_compute_seconds": None,
        "original_pure_compute_exact": "CANNOT_CONFIRM: runner exited in its CSV writer before its in-memory timing structure was sealed.",
        "original_fixture_result_wall_seconds_sum": fixture_compute,
        "original_real_market_compute_plus_projection_upper_bound_from_file_times_seconds": deadline,
        "original_runner_peak_RSS_MB": None,
        "original_runner_peak_RSS_exact": "CANNOT_CONFIRM: original runner timing and RSS were in memory when delivery failed.",
        "source_auth_peak_RSS_MB": source_rss, "recovery_peak_RSS_MB": recovery_rss,
        "max_of_measured_other_phase_RSS_MB": max(source_rss, recovery_rss),
        "recovery_derived_aggregation_and_e2_seconds": pure_elapsed,
        "recovery_wall_interval_so_far_seconds": time.perf_counter() - start,
        "numpy": np.__version__, "timezone": "Asia/Shanghai",
    }
    state = {
        "task": "ACT-102", "status": PROTOCOL, "execution_status": PROTOCOL, "inference_status": INFERENCE,
        "protocol_mode": PROTOCOL, "market_first_run_completed": True,
        "fixture_pass_count": 8, "causal_fixtures": gates, "carrier": s["carrier"], "frozen_inputs": s["frozen_inputs"],
        "attestation": {k: v for k, v in read(D / "pool.json").items() if k in
                        ("attestation_id", "allowed_pool_count", "allowed_pool_sha256", "all_intersections_zero",
                         "excluded_sets_attested", "audit_level")},
        "pool": pool, "diagnostics": diagnostic,
        "legacy_transitive_component_diagnostics": legacy_result,
        "source_authentication": source, "implementation_seal": fingerprint(preseal), "ledger_archive": fingerprint(sealed),
        "ledger_D_cards": len(cards), "ledger_D_post_events": len(events),
        "source_projection_application_rows": {
            "daily_reconstructed_from_sealed_stock_status_counts": presence,
            "exact_adj_factor_and_suspend_d_counts": "CANNOT_CONFIRM: counters were in-memory at original CSV failure.",
            "selected_calendar_sessions": sum(counts.values()), "bar_statuses": dict(counts),
            "scope": "2018-06-01 identity-only qualifier, then selected U_V22 application materialization only; "
                     "shared Parquet pages can be internally decompressed under a member-bounded predicate.",
        },
        "governance": ZERO_GOVERNANCE, "csv_format": csv_audit, "csv_parity": "PASS",
        "timing": timings, "original_market_execution_claim": fingerprint(market_claim),
        "delivery_recovery": {
            "original_runner_exit_code": 1, "stage": "Presentation CSV size cap, after sealed research and score ledger",
            "original_oversize_CSV": fingerprint(original), "original_stderr": fingerprint(trace),
            "restore_evidence": fingerprint(RUN / "same_run_delivery_restore_evidence.json"), "E2": e2,
        },
        "cleanup": {"temporary_cache_files": 0, "temporary_cache_bytes": 0,
                    "preserved_originals": "Original over-limit CSV and stderr held as failed delivery-stage evidence, not cache."},
    }
    paths = {key: OUT / filename for key, filename in NAMES.items()}
    write_json(paths["summary"], {**state, "securities": overview})
    text = report(state)
    with paths["report"].open("x", encoding="utf-8") as f:
        f.write(text + (
            "\n## 交付恢复与计量缺口\n\n"
            "正式任务完成市场检验并写入冻结账本后，原 CSV 超过 9.5 MB，写出阶段退出。"
            "此版从原 CSV 和同次冻结账本恢复四件，未重跑任何行情、资格、夹具、预测或评分。"
            "紧凑 CSV 中，episode_ref 指向对应 D 卡 payload_record_id。episode_id、known_at、w_D 可从原封装完整恢复。"
            "δ1 条件重抽样分布依据同次封存的 99 股原始评分均值确定性恢复。δ2 覆盖未达门槛，随机调用为 0。"
            "首次进程的原内存随机分布、原纯算总秒数和原运行峰值 RSS 缺少直接保存，均记 CANNOT_CONFIRM。\n"
        ))
    manifest = {key: fingerprint(paths[key]) for key in ("summary", "csv", "report")}
    receipt = {key: value for key, value in state.items() if key not in ("diagnostics", "legacy_transitive_component_diagnostics")}
    receipt["E_V22"] = diagnostic["E_V22"]
    receipt["diagnostic_endpoints"] = {
        key: {k: diagnostic[key][k] for k in ("security_equal_weight_mean", "daily_equal_weight_mean", "objects_scored",
                                             "support_securities", "coverage", "diagnostic_support_status", "rng_calls", "q_0_025")}
        for key in ("delta1", "delta2")
    }
    receipt["artifacts"] = {**manifest, "receipt": {"name": NAMES["receipt"], "exact_self_binding": "preupload_exact_manifest.json"}}
    write_json(paths["receipt"], receipt)
    manifest["receipt"] = fingerprint(paths["receipt"])
    write_json(RUN / "preupload_exact_manifest.json", manifest)
    print(json.dumps({"status": PROTOCOL, "E": diagnostic["E_V22"], "delta1": receipt["diagnostic_endpoints"]["delta1"],
                      "delta2": receipt["diagnostic_endpoints"]["delta2"], "bytes": {k: v["size"] for k, v in manifest.items()}},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
