"""Read the signed B1-48 inputs and derive only the B1-49 execution signals."""

from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from hashlib import file_digest, sha256
import json
import multiprocessing as mp
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

import b1_47_source as b147
import b1_48_models as models
import b1_48_source as b148


ARCHIVE = Path.home() / "Desktop/待删除文件夹/B1_48_20261204"
HISTORY_END = 20261201
LIVE_FIRST = 20261103
LIVE_DAYS = (20261202, 20261203, 20261204)
D4 = 20261204
D4_RECEIPT = "dbc0feb264e709165c3734a4d23d52273b0794dc5f6610457d26167094bb2567"
D4_GENERATION = "fedc61d47d5f09e5d2a31c3f469d9fe8dfcd967317c3d96afc4af234f750c2c2"
D4_PAIRED_ID = "ca261673ef530969364a981d768e550c688d9694d8dd3e6baf16030248a60353"
D4_PAIRED_SHA = "c67348b4aa8aa35e3a81ec52d6aa6df041f5d52eb29635bc39815ae8e4f6f045"
D4_ADJUSTMENT_SHA = "942bfa3dfebf726b2eb70ec2ea47bdd7d635fb2e7d843c1b1c04d900d25d9d6c"
STOCK_AUX = ("neg_cont_15", "max_ret_3", "volume_ratio_3_7", "prior_panic_7",
             "low_supported", "log_range", "vcr", "sa")
BASE = {
    "B1_48_HISTORY": (3214183, "2559bcd6a24d94a20e1f26f9b85ed26de9c7805ce29b5ac3aec436bb6f7a7bbf"),
    "B1_48_LIVE_PARTIAL": (90150, "2347237e4fd89e5e22a271712659dba98bcdc1d327b9a145bd7e5dae5c66312e"),
}
_ASSEMBLE = b147._assemble_stock
_STOCK_PACKET = b148._stock_packet
_ADD_SNAPSHOT = b148._add_snapshot
_POOL_ROWS = b148._pool_rows
_PROJECT_DATE = b147._project_accepted_date
_MODEL_INIT = models._init_model_worker
_captured = None


def _stock_aux(normalized, volume, scale, shift, rows):
    if not len(rows):
        return np.empty((0, len(STOCK_AUX)))
    opening, high, low, close = normalized.T
    ratio = b147._divide(close * scale + shift, b147._lag(close, 1) * scale + shift)
    daily = ratio - 1
    signed = np.where(np.isfinite(daily), (daily < 0).astype(float) - (daily > 0), np.nan)
    neg_cont = b147._roll(signed, 15, "mean")
    max_ret = b147._roll(daily, 3, "max")
    ratio_vol = b147._divide(b147._roll(volume, 3, "mean"),
                             b147._lag(b147._roll(volume, 7, "mean"), 3))
    volume_multiple = b147._divide(volume, b147._roll(volume, 60, "mean"))
    panic = b147._lag(b147._roll(
        np.where(np.isfinite(volume_multiple), volume_multiple > 1.5, np.nan), 7, "max"), 3)
    previous_low = np.minimum(b147._lag(low, 1), b147._lag(low, 2))
    supported = np.where(np.isfinite(low) & np.isfinite(previous_low), low >= previous_low, np.nan)
    log_range = np.log(b147._divide(high * scale + shift, low * scale + shift))
    vcr = b147._divide(b147._roll(log_range, 3, "mean"), b147._roll(log_range, 20, "mean"))
    spread = high - low
    clv = b147._divide(2 * close - low - high, spread)
    wick = b147._divide(np.minimum(opening, close) - low, spread)
    sa = b147._roll(.5 * (clv + wick), 3, "mean")
    return np.column_stack((neg_cont[rows], max_ret[rows], ratio_vol[rows], panic[rows],
                            supported[rows], log_range[rows], vcr[rows], sa[rows]))


