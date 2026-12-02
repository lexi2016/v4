"""Compute four HAC specifications on the frozen ACT-081 packaged daily result vectors."""
import argparse
import codecs
from collections import Counter
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json
from math import erfc, fsum, sqrt
import os
from pathlib import Path
import sys
from zipfile import ZipFile

import numpy as np


PACK_SHA = "6cc30dfcb1292fecfb9bf58c044bd79f2686e503cb08416b0cae9a2dde24ba66"
PACK_SIZE = 152950
PACK_ID = "17j8S_4vqTIByKWqBTOruiz4nbKcyE5V1"
CONTRACT = {
    "id": "1fb_mbwiZi4aG598ZpolglWe4fT2bhG9BTVXo9dsNqWE",
    "revision_id": "AHj4eMQ53eU7ZqUYHpHrit9TM2VLLbwBn0JMj2i6K7AbCH7P3m_JU6tY_qjoLXJgF9VxQL_gwMJHzaHTpy-i3hKyG9O65SEmurj_Zt0Twa4",
    "frozen_snapshot_sha256": "8277f119d81ffa3a8ab307d47a1b39ded32c90c33c0a81fdb4694f8afc2c174d",
    "section": "4",
}
PRIMARY = "ACT081_PRIMARY_HYPOTHESES_RESULTS.json"
RECEIPT = "ACT081_DENOMINATOR_AND_QA_RECEIPT.json"
MANIFEST = "ACT081_PACKAGE_MANIFEST.json"
PRE_FREEZE = "execution/PREOUTCOME_FREEZE.json"
IMPL_FREEZE = "execution/STAGE_B_IMPLEMENTATION_FREEZE.json"
PACKAGE_MEMBERS = {
    PRIMARY, RECEIPT, MANIFEST, PRE_FREEZE, IMPL_FREEZE,
    "ACT081_DESCRIPTIVE_SLICES.json", "ACT081_EXECUTIVE_SUMMARY.md",
    "code/bound.py", "code/qa.py", "code/report_recover.py", "code/run_a.py",
    "code/run_b.py", "code/stage_a.py", "code/stage_b.py", "code/stats.py",
}
START, END, TRADE_DAYS = date(2019, 1, 1), date(2023, 12, 31), 1214
SPECS = (
    ("SPEC_ORIG_CALENDAR_LAG5", "NATURAL_DAYS", 5),
    ("SPEC_TRADING_LAG4", "MARKET_TRADING_DAYS", 4),
    ("SPEC_TRADING_LAG5", "MARKET_TRADING_DAYS", 5),
    ("SPEC_TRADING_LAG9", "MARKET_TRADING_DAYS", 9),
)
VECTORS = {"absolute": "event_net", "increment": "event_minus_control_on_paired_dates"}
HYPOTHESES = {"H1": "原始 B1", "H2": "原始 B1 × 750 日 LOW"}
FIELDS = ("mean", "se", "t", "p_one_sided", "holm_p")
DECISION = "STOP_LOSS_DESCRIPTIVE_ONLY"
GUARDS = {"RESEARCH_ONLY": True, "S_FIT": 0, "B_FIT": 0, "PRODUCTION_ALLOWED": False,
          "buy_gate_updated": False, "orders_sent": False}


def hash_bytes(raw):
    return sha256(raw).hexdigest()


def require(condition, label):
    if not condition:
        raise ValueError(label)


def read_package(path):
    raw = path.read_bytes()
    require(len(raw) == PACK_SIZE and hash_bytes(raw) == PACK_SHA, "ACT-081 package pin mismatch")
    with ZipFile(BytesIO(raw)) as archive:
        members = archive.infolist()
        require(len(members) == len(PACKAGE_MEMBERS) and {m.filename for m in members} == PACKAGE_MEMBERS,
                "ACT-081 package member names mismatch")
        require(sum(m.file_size for m in members) < 1_000_000 and max(m.file_size for m in members) < 400_000,
                "ACT-081 decompression cap exceeded")
        contents = {member.filename: archive.read(member) for member in members}
    manifest = json.loads(contents[MANIFEST])
    pins = manifest["members"]
    require(set(pins) == PACKAGE_MEMBERS - {MANIFEST}, "ACT-081 manifest member inventory mismatch")
    for name, pin in pins.items():
        require(pin == {"bytes": len(contents[name]), "sha256": hash_bytes(contents[name])},
                "ACT-081 manifest hash/size mismatch: " + name)
    implementation = json.loads(contents[IMPL_FREEZE])["implementation_sha256"]
    require(implementation["stats.py"] == pins["code/stats.py"]["sha256"], "ACT-081 HAC code freeze mismatch")
    freeze = json.loads(contents[PRE_FREEZE])
    require(freeze["HAC"] == ("one-sided Bartlett Newey-West lag five on all 1826 Gregorian days, "
                             "inactive days have zero influence without zero returns; four-term Holm strict p<.05"),
            "ACT-081 preregistered HAC rules mismatch")
    return contents, pins


