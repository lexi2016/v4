"""Sequential IS decisions, immutable lock, and a single held-out invocation."""
from __future__ import annotations

import csv
import gzip
from pathlib import Path

import numpy as np
import pandas as pd

import whitebox_data as inputs
from whitebox_account import annual, replay, stats
from whitebox_features import DIMENSIONS, board_industry, make_features, outcomes, portraits, summary
from whitebox_rules import SORTS, autopsy, gate_a, mutate, pick_whitebox, r1_rules

SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parent
LOCK_NAME = "W4_RSI_LOOP_FINAL_LOCK.json"
CODE = ("run_loop.py", "whitebox_data.py", "whitebox_account.py", "whitebox_features.py",
        "whitebox_rules.py", "whitebox_rounds.py", "test_loop.py")
COMPARATORS = ("V4_DUALCORE", "B1-60", "OLD28_R1")
STRATEGIES = ("A", "B_H10", "B_H20", "C")
CUSTODY_NAME = "OOS_ANALYSIS_AUTHORIZATION.json"
GATE = {
    "common": ["CAGR > 0", "Sharpe > 0", "at least 30 closed trades",
               "greater day-matched Top200 lift than V4_DUALCORE at 60 bp"],
    "A": ["60 bp Sharpe > V4_DUALCORE", "60 bp MaxDD >= V4_DUALCORE",
          "60 bp CAGR >= V4_DUALCORE"],
    "B": ["60 bp Sharpe > V4_DUALCORE", "60 bp MaxDD >= V4_DUALCORE"],
    "C": ["60 bp Sharpe > V4_DUALCORE", "100 bp CAGR > 0"],
}


def local_hashes():
    return {name: inputs.digest(SOURCE / name) for name in CODE}


def log(phase, what, **values):
    print({"phase": phase, "event": what, **values}, flush=True)


def write_rows(path, rows):
    if not rows:
        raise ValueError(f"REFUSE_EMPTY_ARTIFACT {path.name}")
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def row_indexes(stage, frame):
    tape = stage.tape
    days = np.searchsorted(tape.days, frame.trade_date.to_numpy(dtype="datetime64[D]"))
    raw_codes = frame.ts_code.to_numpy(dtype=str)
    symbols = np.searchsorted(tape.codes, raw_codes)
    if (np.any(days < stage.start) or np.any(days >= stage.stop)
            or np.any(symbols >= len(tape.codes)) or np.any(tape.codes[symbols] != raw_codes)
            or not np.array_equal(tape.days[days], frame.trade_date.to_numpy(dtype="datetime64[D]"))
            or not tape.common_pool[days, symbols].all()
            or not frame.ts_code.str.fullmatch(r"(0|3)\d{5}\.SZ|6\d{5}\.SH").all()):
        raise ValueError("INCUMBENT_NOT_ON_FROZEN_CALENDAR_AND_COMMON_POOL")
    return days, symbols