def _close_limit_counts(round_cents, board, axis, warmup, normalized, volume, scale, shift,
                        observed_flags, ix, previous_static):
    """Only count close-locks from known exchange bands or signed one-price down flags."""
    raw = normalized[ix] * scale[ix, None] + shift[ix, None]
    trade = np.isfinite(raw).all(axis=1) & np.isfinite(volume[ix])
    if board == 3:
        trade &= axis >= 20211115
    last = b147._known_prior_close(normalized)[ix] * scale[ix] + shift[ix]
    def field(name):
        return b147._field(observed_flags, name)

    st = pd.Series(field("is_st_snapshot")).ffill().fillna(previous_static).to_numpy()
    if board == 0:
        band = np.where((axis < 20260706) & (st == 1), .05, .10)
        band_known = (axis >= 20260706) | np.isfinite(st)
    else:
        band = np.where(axis < 20200824, .10, .20) if board == 1 else (.20 if board == 2 else .30)
        band_known = np.ones(len(axis), dtype=bool)
    listing = field("list_date")
    valid_listing = np.isfinite(listing) & (listing >= warmup[0]) & (listing <= axis)
    listed_pos = np.searchsorted(warmup, np.where(valid_listing, listing, 0))
    extended = (board == 2) | ((board == 1) & (listing >= 20200824)) | (
        (board == 0) & (listing >= 20230410))
    exempt = valid_listing & ((ix - listed_pos) < np.where(extended, 5, 1))
    known = trade & band_known & (last > 0) & np.isfinite(last) & ~exempt
    exact = known & (round_cents(raw[:, 3]) == round_cents(last * (1 - band)))
    # Negative signals from older or undocumented estimates do not fill unknown exchange bands.
    one_price = (raw == raw[:, 3, None]).all(axis=1)
    fallback = trade & ~known & ~exempt & one_price & (
        (field("is_limit_down_est") == 1) | (field("limit_down_approx") == 1))
    return np.column_stack((exact | fallback, known | fallback | (trade & exempt), trade))


def _capture_assemble(kb, code, normalized, volume, amount, scale, shift, warmup, flags, ix,
                      static_name, live_delimit=None, previous_static=np.nan):
    global _captured
    base = _ASSEMBLE(kb, code, normalized, volume, amount, scale, shift, warmup, flags, ix, static_name,
                     live_delimit=live_delimit, previous_static=previous_static)
    offsets = base[0]
    aux = _stock_aux(normalized, volume, scale, shift, ix[offsets])
    counts = _close_limit_counts(
        kb.pinned._round_cents_half_up, b147.board_of(code), warmup[ix], warmup, normalized,
        volume, scale, shift, flags.reindex(warmup[ix]), ix, previous_static,
    )
    _captured = (offsets, aux, counts)
    return base


def _enriched_packet(*args, **kwargs):
    global _captured
    _captured = None
    packet = _STOCK_PACKET(*args, **kwargs)
    if packet is None:
        return None
    if _captured is None or not np.array_equal(packet[0], _captured[0]):
        raise RuntimeError("B149_NATIVE_AUX_ROW_ALIGNMENT")
    capture = _captured
    _captured = None
    return packet + (capture,)


def _worker_init(warmup, axis, live_day):
    _deny_fit()
    b148._init_worker(warmup, axis, live_day)
    b147._assemble_stock = _capture_assemble
    b148._stock_packet = _enriched_packet


def _native_pass(warmup, axis, records, *, live_day, workers, minimum_candidate):
    if minimum_candidate == 20261104:
        minimum_candidate = LIVE_FIRST
    jobs = ((shard, rows, minimum_candidate) for shard, rows in b147._partition(records))
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), initializer=_worker_init,
                             initargs=(warmup, axis, live_day)) as pool:
        yield from pool.map(b148._native_worker, jobs, buffersize=workers)