def hac(values, offsets, length, lag):
    active = np.isfinite(values)
    n_active = int(np.count_nonzero(active))
    require(n_active > 1, "CANNOT_CONFIRM: insufficient active outcomes")
    mean = float(np.mean(values[active]))
    influence = np.zeros(length)
    influence[offsets[active]] = (values[active] - mean) * (length / n_active)
    require(abs(fsum(influence)) < 1e-8, "Ratio influence is not centered")
    acov = [float(np.dot(influence, influence) / length)]
    acov.extend(float(np.dot(influence[:-k], influence[k:]) / length) for k in range(1, lag + 1))
    variance = acov[0] + 2 * fsum((1 - k / (lag + 1)) * acov[k] for k in range(1, lag + 1))
    se = sqrt(max(0., variance) / length)
    require(se > 0., "CANNOT_CONFIRM: zero estimated variance")
    t = mean / se
    return {"mean": mean, "se": se, "t": t, "p_one_sided": erfc(t / sqrt(2)) / 2,
            "active_days": n_active, "zero_influence_inactive_days": length - n_active,
            "long_run_variance": variance, "autocovariance": acov}


def holm(raw):
    running, result = 0., {}
    for index, label in enumerate(sorted(raw, key=lambda name: (raw[name], name))):
        running = min(1., max(running, (len(raw) - index) * raw[label]))
        result[label] = running
    return result


def dates_and_vectors(primary, receipt):
    require(primary["signal_dates"] == receipt["signal_dates"], "ACT-081 date-list copies disagree")
    require(len(receipt["denominator_by_date"]) == TRADE_DAYS, "ACT-081 denominator date count mismatch")
    days = [date.fromisoformat(str(value)) for value in primary["signal_dates"]]
    require(len(days) == TRADE_DAYS and days == sorted(set(days)) and days[0] == date(2019, 1, 2)
            and days[-1] == date(2023, 12, 29) and all(day.weekday() < 5 for day in days),
            "ACT-081 calendar ordering, range or count mismatch")
    values, counts = {}, {}
    for hypo in HYPOTHESES:
        daily = primary[hypo]["daily_vectors"]
        require(all(len(daily[name]) == TRADE_DAYS for name in (
            "event_net", "control_net", "event_minus_control_on_paired_dates",
            "valid_event_holdings", "valid_control_holdings")), hypo + " daily vector length mismatch")
        event, control, increment = (np.asarray(daily[name], dtype=float)
                                    for name in ("event_net", "control_net", "event_minus_control_on_paired_dates"))
        event_ok, control_ok = np.isfinite(event), np.isfinite(control)
        pair_ok = event_ok & control_ok
        require(np.array_equal(event_ok, np.asarray(daily["valid_event_holdings"]) > 0)
                and np.array_equal(control_ok, np.asarray(daily["valid_control_holdings"]) > 0),
                hypo + " validity-mask mismatch")
        require(np.array_equal(np.isfinite(increment), pair_ok)
                and np.array_equal(increment[pair_ok], event[pair_ok] - control[pair_ok]),
                hypo + " same-day incremental-vector mismatch")
        column = receipt["denominator_columns"].index(hypo + "_EVENT")
        event_admitted = np.asarray([row[column] for row in receipt["denominator_by_date"]])
        require(np.all(np.asarray(daily["valid_event_holdings"]) <= event_admitted), hypo + " event denominator mismatch")
        counts[hypo] = {
            "event_admitted_dates_before_outcome": int(np.count_nonzero(event_admitted)),
            "non_event_dates_before_outcome": int(np.count_nonzero(event_admitted == 0)),
            "event_dates_without_valid_event_return": int(np.count_nonzero((event_admitted > 0) & ~event_ok)),
            "active_absolute_dates": int(np.count_nonzero(event_ok)),
            "active_increment_dates": int(np.count_nonzero(pair_ok)),
            "valid_event_without_paired_control_dates": int(np.count_nonzero(event_ok & ~pair_ok)),
        }
        require(counts[hypo]["active_absolute_dates"] == primary[hypo]["coverage"]["valid_event_dates"]
                and counts[hypo]["active_increment_dates"] == primary[hypo]["coverage"]["paired_dates"],
                hypo + " published coverage mismatch")
        values[f"{hypo}.absolute"], values[f"{hypo}.increment"] = event, increment
    return days, values, counts