def rosters(stage):
    pure = stage.baselines.query('arm in ["B1-60", "OLD28_R1"]').copy()
    if (pure.empty or pure.duplicated(["trade_date", "arm", "ts_code"]).any()
            or pure.duplicated(["trade_date", "arm", "rank"]).any()
            or not pure["rank"].between(1, 5).all()):
        raise ValueError("PURE_RANK_TOP5_IDENTITY_MISMATCH")
    pure_d, pure_c = row_indexes(stage, pure)
    pure_rows = {"signal": pure_d, "code": pure_c, "arm": pure.arm.to_numpy(dtype=str)}

    if stage.incumbent is None:
        raise ValueError("MISSING_OWNER_W2_FULL_RANK_INTENTS")
    inc = stage.incumbent
    if (set(inc.columns) != {"trade_date", "arm", "ts_code", "rank", "leg", "holding_sessions", "weight"}
            or not inc.arm.eq("V4_DUALCORE").all() or not inc.leg.isin(["B1", "PFT"]).all()
            or inc.duplicated(["trade_date", "leg", "ts_code"]).any()
            or inc.duplicated(["trade_date", "leg", "rank"]).any()
            or not inc.holding_sessions.eq(inc.leg.map({"B1": 10, "PFT": 5})).all()
            or not np.isfinite(inc.weight).all() or not inc.weight.between(0., 1., inclusive="right").all()):
        raise ValueError("W2_OWNER_INTENT_SCHEMA_OR_IDENTITY_MISMATCH")
    if inc.empty:
        raise ValueError("EMPTY_W2_INTENTS")
    inc_d, inc_c = row_indexes(stage, inc)
    n = stage.stop - stage.start
    ranks = [[(), ()] for _ in range(n)]
    weights = [[None, None] for _ in range(n)]
    leg_index = inc.leg.map({"B1": 0, "PFT": 1}).to_numpy()
    idx = np.lexsort((inc["rank"].to_numpy(), leg_index, inc_d))
    inc_d, inc_c, leg_index = inc_d[idx], inc_c[idx], leg_index[idx]
    raw_ranks, raw_weights = inc["rank"].to_numpy()[idx], inc.weight.to_numpy()[idx]
    ends = np.r_[0, np.flatnonzero((np.diff(inc_d) != 0) | (np.diff(leg_index) != 0)) + 1, len(inc_d)]
    for start, stop in zip(ends[:-1], ends[1:], strict=True):
        d, leg = inc_d[start], leg_index[start]
        if not np.array_equal(raw_ranks[start:stop], np.arange(1, stop - start + 1)):
            raise ValueError(f"W2_ORDER_NOT_CONTIGUOUS {d=} {leg=}")
        if not np.all(raw_weights[start:stop] == raw_weights[start]):
            raise ValueError(f"W2_PER_LEG_WEIGHT_NOT_EQUAL {d=} {leg=}")
        if leg == 1 and stage.raw_regimes[d] != "R1":
            raise ValueError(f"OLD28_R1_MISROUTED {d=}")
        ranks[d - stage.start][leg] = tuple(map(int, inc_c[start:stop]))
        weights[d - stage.start][leg] = float(raw_weights[start])
    stage.baselines = None
    stage.incumbent = None
    return pure_rows, tuple(map(tuple, ranks)), tuple(map(tuple, weights))


def hit_parts(stage, result, events):
    take = [x for x in events if x["status"] != "UNRESOLVED_ENTRY_BOUNDARY"]
    if not take:
        return {"top200_hits": 0, "top200_observed": 0, "top200_hit_rate": None,
                "top200_expected_rate": None, "top200_lift": None, "filled_top200_lift": None}
    d = np.array([x["signal_index"] for x in take]) - stage.start
    c = np.array([x["code_index"] for x in take])
    actual = result.strict[d, c]
    observed = np.isfinite(actual)
    pool_obs = np.isfinite(result.strict).sum(axis=1)
    pool_p = np.divide(np.nansum(result.strict, axis=1), pool_obs,
                       out=np.full(len(pool_obs), np.nan), where=pool_obs > 0)
    base = pool_p[d]
    obs_n = int(observed.sum())
    hits = int(np.nansum(actual))
    expected = float(base[observed].mean()) if obs_n else None
    filled = np.array([x["entry_date"] is not None for x in take]) & observed
    hit_rate = hits / obs_n if obs_n else None
    return {"top200_hits": hits, "top200_observed": obs_n, "top200_hit_rate": hit_rate,
            "top200_expected_rate": expected, "top200_lift": float(hit_rate / expected) if expected else None,
            "filled_top200_lift": float(actual[filled].sum() / base[filled].sum()) if base[filled].sum() else None}


def score_book(stage, result, label, split, round_, cost, book, ref, horizon):
    performance = stats(book, baseline=ref)
    return {"split": split, "round": round_, "arm": label, "cost_bp": cost, "horizon": horizon,
            **performance, **hit_parts(stage, result, book.trades)}


def comparator_books(stage, ranks, weights, cost):
    return {
        "V4_DUALCORE": replay(stage, "V4_DUALCORE", cost, ranks, ("B1", "PFT"), (10, 5),
                              reference="W2", weights=weights),
        "B1-60": replay(stage, "B1-60", cost, tuple((row[0],) for row in ranks), ("B1",), (10,)),
        "OLD28_R1": replay(stage, "OLD28_R1", cost, tuple((row[1],) for row in ranks), ("PFT",), (5,)),
    }