def _collect(workers, mode):
    captured_rows = {}
    limit_counts = np.zeros((len(LIVE_DAYS) + 1675 if mode == "live" else 1675, 3), dtype=np.int32)

    def record_extra(state, code, packet, *, position, live):
        offsets, aux, counts = packet[-1]
        _ADD_SNAPSHOT(state, code, packet[:-1], position=position, live=live)
        if live:
            limit_counts[position] += counts[0]
            offsets = offsets + position
        else:
            limit_counts[:1675] += counts[1:]
            valid = offsets > 0
            offsets, aux = offsets[valid] - 1, aux[valid]
        if len(offsets):
            captured_rows.setdefault(code, []).append((offsets, aux))

    def earlier_pool(stocks, peers, calendar, kind, *, minimum_day, workers):
        return _POOL_ROWS(stocks, peers, calendar, kind,
                          minimum_day=LIVE_FIRST if minimum_day == 20261104 else minimum_day, workers=workers)

    with ExitStack() as stack:
        stack.enter_context(patch.object(b148, "_execute_native", _native_pass))
        stack.enter_context(patch.object(b148, "_add_snapshot", record_extra))
        stack.enter_context(patch.object(b148, "_pool_rows", earlier_pool))
        if mode == "live":
            stack.enter_context(patch.object(b147, "LIVE_DATES", LIVE_DAYS))
            stack.enter_context(patch.object(b147, "_project_accepted_date", _project_date))
            pools = b148.load_live(workers=workers)
        else:
            pools = b148.load_history(workers=workers)
    data = pools["light"]
    aux = np.full((len(data["signal"]), len(STOCK_AUX)), np.nan)
    order = np.argsort(data["code"], kind="stable")
    boundaries = np.searchsorted(data["code"][order], np.arange(len(data["codes"]) + 1))
    for code in np.flatnonzero(np.diff(boundaries)):
        target = order[boundaries[code]:boundaries[code + 1]]
        pieces = captured_rows[code]
        source_days = np.concatenate([a for a, _ in pieces])
        source_aux = np.concatenate([a for _, a in pieces])
        match = np.searchsorted(source_days, data["signal"][target])
        if (np.any(match == len(source_days)) or not np.array_equal(source_days[match], data["signal"][target])
                or np.any(np.diff(source_days) <= 0)):
            raise RuntimeError("B149_POOL_AUX_ROW_ALIGNMENT")
        aux[target] = source_aux[match]
    down, known, members = limit_counts.T
    extra = dict(zip(STOCK_AUX, aux.T, strict=True))
    extra["limit_down_share"] = b147._divide(down, known)
    data["limit_down_share"] = extra["limit_down_share"]
    return pools, extra, {
        "limit_down_close_scope": "exact board cent rule; signed one-price down fallback; denominator known eligible",
        "count_axis": "same as light market calendar",
        "limit_down_closed": down.tolist(), "limit_down_known": known.tolist(), "limit_down_members": members.tolist(),
    }