def elapsed_pair_coverage(offsets):
    coverage = {}
    for lag in range(1, 10):
        day_gaps = offsets[lag:] - offsets[:-lag]
        coverage[str(lag)] = {
            "calendar_lag5_nonzero_weight_market_pairs": int(np.count_nonzero(day_gaps <= 5)),
            "all_market_pairs": len(day_gaps),
            "weight_in_market_axis_lag4": max(0., 1 - lag / 5),
            "weight_in_market_axis_lag5": max(0., 1 - lag / 6),
            "weight_in_market_axis_lag9": max(0., 1 - lag / 10),
        }
    return coverage


def run(contents, pins):
    primary, receipt = (json.loads(contents[name]) for name in (PRIMARY, RECEIPT))
    require(primary["decision"] == DECISION and primary["out_of_sample"] is False
            and primary["forward_2024_plus_open"] is False and primary["alpha"] == .05
            and primary["strict_rejection"] == "p_holm < 0.05"
            and primary["statistical_family"] == "exactly H1/H2 absolute and matched incremental T+5",
            "ACT-081 test-family or decision mismatch")
    days, values, counts = dates_and_vectors(primary, receipt)
    calendar_length = (END - START).days + 1
    require(calendar_length == 1826, "Natural-day axis length mismatch")
    gregorian_offsets = np.asarray([(day - START).days for day in days])
    trading_offsets = np.arange(TRADE_DAYS)
    specs, parity = {}, {}
    for name, unit, lag in SPECS:
        n, offsets = ((calendar_length, gregorian_offsets) if unit == "NATURAL_DAYS"
                      else (TRADE_DAYS, trading_offsets))
        rows = {key: hac(v, offsets, n, lag) for key, v in values.items()}
        adjusted = holm({key: row["p_one_sided"] for key, row in rows.items()})
        for key, row in rows.items():
            hypo, estimand = key.split(".")
            row.update(
                holm_p=adjusted[key],
                status="CONFIRMED_RECOMPUTED",
                provenance={"member": PRIMARY, "date_pointer": "/signal_dates",
                            "value_pointer": f"/{hypo}/daily_vectors/{VECTORS[estimand]}"},
            )
            original = primary[hypo]["hac"][estimand]
            require(row["mean"] == original["mean"], key + " frozen mean changed")
            if unit == "NATURAL_DAYS":
                deltas = {field: row[field] - original[field] for field in FIELDS + ("long_run_variance",)}
                acov_delta = [left - right for left, right in zip(row["autocovariance"], original["autocovariance"], strict=True)]
                require(all(delta == 0. for delta in deltas.values()) and all(delta == 0. for delta in acov_delta)
                        and row["p_one_sided"] == original["raw_p_one_sided"]
                        and row["active_days"] == original["active_days"]
                        and row["zero_influence_inactive_days"] == original["inactive_days"]
                        and original["full_calendar_days"] == n and original["lag"] == lag
                        and original["kernel"] == "BARTLETT" and original["calendar_first"] == str(START)
                        and original["calendar_last"] == str(END), key + " original HAC replay parity failed")
                parity[key] = {
                    "verification": "EXACT_RECOMPUTED_MATCH", "reference_member": PRIMARY,
                    "reference_pointer": f"/{hypo}/hac/{estimand}", "field_differences": deltas,
                    "autocovariance_differences": acov_delta,
                }
        specs[name] = {"axis": unit, "axis_days": n, "lag": lag, "kernel": "BARTLETT_NEWEY_WEST",
                       "holm_family_size": len(rows), "rows": rows}
    weekdays = sum((START + timedelta(days=i)).weekday() < 5 for i in range(calendar_length))
    return {
        "task": "ACT-087-P0-3", "status": "PASS_READONLY_HAC_RECOMPUTED",
        **GUARDS, "adoption": "NOT_RUN", "deployment": "NOT_RUN", "DSR": "NOT_IDENTIFIED", "PBO": "NOT_IDENTIFIED",
        "isolation": {"historical_raw_market_bytes_read": 0, "market_bytes_2024_plus_read": 0,
                      "strategy_reruns": 0, "archived_python_code_executions": 0, "archive_extractions": 0,
                      "empirical_input_opens": 1, "external_access": "DENIED_BY_RUNTIME_OPEN_AND_SOCKET_HOOK"},
        "reproduction_environment": {"python": sys.version.split()[0], "numpy": np.__version__},
        "provenance": {"contract": CONTRACT, "package": {"name": "ACT081_IS_OUTCOME_EVALUATION_PACK_20261130.zip",
                        "file_id": PACK_ID, "bytes": PACK_SIZE, "sha256": PACK_SHA},
                       "manifest_member": {"name": MANIFEST, "sha256": hash_bytes(contents[MANIFEST])},
                       "manifest_verified_members": pins,
                       "statistics_source": {"member": "code/stats.py", "formula_lines": "39–77",
                                             "estimand_lines": "89–124", "family_lines": "144–165"},
                       "frozen_statistics_rule": {"member": PRE_FREEZE, "pointer": "/HAC"}},
        "hypotheses": HYPOTHESES,
        "estimands": {
            "absolute": "Equal-day mean of finite within-day equal-stock net returns on the frozen event cohort.",
            "increment": "Equal-day mean of frozen event minus frozen matched control net means on dates where both are finite.",
            "horizon": "T+5 (D+1 open to D+5 close), frozen net returns already deduct 0.20% cost once.",
            "missing_returns": "Null economic returns stay null; inactive dates add no mean denominator and carry zero influence.",
            "alternative": "mean > 0", "p_reference_distribution": "upper standard-normal tail",
            "holm_family": list(values), "holm_scope": "one original four-test family independently per specification",
            "strict_rejection": "p_holm < 0.05",
        },
        "axes": {
            "natural": {"first": str(START), "last": str(END), "days": calendar_length,
                        "nontrading_days": calendar_length - TRADE_DAYS, "weekend_days": calendar_length - weekdays,
                        "other_nontrading_days": weekdays - TRADE_DAYS},
            "trading": {"first": str(days[0]), "last": str(days[-1]), "days": TRADE_DAYS,
                        "days_by_year": dict(Counter(day.year for day in days)),
                        "date_vector_member": PRIMARY, "date_vector_pointer": "/signal_dates",
                        "denominator_date_vector_member": RECEIPT,
                        "denominator_date_vector_pointer": "/signal_dates",
                        "date_vector_sha256_canonical_json": hash_bytes(
                            json.dumps(primary["signal_dates"], separators=(",", ":")).encode())},
            "event_date_counts": counts,
            "calendar_vs_market_bandwidth_pairs_by_trading_lag": elapsed_pair_coverage(gregorian_offsets),
        },
        "influence_normalization": {
            "phi_t": "N/m * (r_t - mean) on active dates; 0 otherwise; m is active days, N is full axis days.",
            "autocovariance": "gamma_k = sum(phi_t * phi_(t-k)) / N, truncating unavailable endpoint pairs.",
            "variance": "gamma_0 + 2 * sum((1-k/(L+1)) * gamma_k for k in 1..L); se = sqrt(max(0, variance) / N).",
        },
        "specifications": specs, "original_parity": parity,
        "missing_statistics_fields": [],
        "conclusion": {"ACT081_original_decision": DECISION, "decision_unchanged": True,
                       "any_holm_rejection": any(row["holm_p"] < .05 for spec in specs.values() for row in spec["rows"].values()),
                       "bandwidth": "All three trading-axis specifications have higher SE in these four rows than the original; the direction is data-dependent.",
                       "sharpe": "Square-root-of-252 annualization can be biased with serial dependence and overlapping holds."},
    }