def replay_strategies(stage, features, specs, ranks, weights, *, cost, kinds):
    output = {}
    if "A" in kinds:
        mask = gate_a(stage, features, specs["A"])
        output["A"] = replay(stage, "A", cost, ranks, ("B1", "PFT"), (10, 5),
                             reference="W2", gate=mask, weights=weights)
    if "B" in kinds:
        plan, _ = pick_whitebox(stage, features, specs["B"], "B")
        for horizon in (10, 20):
            label = f"B_H{horizon}"
            output[label] = replay(stage, label, cost, plan, ("WHITEBOX",), (horizon,))
    if "C" in kinds:
        plan, _ = pick_whitebox(stage, features, specs["C"], "C")
        output["C"] = replay(stage, "C", cost, plan, ("WHITEBOX",), (1,))
    return output


def realized_diagnostics(stage, result, book):
    closed = [x for x in book.trades if x["status"] == "CLOSED"]
    net = np.asarray([x["net_return"] for x in closed])
    d = np.asarray([x["signal_index"] - stage.start for x in closed], dtype=int)
    c = np.asarray([x["code_index"] for x in closed], dtype=int)
    known = result.strict[d, c]
    misses, wins = net[known == 0.], net[known == 1.]
    unknown = ~np.isfinite(known)
    left = summary(misses)
    def worst(criterion):
        return [{key: x[key] for key in ("signal_date", "market_regime", "code", "net_return")}
                for x in sorted((x for x in closed if criterion(x)),
                                key=lambda x: (x["net_return"], x["signal_date"], x["code"]))[:10]]
    return {
        "arm": book.daily[0]["arm"], "cost_bp": book.daily[0]["cost_bp"],
        "closed": len(closed), "loss_n": int((net < 0).sum()),
        "loss_distribution": summary(net[net < 0]), "miss_n": left["n"], "miss_p5": left["p5"],
        "miss_distribution": left, "hit_distribution": summary(wins), "top200_unknown_closed": int(unknown.sum()),
        "worst_losers": worst(lambda x: x["net_return"] < 0.),
        "drawdown_years": [
            {**period, "loss_n": sum(1 for x in closed if x["net_return"] < 0.
                                        and x["signal_date"][:4] == str(period["year"])),
             "worst_losers": worst(lambda x: x["net_return"] < 0.
                                  and x["signal_date"][:4] == str(period["year"]))}
            for period in annual(book) if period["year"] in (2008, 2015, 2018, 2021)
        ],
    }


def objective(card):
    calmar, sharpe, left = card["calmar"], card["sharpe"], card["p5"]
    return tuple(float("-inf") if item is None else item for item in (calmar, sharpe, left))


def evaluate_outcome(primary, native, stress_100=None):
    def gt(left, right):
        return left is not None and right is not None and left > right
    def ge(left, right):
        return left is not None and right is not None and left >= right
    arm = primary["arm"][0]
    checks = {
        "positive_cagr": gt(primary["cagr"], 0.),
        "positive_sharpe": gt(primary["sharpe"], 0.),
        "closed_trades_at_least_30": primary["closed_trades"] >= 30,
        "top200_lift_higher_than_dualcore": gt(primary["top200_lift"], native["top200_lift"]),
        "sharpe_higher_than_dualcore": gt(primary["sharpe"], native["sharpe"]),
    }
    if arm in ("A", "B"):
        checks["maxdd_no_worse_than_dualcore"] = ge(primary["maxdd"], native["maxdd"])
    if arm == "A":
        checks["cagr_no_worse_than_dualcore"] = ge(primary["cagr"], native["cagr"])
    if arm == "C":
        checks["100bp_positive_cagr"] = stress_100 is not None and gt(stress_100["cagr"], 0.)
    return {"checks": checks,
            "verdict": "CANDIDATE_FOR_REDTEAM" if all(checks.values()) else "STOP_LOSS_TOMBSTONE"}