def _project_date(day, owner, reader):
    if day != D4:
        return _PROJECT_DATE(day, owner, reader)
    receipt = b147._read_pinned(owner.OWNER / f"research_panel_daily/receipts/a-{day}.json", D4_RECEIPT)
    formula = receipt["formula"]
    if (receipt["status"] != "PARTIAL" or int(receipt["target_date"]) != day
            or int(formula["asof_date"]) != day or formula["generation_id"] != D4_GENERATION
            or formula["logical_reader_sha256"] != owner.READER_SHA
            or receipt["daily_product"]["status"] != "PARTIAL_WITH_ROWS"):
        raise RuntimeError("B149_D4_SIGNED_RECEIPT_SCOPE")
    paired_ref = formula["paired_publication"]
    if (paired_ref["id"], paired_ref["sha256"]) != (D4_PAIRED_ID, D4_PAIRED_SHA):
        raise RuntimeError("B149_D4_SIGNED_PAIRED_SCOPE")
    paired = b147._read_pinned(paired_ref["path"], D4_PAIRED_SHA)
    fields = {
        "backtest": ("tradeable_basic", "limit_up_approx", "limit_down_approx"),
        "selector": (*owner.SELECTOR_FIELDS, "name"),
    }
    projections = {}
    for role, columns in fields.items():
        declared = Path(receipt[role])
        link = paired["roles"][role]
        if str(declared) != link["path"] or receipt[role + "_sha256"] != link["sha256"]:
            raise RuntimeError(f"B149_D4_SIGNED_ROLE_SCOPE:{role}")
        with declared.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != link["sha256"]:
                raise RuntimeError(f"B149_D4_SIGNED_ROLE_BYTES:{role}")
        ref = link["producer_receipt"]
        candidate = b147._read_pinned(ref["path"], ref["sha256"])
        if (candidate["generation_id"] != D4_GENERATION or int(candidate["asof_date"]) != day
                or candidate["candidates"][role] != str(declared)):
            raise RuntimeError(f"B149_D4_SIGNED_CANDIDATE_SCOPE:{role}")
        logical = reader.LogicalFile(declared)
        metadata = json.loads(logical.schema_arrow.metadata[reader.META])
        if metadata["generation_id"] != D4_GENERATION or int(metadata["asof_date"]) != day:
            raise RuntimeError(f"B149_D4_READER_GENERATION:{role}")
        dtype = str(logical.schema_arrow.field("trade_date").type)
        literal = str(day) if dtype in ("string", "large_string") else day
        batch = logical.read(columns=["ts_code", "trade_date", *columns],
                             filters=[("trade_date", "=", literal)]).to_pandas()
        batch["trade_date"] = batch["trade_date"].astype(int)
        if set(batch["trade_date"]) != {day} or batch["ts_code"].duplicated().any():
            raise RuntimeError(f"B149_D4_READER_DATE_ESCAPE:{role}")
        projections[role] = batch
    frame = projections["backtest"].merge(projections["selector"], on=["ts_code", "trade_date"],
                                           validate="one_to_one", how="left")
    ref = formula["adjustment_snapshot"]
    if ref["sha256"] != D4_ADJUSTMENT_SHA:
        raise RuntimeError("B149_D4_SIGNED_ADJUSTMENT_SHA")
    adjustment = b147._read_pinned(ref["path"], D4_ADJUSTMENT_SHA)
    if int(adjustment["asof_date"]) != day or adjustment["historical_PIT"] is not False:
        raise RuntimeError("B149_D4_SIGNED_ADJUSTMENT_SCOPE")
    seen, clean = set(), set()
    for member in receipt["sync"]["authority"]["symbol_reconciliation"]:
        if member["market"] not in (0, 1):
            continue
        code = member["symbol"] + (".SH" if member["market"] == 1 else ".SZ")
        seen.add(code)
        if (member["classification"] == "ACCEPTED" and not member["quarantine"]
                and int(member["last_date_after"] or 0) == day and code in adjustment["symbols"]):
            clean.add(code)
    accepted = frame.loc[frame["ts_code"].isin(clean)]
    if (len(accepted), len(clean), len(seen)) != (5219, 5219, 5250):
        raise RuntimeError("B149_D4_SIGNED_COHORT_COUNT")
    proof = {"date": day, "status": "PARTIAL", "generation": D4_GENERATION, "receipt_sha256": D4_RECEIPT,
             "reader_sha256": owner.READER_SHA, "adjustment_sha256": D4_ADJUSTMENT_SHA,
             "paired_sha256": D4_PAIRED_SHA, "backtest_sha256": receipt["backtest_sha256"],
             "selector_sha256": receipt["selector_sha256"], "daily_product_authority_status": "PARTIAL_WITH_ROWS",
             "SH_SZ_reconciled": len(seen), "SH_SZ_accepted": len(accepted),
             "SH_SZ_receipt_coverage": len(accepted) / len(seen),
             "dated_name_known": int(accepted["name"].notna().sum()),
             "dated_ST_known": int(accepted["is_st_snapshot"].notna().sum())}
    return accepted, adjustment["symbols"], proof


def _baseline(name):
    filename = ARCHIVE / "evidence" / (name + ".json")
    raw = filename.read_bytes()
    length, expected = BASE[name]
    if len(raw) != length or sha256(raw).hexdigest() != expected:
        raise RuntimeError(f"B149_BASELINE_SIGNATURE:{name}")
    return json.loads(raw)


def _check_model_inventory(weights, fits):
    expected = {(p, y, r) for p in models.POOL_NAMES for y in models.YEARS for r in models.REGIMES}
    observed = {(row["pool"], row["year"], row["regime"]) for row in fits}
    if len(fits) != 16 or observed != expected:
        raise RuntimeError("B149_FROZEN_MODEL_INVENTORY")
    fields = ("intent", "weights_bytes", "weights_sha256", "test_prediction_sha256")
    for row in fits:
        model_path, intent_path, receipt_path = models._keys(weights, row["pool"], row["year"], row["regime"])
        if not all(p.is_file() and not p.is_symlink() for p in (model_path, intent_path, receipt_path)):
            raise RuntimeError("B149_FROZEN_MODEL_NOT_ORIGINAL")
        receipt = json.loads(receipt_path.read_bytes())
        with model_path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        if (any(row[k] != receipt[k] for k in fields)
                or row["intent"] != json.loads(intent_path.read_bytes())
                or model_path.stat().st_size != row["weights_bytes"] or digest != row["weights_sha256"]):
            raise RuntimeError(f"B149_FROZEN_MODEL_SIGNATURE:{model_path.name}")


