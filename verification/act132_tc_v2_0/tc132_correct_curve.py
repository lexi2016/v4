"""Correct ACT-132 settled-curve cost arithmetic without re-running the model."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
from warnings import simplefilter
import zipfile

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from tc132_inputs import BASE, KEY, OUTPUT, RAW, ROUTING, WORK, digest, file_stat, save_json
from tc132_runner import HORIZONS, SCORE_FILE
from tc132_metrics import CURVES, MANIFEST, PACKAGE, RECEIPT, REPORT, SUMMARY, curves, fp, windows

FROZEN_COMMIT = "fe59534dad0dddf2827c4825757e1b91faae17b1"
ARCHIVE = WORK / "stage2_original_overflow"
REMEDY = WORK / "CURVE_ARITHMETIC_CORRECTION.json"
BRIDGE = WORK.parent / "controller/STAGE1_SOURCE_IDENTITY_BRIDGE.json"
HASHES = OUTPUT / "LOCAL_DELIVERABLE_HASH_RECEIPT.json"
MONETARY = {"CAGR", "Sharpe", "MaxDD", "terminal_nav", "observed_CAGR", "observed_Sharpe",
            "observed_MaxDD", "observed_terminal_nav"}


def load_json(path):
    return json.loads(path.read_bytes())


def load_sparse_quotes(sessions, seats, needed):
    """Materialize only requested signal/entry/exit keys from mixed Parquet row groups."""
    source = pq.ParquetFile(BASE, pre_buffer=False)
    columns = [*KEY, "open", "high", "low", "close", "volume", *RAW]
    codes = pd.Index(sorted(seats.ts_code.unique()))
    width = len(codes)
    quotes = np.full((len(needed), 9), np.nan)
    filled = np.zeros(len(needed), dtype=bool)
    rows_retained = 0
    rows_decoded = 0
    for batch in source.iter_batches(columns=columns, use_threads=False):
        frame = batch.to_pandas(date_as_object=False)
        rows_decoded += len(frame)
        dates = sessions.get_indexer(frame.trade_date)
        symbols = codes.get_indexer(frame.ts_code)
        k = dates * width + symbols
        slot = np.minimum(np.searchsorted(needed, k), len(needed) - 1)
        keep = (dates >= 0) & (symbols >= 0) & (needed[slot] == k)
        at = slot[keep]
        if filled[at].any() or len(np.unique(at)) != len(at):
            raise RuntimeError("Duplicate key in pinned base")
        filled[at] = True
        quotes[at] = frame.loc[keep, columns[2:]].to_numpy()
        rows_retained += len(at)
    return quotes, rows_decoded, rows_retained


def make_book(sessions, seats, regime):
    indices = sessions.get_indexer(seats.trade_date)
    codes = pd.Index(sorted(seats.ts_code.unique()))
    symbols = codes.get_indexer(seats.ts_code)
    n = len(sessions)
    if (indices < 0).any() or (symbols < 0).any():
        raise RuntimeError("Frozen score dates or symbols not on settlement axis")
    needed = np.unique(np.concatenate([((indices + shift) * len(codes) + symbols)[indices + shift < n]
                                       for shift in (1, *(h + 1 for h in HORIZONS))]))
    quotes, rows_decoded, rows_retained = load_sparse_quotes(sessions, seats, needed)
    complete = np.zeros((len(HORIZONS), n), dtype=bool)
    gross_sum = np.zeros_like(complete, dtype=float)
    # A Python integer or at least int16 is required even for a count of 5.
    # 60 bps * 5 seats = 300, which overflows int8 before division.
    buyable = np.zeros_like(complete, dtype=np.int16)
    status_counts = np.zeros((6, len(HORIZONS), n), dtype=np.int32)
    for hi, h in enumerate(HORIZONS):
        mature = indices + h + 1 < n
        i, j = indices[mature], symbols[mature]
        e = quotes[np.searchsorted(needed, (i + 1) * len(codes) + j)]
        x = quotes[np.searchsorted(needed, (i + h + 1) * len(codes) + j)]
        e_ok = (e[:, 0] > 0) & (e[:, 4] > 0)
        e_ohlc = (np.isfinite(e[:, :4]) & (e[:, :4] > 0)).all(axis=1)
        raw_one = (e[:, 5:] == e[:, [5]]).all(axis=1)
        x_ok = (x[:, 0] > 0) & (x[:, 4] > 0)
        state = np.select([~e_ok, ~e_ohlc, raw_one, ~x_ok], [1, 2, 3, 4], default=5)
        can_buy = state == 5
        status_counts[0, hi] = np.bincount(indices[~mature], minlength=n)
        for s in range(1, 6):
            status_counts[s, hi] = np.bincount(i[state == s], minlength=n)
        # Use the original score order for summation. At most 5 seats per day.
        for d, gain in zip(i[can_buy], (x[can_buy, 0] / e[can_buy, 0] - 1), strict=True):
            gross_sum[hi, d] += gain
        buyable[hi] = status_counts[5, hi]
        complete[hi] = (status_counts[[0, 1, 2, 4], hi].sum(axis=0) == 0)
    book = SimpleNamespace(sessions=sessions, regimes=regime, complete=complete, cash_count=buyable,
                           cash_gross=gross_sum)
    rows = {"physical_quote_rows_decoded_projected": rows_decoded, "exact_entry_exit_keys_requested": len(needed),
            "exact_entry_exit_keys_retained": rows_retained, "selected_keys": len(indices),
            "physical_projection_note": "Compressed row groups mix symbols and dates. Retained only exact entry/exit keys after decoding the nine needed value columns and two keys; no pool, V1.5, signal feature or unrelated payload read."}
    return book, status_counts, rows


def reconcile_existing_summary(book, status_counts, original_summary):
    source = original_summary.loc[(original_summary.model == "V2.0") &
                                  (original_summary.round_trip_bps == 0)].set_index(
        ["scope", "window", "regime", "horizon"])
    matched = 0
    for scope, label, regime, mask in windows(book):
        for hi, h in enumerate(HORIZONS):
            state = status_counts[:, hi, mask].sum(axis=1)
            receipt = source.loc[(scope, label, regime, h)]
            quote_sum = float(book.cash_gross[hi, mask].sum())
            expected_return = quote_sum / state[5] if state[5] else np.nan
            expected = {"selected_seats": state.sum(), "mature_seats": state[1:].sum(),
                        "quote_proxy_usable_seats": state[5], "not_matured_seats": state[0],
                        "unresolved_mature_seats": state[1] + state[2] + state[4],
                        "d1_one_word_limit_excl_count": state[3]}
            if (any(receipt[k] != v for k, v in expected.items())
                    or not np.isclose(receipt.net_mean, expected_return, atol=5e-15, rtol=0, equal_nan=True)):
                raise RuntimeError(f"Corrected curve inputs do not match frozen summaries on {scope}/{label}/{regime}/H{h}")
            matched += 1
    return matched


def check_cost_arithmetic():
    simplefilter("error", RuntimeWarning)
    count = np.arange(6, dtype=np.int16)
    for cost in (40, 60):
        fee = cost * count
        if fee.tolist() != [cost * k for k in range(6)] or int(fee[-1]) <= 127:
            raise RuntimeError("Cost overflow regression")
    if not np.isclose(float((0 - 60 * count[-1] / 10000) / 5), -.006):
        raise RuntimeError("Five fully occupied seats must pay exactly 60 bp")
    simplefilter("default", RuntimeWarning)


def compare_curves(book, earlier, corrected):
    keys = ["scope", "window", "track", "horizon", "round_trip_bps"]
    if list(corrected.columns) != list(earlier.columns) or len(corrected) != 180:
        raise RuntimeError("Corrected curve schema/cardinality changed")
    pd.testing.assert_frame_equal(earlier.drop(columns=sorted(MONETARY)),
                                  corrected.drop(columns=sorted(MONETARY)), check_dtype=False)
    report = []
    route = {"ALL_WEATHER": np.ones(len(book.sessions), dtype=bool),
             "R1_ONLY": book.regimes == 1, "NO_R5": (book.regimes > 0) & (book.regimes != 5)}
    masks = {(scope, label): mask for scope, label, _, mask in windows(book) if scope != "ANNUAL_BY_REGIME"}
    for left, right in zip(earlier.itertuples(index=False), corrected.itertuples(index=False), strict=True):
        h, cost = left.horizon, left.round_trip_bps
        hi = HORIZONS.index(h)
        mask = masks[left.scope, left.window]
        dates = np.flatnonzero(mask & route[left.track] & book.complete[hi])
        dates = dates[dates + h + 1 <= np.flatnonzero(mask)[-1]]
        fee = book.cash_count[hi, dates] * cost
        bad = int((fee > 127).sum())
        changed = [key for key in sorted(MONETARY)
                   if not np.isclose(getattr(left, key), getattr(right, key), rtol=0, atol=5e-14, equal_nan=True)]
        if changed and not bad:
            raise RuntimeError("Monetary path changed where no cost overflow happened")
        update = {key: getattr(left, key) for key in keys}
        old_nav = left.observed_terminal_nav if pd.isna(left.terminal_nav) else left.terminal_nav
        new_nav = right.observed_terminal_nav if pd.isna(right.terminal_nav) else right.terminal_nav
        if new_nav > old_nav + 5e-14:
            raise RuntimeError("Restored positive fee should never improve the settled terminal NAV")
        if changed:
            report.append({**update, "overflow_cohorts_in_original": bad,
                           "original_terminal_nav_proxy": float(old_nav), "corrected_terminal_nav_proxy": float(new_nav),
                           "changed_fields": changed})
    return report


def main():
    if os.environ.get("ACT132_CURVE_REPAIR") != "1":
        raise RuntimeError("Use scoped macOS network-denied correction profile")
    socket_requests = []

    def audit(event, _):
        if event.startswith("socket."):
            socket_requests.append(event)
            raise PermissionError("No network access permitted")
    sys.addaudithook(audit)
    check_cost_arithmetic()
    freeze = load_json(WORK / "STAGE1_FREEZE_RECEIPT.json")
    immutable = load_json(HASHES)
    old_stage2 = load_json(RECEIPT)
    original_sources = {name: digest(WORK / name) for name in freeze["engine_sha256"]}
    if original_sources != freeze["engine_sha256"]:
        raise RuntimeError("Frozen source changed")
    original_nonce = load_json(WORK / "STAGE2_EXECUTION_STARTED.json")
    if immutable["stage2_invocations"] != 1 or old_stage2["single_invocation"] != 1 or REMEDY.exists():
        raise RuntimeError("Correction must reference the completed single original execution")
    source_stat = file_stat(BASE)
    if source_stat != freeze["parquet_physical_reads"][BASE.name]["file_identity"]["after"]:
        raise RuntimeError("Pinned original quote file identity changed")
    if digest(ROUTING) != old_stage2["sidecars"]["regime_routing_sha256"]:
        raise RuntimeError("Frozen routing sidecar identity changed")
    for path in (REPORT, CURVES, PACKAGE, SUMMARY, SCORE_FILE, MANIFEST):
        if digest(path) != immutable["deliverables"][path.name]["sha256"]:
            raise RuntimeError(f"Original Stage 2 occurrence changed: {path.name}")
    ARCHIVE.mkdir()
    for path in REPORT, CURVES, PACKAGE, HASHES, MANIFEST:
        shutil.copy2(path, ARCHIVE / path.name)

    routing = pd.read_csv(ROUTING)
    sessions = pd.DatetimeIndex(pd.to_datetime(routing.trade_date))
    seats = pq.read_table(SCORE_FILE, columns=["trade_date", "ts_code", "rank_in_pool", "top5_flag"],
                          filters=[("top5_flag", "=", 1)]).to_pandas(date_as_object=False)
    if len(seats) != old_stage2["results"]["selected_seats"] or seats.duplicated(KEY).any():
        raise RuntimeError("Correction input is not the original exact selected seat set")
    seats = seats.sort_values(["trade_date", "ts_code"], kind="stable")
    book, state_counts, scale = make_book(sessions, seats, routing.market_state.to_numpy())
    matched = reconcile_existing_summary(book, state_counts, pd.read_csv(SUMMARY))
    if source_stat != file_stat(BASE) or socket_requests:
        raise RuntimeError("Pinned source identity or denied network policy was violated")
    print(f"Selected quote reconstruction matched {matched} original summary cells", flush=True)
    corrected = curves(book)
    earlier = pd.read_csv(ARCHIVE / CURVES.name)
    changes = compare_curves(book, earlier, corrected)
    if not changes:
        raise RuntimeError("No affected monetary metrics found")
    output = WORK / CURVES.name
    corrected.to_csv(output, index=False)
    corrected_report = WORK / REPORT.name
    corrected_report.write_text(
        (ARCHIVE / REPORT.name).read_text(encoding="utf-8")
        + "\n## 资金曲线费用修正\n\n"
        + f"原执行的 8 位整数乘法在部分手续费与席位数组合中溢出。已用相同冻结席位和开盘报价修正费用，影响 {len(changes)} 行曲线的金额指标。"
        + "评分、选席、收益汇总、参数和单次 Stage 2 回执保持原 SHA。完整资金曲线仍按原政策单列缺价审查。\n"
        + f"冻结字典与执行器 Git 提交为 `{FROZEN_COMMIT}`。\n",
        encoding="utf-8",
    )
    fix = {"status": "ARITHMETIC_CORRECTED", "finished_utc": datetime.now(timezone.utc).isoformat(),
           "frozen_engine_git_commit": FROZEN_COMMIT, "stage2_invocations_total": 1,
           "additional_stage2_invocations": 0, "original_nonce": original_nonce,
           "no_rescore_no_resample_no_refit": True, "FIT": 0, "network_access_attempts": socket_requests,
           "verification": {"costs_40_60_times_0_to_5": "PASS int16", "original_summary_cells_reconciled": matched,
                            "curve_nonmonetary_columns_unchanged": True, "summary_and_score_sha_unchanged": True,
                            "curve_rows": len(corrected), "changed_curve_rows": len(changes)},
           "source_file_identity": source_stat, "scope": scale,
           "immutable_summary": fp(SUMMARY), "immutable_score": fp(SCORE_FILE),
           "correction_source": fp(Path(__file__).resolve()), "original_flow_manifest": fp(ARCHIVE / MANIFEST.name),
           "original_curve": fp(ARCHIVE / CURVES.name), "original_report": fp(ARCHIVE / REPORT.name),
           "original_package": fp(ARCHIVE / PACKAGE.name), "source_identity_bridge": fp(BRIDGE),
           "corrected_curve": {**fp(output), "path": str(CURVES)},
           "corrected_report": {**fp(corrected_report), "path": str(REPORT)},
           "changed_rows": changes}
    save_json(REMEDY, fix)
    pack = WORK / PACKAGE.name
    with zipfile.ZipFile(pack, "w", zipfile.ZIP_DEFLATED) as target:
        with zipfile.ZipFile(ARCHIVE / PACKAGE.name) as old:
            for item in old.namelist():
                target.writestr(item, old.read(item))
        for path in (REMEDY, BRIDGE, Path(__file__).resolve(), WORK / "curve_correction.sb"):
            target.write(path, path.name)
    with zipfile.ZipFile(pack) as target:
        if target.testzip() is not None:
            raise RuntimeError("Corrected verification ZIP failed CRC")
    if any(path.stat().st_size >= 30_000_000 for path in (output, corrected_report, pack)):
        raise RuntimeError("Corrected delivery exceeds size limit")
    for source, target in ((output, CURVES), (corrected_report, REPORT), (pack, PACKAGE)):
        source.replace(target)
    save_json(HASHES, {"status": "WRITER_VERIFIED_WITH_CURVE_CORRECTION", "stage2_invocations": 1,
                      "additional_stage2_invocations": 0, "frozen_engine_git_commit": FROZEN_COMMIT,
                      "deliverables": {p.name: fp(p) for p in (SUMMARY, CURVES, REPORT, PACKAGE, SCORE_FILE, REMEDY)},
                      "initial_stage2_input_output_manifest": fp(MANIFEST)})
    print(f"Corrected {len(changes)} of {len(corrected)} rows without re-scoring", flush=True)


if __name__ == "__main__":
    main()