def save_recent(path, stage, features, result):
    names = tuple(name for columns in DIMENSIONS.values() for name in columns)
    # Local evidence keeps the full board for each mature recent signal day.
    rows = 0
    columns = ("trade_date", "ts_code", "market_regime", "label", "legacy_winner",
               "static_industry", "static_industry_asof", "current_market_cap", "market_cap_asof", *names)
    with path.open("xb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as stream:
            import io
            with io.TextIOWrapper(stream, encoding="utf-8", newline="") as text:
                writer = csv.writer(text)
                writer.writerow(columns)
                for local, win in enumerate(result.strict):
                    d = stage.start + local
                    day = str(stage.tape.days[d])
                    if day < "2025-01-01":
                        continue
                    ids = np.flatnonzero(win == 1.)
                    if not len(ids):
                        continue
                    for ix in ids:
                        code = str(stage.tape.codes[ix])
                        industry, map_date = stage.industry.get(code, ("", ""))
                        cap, cap_date = stage.cap.get(code, ("", ""))
                        writer.writerow([day, code, stage.raw_regimes[d], "STRICT_BUYABLE_CLOSE_H2_TOP200",
                                         int(result.legacy[local, ix] == 1.), industry, map_date, cap, cap_date,
                                         *(format(float(features[name][d, ix]), ".6g")
                                           if np.isfinite(features[name][d, ix]) else "" for name in names)])
                        rows += 1
    return rows


def common_outputs(out, stage, features, result, pure, split):
    aut, candidates, all_rows = autopsy(stage, features, result, pure, split)
    write_rows(out / "BASELINE_WHITEBOX_AUTOPSY.csv", aut)
    write_rows(out / "TOP200_MULTIDIM_PORTRAIT.csv", portraits(stage, features, result, split))
    write_rows(out / "TOP200_INDUSTRY_DIAGNOSTICS.csv", board_industry(stage, result, split))
    return candidates, all_rows


def save_books(out, entries, split):
    annual_rows, daily_rows, trade_rows = [], [], []
    for round_, book in entries:
        first = book.daily[0]
        meta = {"split": split, "round": round_, "arm": first["arm"], "cost_bp": first["cost_bp"]}
        annual_rows.extend({**meta, **period} for period in annual(book))
        daily_rows.extend({**meta, **day} for day in book.daily)
        since = (x for x in book.trades if x["net_return"] is not None)
        for event in sorted(since, key=lambda x: (x["net_return"], x["signal_date"], x["code"]))[:200]:
            trade_rows.append({**meta, **event})
        if book.trades:
            counts = pd.DataFrame(book.trades)
            for (status, leg), values in counts.groupby(["status", "leg"], sort=True):
                trade_rows.append({**meta, "status": status, "leg": leg, "status_count": len(values)})
        else:
            trade_rows.append({**meta, "status": "NO_INTENTS", "status_count": 0})
    write_rows(out / "ANNUAL_RETURNS.csv", annual_rows)
    write_rows(out / "EQUITY_DAILY.csv", daily_rows)
    write_rows(out / "TRADE_DIAGNOSTICS.csv", trade_rows)


def verify_is_evidence(manifest_path, manifest, smoke_path, sandbox_path):
    sha = inputs.digest(manifest_path)
    evidence = inputs.read_json(smoke_path)
    witness = inputs.validate_witness(inputs.read_json(sandbox_path), manifest)
    profile = ROOT / "control/is.bound.sandbox.sb"
    allowed = {row["key"]: row["path"] for row in witness["allowed_input_opens"]}
    if (evidence.get("status") != "PASS" or evidence.get("effective_denominator_rate", 0.) < .80
            or evidence.get("legacy_effective_denominator_rate", 0.) < .80
            or tuple(day["trade_date"] for day in evidence.get("days", ())) != inputs.SMOKE_DAYS
            or evidence.get("manifest_sha256") != sha
            or evidence.get("input_sha256") != {key: row["sha256"] for key, row in manifest["files"].items()}
            or evidence.get("smoke_code_sha256") != inputs.digest(SOURCE / "whitebox_data.py")
            or evidence.get("reference_sha256") != inputs.reference_hashes()
            or witness.get("profile_path") != str(profile)
            or witness.get("profile_sha256") != inputs.digest(profile)
            or witness.get("IS_inputs_manifest_sha256") != sha
            or any(allowed.get(key) != row["path"] for key, row in manifest["files"].items())):
        raise ValueError("IS_SMOKE_OR_SANDBOX_NOT_BOUND_TO_CURRENT_CODE_AND_INPUTS")
    return evidence, witness


def horizon_of(name):
    return {"A": "H10/H5", "V4_DUALCORE": "H10/H5", "B1-60": "H10", "OLD28_R1": "H5",
            "B_H10": "H10", "B_H20": "H20", "C": "H1"}[name]


def run_is(manifest_path, out, smoke_path, sandbox_path):
    split = "IS_2008_2021"
    lock_path = out / LOCK_NAME
    if lock_path.exists():
        raise FileExistsError(lock_path)
    manifest = inputs.source_manifest(manifest_path, is_only=True)
    evidence, witness = verify_is_evidence(manifest_path, manifest, smoke_path, sandbox_path)
    log(split, "bound_smoke_and_sandbox", strict_smoke=evidence["effective_denominator_rate"])
    stage = inputs.read_stage(manifest, phase="is")
    pure, ranks, weights = rosters(stage)
    log(split, "tape_and_rank_rosters_ready", rows=len(stage.tape.days), codes=len(stage.tape.codes))
    features = make_features(stage)
    result = outcomes(stage)
    candidates, control = common_outputs(out, stage, features, result, pure, split)
    specs, pains = r1_rules(candidates, control)
    baseline = comparator_books(stage, ranks, weights, 60)
    compare = baseline["V4_DUALCORE"]
    entries = [("R1", book) for book in baseline.values()]
    all_scores = [score_book(stage, result, name, split, "R1", 60, book, compare, horizon_of(name))
                  for name, book in baseline.items()]
    log(split, "R1_complete", adverse_cell=pains[0]["profile_bucket"])

    second = replay_strategies(stage, features, specs, ranks, weights, cost=60, kinds=("A", "B", "C"))
    stress = replay_strategies(stage, features, specs, ranks, weights, cost=100, kinds=("C",))["C"]
    entries.extend(("R2", book) for book in (*second.values(), stress))
    second_scores = {name: score_book(stage, result, name, split, "R2", 60, book, compare, horizon_of(name))
                     for name, book in second.items()}
    all_scores.extend(second_scores.values())
    all_scores.append(score_book(stage, result, "C", split, "R2", 100, stress, compare, "H1"))
    diagnostics = [realized_diagnostics(stage, result, book) for book in second.values()]
    kind, mutated, mutation = mutate(specs, diagnostics)
    log(split, "R2_complete", selected_mutation=mutation["mutation"], arm=kind)

    third_specs = {**specs, kind: mutated}
    third = replay_strategies(stage, features, third_specs, ranks, weights, cost=60, kinds=(kind,))
    third_scores = {name: score_book(stage, result, name, split, "R3_MUTATION", 60, book, compare, horizon_of(name))
                    for name, book in third.items()}
    selected_b = max(("B_H10", "B_H20"), key=lambda name: objective(second_scores[name]))
    compare_name = selected_b if kind == "B" else kind
    keep = objective(third_scores[compare_name]) > objective(second_scores[compare_name])
    final_specs = third_specs if keep else specs
    final_books = {**second, **third} if keep else second.copy()
    final_c_stress = stress
    if kind == "C":
        mutation_stress = replay_strategies(stage, features, third_specs, ranks, weights, cost=100, kinds=("C",))["C"]
        entries.append(("R3_MUTATION", mutation_stress))
        all_scores.append(score_book(stage, result, "C", split, "R3_MUTATION", 100, mutation_stress, compare, "H1"))
        if keep:
            final_c_stress = mutation_stress
    entries.extend(("R3_MUTATION", book) for book in third.values())
    all_scores.extend(third_scores.values())
    final_scores = {name: score_book(stage, result, name, split, "R3_FINAL", 60, book, compare, horizon_of(name))
                    for name, book in final_books.items()}
    entries.extend(("R3_FINAL", book) for book in (*final_books.values(), final_c_stress))
    all_scores.extend(final_scores.values())
    all_scores.append(score_book(stage, result, "C", split, "R3_FINAL", 100, final_c_stress, compare, "H1"))
    choice_b = max(("B_H10", "B_H20"), key=lambda name: objective(final_scores[name]))
    write_rows(out / "RSI_SCORECARD.csv", all_scores)
    save_books(out, entries, split)
    finding = {
        "split": split, "R1": {"worst_cells": pains, "all_incumbent_pure_top5": control},
        "R2": {"strategies": specs, "drawdowns_losses_and_misses": diagnostics},
        "R3": {**mutation, "applied_once": True, "retained": keep, "comparison_arm": compare_name,
               "comparator": ["calmar descending", "sharpe descending", "trade p5 descending"],
               "B_primary_horizon": choice_b, "finalized": final_specs},
    }
    inputs.write_json(out / "RSI_FINDINGS.json", finding)
    trace = {path.name: inputs.digest(path) for path in sorted(out.glob("*.csv"))}
    trace["RSI_FINDINGS.json"] = inputs.digest(out / "RSI_FINDINGS.json")
    lock = {
        "task": inputs.TASK, "status": "FROZEN_IS_ONLY", "safety": inputs.SAFETY,
        "FIT": 0, "IS_2022_plus_quote_bytes": witness["IS_2022_plus_quote_bytes"],
        "IS_2022_plus_parquet_footer_bytes": witness["IS_2022_plus_parquet_footer_bytes"],
        "IS_2022_plus_read_bytes": witness["IS_2022_plus_read_bytes"],
        "IS_end": inputs.CUTOFF, "IS_start": inputs.IS_FIRST,
        "OOS_scope": "REVEALED_DEV_OOT_2022_2026", "OOS_start": inputs.OOS_FIRST, "OOS_end": inputs.OOS_END,
        "OOS_attempts_permitted": 1, "OOS_verdict_gate": GATE,
        "source_sha256": local_hashes(), "reference_sha256": inputs.reference_hashes(),
        "IS_manifest": {"path": str(manifest_path.resolve()), "sha256": inputs.digest(manifest_path)},
        "IS_inputs": manifest["files"], "IS_output_sha256": trace,
        "smoke_receipt": {"path": str(smoke_path.resolve()), "sha256": inputs.digest(smoke_path),
                          "rate": evidence["effective_denominator_rate"]},
        "sandbox_proof": {"path": str(sandbox_path.resolve()), "sha256": inputs.digest(sandbox_path),
                          "profile_sha256": witness["profile_sha256"]},
        "rsi_evolution": finding["R3"], "r2_rules": specs,
        "r3_attempted_rules": third_specs, "final_rules": final_specs,
        "final_rule_sha256": {arm: inputs.canonical_hash(rule) for arm, rule in final_specs.items()},
        "r2_rule_sha256": {arm: inputs.canonical_hash(rule) for arm, rule in specs.items()},
        "r3_attempted_rule_sha256": {arm: inputs.canonical_hash(rule) for arm, rule in third_specs.items()},
        "rank_keys": SORTS, "B_primary_horizon": choice_b,
        "residual": "A: 60-session paired analytic OLS intercept divided by sample residual SD plus 1e-8; 45 pairs",
        "target": "STRICT_BUYABLE_CLOSE_H2_TOP200; legacy W4 H2 parallel denominator; outcome labels never rank.",
        "position_buckets": {"LOW": "POS250 < .20", "MID": ".20 <= POS250 <= .60", "HIGH": "POS250 > .60"},
        "industry": "STATIC_INDUSTRY_EXPLORATORY_ONLY; no market-cap/industry PIT certification; diagnostics only.",
        "market_cap": "Historical AMT20 cross-sectional proxy, ASYM_ILLIQ. Optional recent snapshot descriptive only.",
        "population": inputs.PROXY_DISCLOSURE,
        "account": {
            "entry": "D+1 raw cent strict nominal opening proxy; unknown and upper-limit opens rejected",
            "exit": "scheduled Hth session after entry open, retry prospective lower-lock/unknown exits until phase end",
            "fees": "30/30 bp main, 20/20 bp OOS contrast, 50/50 bp only for C; one charge per external side",
            "mark": "daily adjusted close; carried last known value if missing; never force-liquidated at boundary",
            "positions": "segregated rotating 5-seat slots with independent cash, no same-symbol cross-leg netting",
            "baseline": "W2 incumbent close-time ordered candidate source, confirmed B1 tiers, raw R1 OLD28, W2 "
                        "0.50 cash route. Common strict independent-slot replay proxy; published W2 native NAV "
                        "and its cross-leg netting are distinct.",
            "windows": "Every phase starts flat; pre-period price history warms only causal features. No IS trade matures with OOS quotes.",
        },
    }
    lock["lock_sha256"] = inputs.canonical_hash(lock)
    inputs.write_json(lock_path, lock)
    log(split, "R3_LOCK_WRITTEN", path=str(lock_path), sha256=inputs.digest(lock_path),
        mutation_retained=keep, B_primary_horizon=choice_b)


def verify_lock(lock_path, expected_sha):
    if not lock_path.is_absolute():
        lock_path = lock_path.resolve()
    if (lock_path.name != LOCK_NAME or lock_path.is_symlink()
            or not lock_path.is_relative_to(ROOT / "is") or inputs.digest(lock_path) != expected_sha):
        raise ValueError("OOS_LOCK_FILE_NOT_CANONICAL_OR_SHA_MISMATCH")
    lock = inputs.read_json(lock_path)
    payload = {key: value for key, value in lock.items() if key != "lock_sha256"}
    if (lock.get("lock_sha256") != inputs.canonical_hash(payload)
            or lock.get("safety") != inputs.SAFETY or lock.get("status") != "FROZEN_IS_ONLY"
            or lock.get("task") != inputs.TASK or lock.get("FIT") != 0
            or lock.get("IS_2022_plus_quote_bytes") != 0
            or lock.get("IS_2022_plus_parquet_footer_bytes") != 0
            or lock.get("IS_2022_plus_read_bytes") != 0
            or lock.get("source_sha256") != local_hashes()
            or lock.get("reference_sha256") != inputs.reference_hashes()
            or lock.get("OOS_verdict_gate") != GATE or lock.get("rank_keys") != SORTS
            or lock.get("OOS_attempts_permitted") != 1 or lock.get("OOS_start") != inputs.OOS_FIRST
            or lock.get("OOS_end") != inputs.OOS_END):
        raise ValueError("OOS_LOCK_FIELDS_OR_CODE_MISMATCH")
    for role in ("IS_manifest", "smoke_receipt", "sandbox_proof"):
        item = lock[role]
        if inputs.digest(item["path"]) != item["sha256"]:
            raise ValueError(f"OOS_LOCK_IS_PROOF_CHANGED_{role}")
    for role in ("final", "r2", "r3_attempted"):
        rules = lock[f"{role}_rules"]
        if set(rules) != {"A", "B", "C"} or any(not 1 <= len(group) <= 4 for group in rules.values()):
            raise ValueError("OOS_LOCK_RULE_COUNT_MISMATCH")
        if {key: inputs.canonical_hash(rule) for key, rule in rules.items()} != lock[f"{role}_rule_sha256"]:
            raise ValueError("OOS_LOCK_RULE_SHA_MISMATCH")
    return lock


def run_oos(manifest_path, out, lock_path, expected_sha, custody):
    split = "REVEALED_DEV_OOT_2022_2026"
    auth_path = ROOT / "oos" / CUSTODY_NAME
    if (custody.resolve() != auth_path or custody.is_symlink()
            or not out.resolve().is_relative_to(ROOT / "oos")):
        raise ValueError("OOS_ATTEMPT_NOT_AT_AUTHORIZED_RUN_PATH")
    lock = verify_lock(lock_path, expected_sha)
    marker = inputs.claim_once(auth_path, manifest_path, expected_sha)
    log(split, "one_attempt_claimed", marker=str(marker), lock_sha256=expected_sha)
    manifest = inputs.read_json(manifest_path)
    proof = manifest.get("stage1_lock") or {}
    if (proof.get("sha256") != expected_sha or Path(proof.get("path", "")).resolve() != lock_path.resolve()):
        raise ValueError("OOS_MANIFEST_NOT_BOUND_TO_LOCK")
    if "industry" in lock["IS_inputs"] and (
            manifest["files"].get("industry", {}).get("sha256") != lock["IS_inputs"]["industry"]["sha256"]):
        raise ValueError("STATIC_INDUSTRY_DIAGNOSTIC_SNAPSHOT_CHANGED")
    manifest = inputs.source_manifest(manifest_path, is_only=False)
    stage = inputs.read_stage(manifest, phase="oos")
    pure, ranks, weights = rosters(stage)
    log(split, "tape_and_rank_rosters_ready", rows=len(stage.tape.days), codes=len(stage.tape.codes))
    features = make_features(stage)
    result = outcomes(stage)
    common_outputs(out, stage, features, result, pure, split)
    entries, cards, per_cost = [], [], {}
    for cost in (60, 40):
        official = comparator_books(stage, ranks, weights, cost)
        compare = official["V4_DUALCORE"]
        final = replay_strategies(stage, features, lock["final_rules"], ranks, weights, cost=cost,
                                  kinds=("A", "B", "C"))
        pool = {**official, **final}
        entries.extend(("OOS", book) for book in pool.values())
        cost_cards = {name: score_book(stage, result, name, split, "OOS", cost, book, compare, horizon_of(name))
                      for name, book in pool.items()}
        per_cost[cost] = cost_cards
        cards.extend(cost_cards.values())
    stress = replay_strategies(stage, features, lock["final_rules"], ranks, weights, cost=100, kinds=("C",))["C"]
    benchmark = next(book for round_, book in entries
                     if book.daily[0]["arm"] == "V4_DUALCORE" and book.daily[0]["cost_bp"] == 60)
    card_100 = score_book(stage, result, "C", split, "OOS_STRESS", 100, stress, benchmark, "H1")
    cards.append(card_100)
    entries.append(("OOS_STRESS", stress))
    best_b = lock["B_primary_horizon"]
    if best_b not in ("B_H10", "B_H20"):
        raise ValueError("OOS_INVALID_FROZEN_B_PRIMARY")
    compare = per_cost[60]["V4_DUALCORE"]
    verdict = {key: evaluate_outcome(per_cost[60][key], compare, card_100) for key in STRATEGIES}
    findings = {
        "split": split, "status": "COMPLETE", "one_attempt_claim_sha256": inputs.digest(marker),
        "lock_sha256": expected_sha, "manifest_sha256": inputs.digest(manifest_path),
        "OOS_GATE": GATE, "verdicts": {"A": verdict["A"], "B": {**verdict[best_b], "primary": best_b}, "C": verdict["C"]},
        "B_both_horizons": {key: verdict[key] for key in ("B_H10", "B_H20")},
        "current_market_cap": ("DESCRIPTIVE_RECENT_SNAPSHOT" if stage.cap else "CANNOT_CONFIRM_NO_ADMITTED_SNAPSHOT"),
        "historical_pit_market_cap": "CANNOT_CONFIRM",
        "industry_snapshot_once": "STATIC_INDUSTRY_EXPLORATORY_ONLY",
        "owner_scope": inputs.SCOPE, "pit_certified": False,
    }
    for row in cards:
        if row["arm"] in verdict and row["cost_bp"] == 60:
            row["verdict"] = verdict[row["arm"]]["verdict"]
    write_rows(out / "RSI_SCORECARD.csv", cards)
    save_books(out, entries, split)
    findings["recent_rows"] = save_recent(out / "TOP200_RECENT_2025_2026_SAMPLES.csv.gz", stage, features, result)
    findings["output_sha256"] = {path.name: inputs.digest(path) for path in sorted(out.iterdir()) if path.is_file()}
    inputs.write_json(out / "RSI_FINDINGS.json", findings)
    log(split, "one_attempt_complete", verdicts={key: value["verdict"] for key, value in findings["verdicts"].items()},
        recent_rows=findings["recent_rows"])