def _fit_forbidden(*args, **kwargs):
    raise RuntimeError("B149_FIT_FORBIDDEN")


def _deny_fit():
    HistGradientBoostingRegressor.fit = _fit_forbidden


def _frozen_worker_init(specifications):
    _deny_fit()
    _MODEL_INIT(specifications)


def _score_live(pools, weights, fits):
    data = pools["light"]
    models._validate_matrix(data, "light")
    dates = data["calendar"][data["signal"]]
    if not len(dates) or (int(dates.min()), int(dates.max())) != (LIVE_FIRST, D4):
        raise RuntimeError("B149_SIGNED_LIVE_SCORE_AXIS")
    refs = {r["regime"]: r for r in fits if r["pool"] == "light" and r["year"] == 2026}
    if set(refs) != set(models.REGIMES):
        raise RuntimeError("B149_LIVE_MODELS_INCOMPLETE")
    raw = np.full(len(dates), np.nan)
    for regime in models.REGIMES:
        model, _ = models._read_verified(models._keys(weights, "light", 2026, regime), expected=refs[regime])
        rows = np.flatnonzero(models._region(data["market"][data["signal"], 2], regime))
        raw[rows] = models._predict(model, data["x"][rows])
    if not np.array_equal(np.isfinite(raw), np.isfinite(data["market"][data["signal"], 2])):
        raise RuntimeError("B149_SIGNED_LIVE_SCORE_COVERAGE")
    return models._rank_scores(data["signal"], raw)


def load_inputs(mode, *, workers=18):
    """Build the bounded light-pool bundle and authenticate all archived model material."""
    if mode not in ("history", "live"):
        raise ValueError("expected signed B1-49 history or live mode")
    historical = _baseline("B1_48_HISTORY")
    baseline_live = _baseline("B1_48_LIVE_PARTIAL") if mode == "live" else None
    weights = ARCHIVE / "evidence/weights"
    fits = historical["fit"]["fits"]
    _check_model_inventory(weights, fits)
    with patch.object(HistGradientBoostingRegressor, "fit", _fit_forbidden):
        pools, extra, coverage = _collect(workers, mode)
        if mode == "history":
            with patch.object(models, "_init_model_worker", _frozen_worker_init):
                predicted, recovered = models.train(pools, weights, recover=True, workers=workers)
            if len(recovered) != 16 or any(r["fit_in_current_invocation"] for r in recovered):
                raise RuntimeError("B149_RECOVERY_FIT_BOUNDARY")
            scores = predicted["light"]
        else:
            scores = _score_live(pools, weights, fits)
    data = pools["light"]
    facts = data["live_provenance"]
    if (mode == "history" and (int(data["calendar"][-1]) != HISTORY_END or facts["dated_sources"])
            or mode == "live" and (int(data["calendar"][-1]) != D4 or set(facts["dated_sources"]) != set(LIVE_DAYS))):
        raise RuntimeError("B149_INPUT_STAGE_DATE_BOUNDARY")
    receipt = {"mode": mode, "fit_calls": 0, "model_inventory_verified": 16,
               "predictions_exact_baseline_hashes_verified": 16 if mode == "history" else 0,
               "baseline_history_sha256": BASE["B1_48_HISTORY"][1],
               "baseline_live_sha256": BASE["B1_48_LIVE_PARTIAL"][1] if mode == "live" else None,
               "latest": int(data["calendar"][-1]), "input_provenance": data["provenance"],
               "dated_sources": facts["dated_sources"], "limit_down_audit": coverage}
    return {"data": data, "predictions": scores, "extra": extra, "receipt": receipt,
            "baseline_history": historical, "baseline_live": baseline_live}