def restrict_io(package, output):
    empirical_reads = []

    def enforce(event, args):
        if event == "open":
            raw_path, _, flags = args
            if isinstance(raw_path, int):
                raise PermissionError("Inherited descriptor access forbidden")
            path = Path(os.fsdecode(raw_path)).absolute()
            if path == package and (flags & os.O_ACCMODE) == os.O_RDONLY:
                empirical_reads.append(path)
                return
            if path == output and (flags & os.O_ACCMODE) != os.O_RDONLY:
                return
            raise PermissionError("Unapproved open during ACT-087-P0-3")
        if event.startswith(("socket.", "subprocess.")) or event in {"os.system", "os.posix_spawn", "os.exec"}:
            raise PermissionError("External execution/network forbidden")

    sys.addaudithook(enforce)
    return empirical_reads


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("package", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    package, output = args.package.resolve(strict=True), args.output.resolve()
    require(package.name == "ACT081_IS_OUTCOME_EVALUATION_PACK_20261130.zip"
            and output.name == "ACT087_P0_3_ACT081_HAC_READONLY_AUDIT.json",
            "Candidate filenames mismatch")
    # ZIP's default filename decoder is loaded from the Python runtime, before I/O lock.
    codecs.lookup("cp437")
    empirical_reads = restrict_io(package, output)
    contents, pins = read_package(package)
    result = run(contents, pins)
    require(empirical_reads == [package], "Unexpected empirical I/O")
    data = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    with output.open("x", encoding="utf-8") as stream:
        stream.write(data)


if __name__ == "__main__":
    main()
