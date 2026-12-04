"""B1-48 single signed native pass, causal stock designs, and whitebox inputs."""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from hashlib import file_digest
import json
import multiprocessing as mp
from pathlib import Path
import time

import numpy as np

import b1_47_source as b147


WORKERS = b147.WORKERS
HORIZONS = (3, 5, 10)
BENCHMARK_HORIZONS = tuple(range(3, 11))
POOL_NAMES = ("light", "wide")
FEATURES = (
    "ret_5d", "ret_10d", "ret_20d", "ret_60d", "ret_252d", "dist_low_20d", "FIP_60",
    "overnight_5d", "intraday_5d", "peer_ret5_spread",
    "clv", "lo_p", "up_p", "tr_atr20", "overlap5", "log_amount20",
)
PEER_COLUMN = FEATURES.index("peer_ret5_spread")
FIP_COLUMN = FEATURES.index("FIP_60")
FEATURES_WITHOUT_PEER = FEATURES[:PEER_COLUMN] + FEATURES[PEER_COLUMN + 1:]
OLD_FEATURE_COLUMNS = {
    name: b147.SECURITY.index(name) for name in FEATURES_WITHOUT_PEER if name != "FIP_60"
}
LABEL_FIELDS = ("returns", "exit", "exit_price", "early_returns", "early_exit", "early_exit_price")
POOL_CUT = 150_000_000
SECTOR_VINTAGE = 20261201
SECTOR_FIELDS = ("amount20", "ret20", "ret60", "vol60", "trend")
ARCHIVE = Path.home() / "Desktop/待删除文件夹"
B133_CODE = ARCHIVE / "B1_33_20261202/code/b133_data.py"
B133_SHA = "f27df0f4cff5d86d99b3afad4ccbb49ca9f0e2dd3377ba9ec8646fa30086b45f"
B147_SHA = "491daf32e4a3cad00268bcf5aa121aa7da73992c9edac904a66d10670ffe96bc"
_WORK = None


def fip60(daily):
    """DGW ID on 60 complete daily returns, including zero days in the denominator."""
    daily = np.asarray(daily, dtype=np.float64)
    observed = np.isfinite(daily) & (daily > -1)
    log_total = b147._roll(np.log1p(np.where(observed, daily, np.nan)), 60, "sum")
    down = b147._roll(np.where(observed, daily < 0, np.nan), 60, "mean")
    up = b147._roll(np.where(observed, daily > 0, np.nan), 60, "mean")
    return np.sign(log_total) * (down - up)


def first_bull_flip(white, yellow):
    """Exact first crossing between two known, adjacent exchange sessions."""
    known = np.isfinite(white) & np.isfinite(yellow) & (white > 0) & (yellow > 0)
    above = known & (white > yellow)
    return np.r_[False, above[1:] & known[:-1] & ~above[:-1]]


@lru_cache(maxsize=1)
def _dependencies():
    kb = b147.signed.dependencies()
    engine = kb.owner.base.B130
    path = Path(engine.features.__file__).resolve()
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != engine.UPSTREAM_CODE_PINS["v2_features.py"]:
            raise RuntimeError("B148_SIGNED_B1_FEATURE_HELPERS_CHANGED")
    track, _ = engine.features._frozen()
    oracle = track._frozen_reference()
    return kb, engine, track, oracle


def preflight():
    """Verify named inherited logic and B1-owned industry snapshot before compute."""
    with Path(b147.__file__).open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != B147_SHA:
            raise RuntimeError("B148_SIGNED_B147_SOURCE_CHANGED")
    with B133_CODE.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != B133_SHA:
            raise RuntimeError("B148_SIGNED_B133_INDUSTRY_RULE_CHANGED")
    kb, engine, track, _ = _dependencies()
    _, _, sector = _sector_reference(engine)
    _, names = b147._display_names()
    if not names.get("sha256"):
        raise RuntimeError("B148_SIGNED_STATIC_ST_MASTER_UNAVAILABLE")
    return {"B147_source_sha256": B147_SHA, "B133_route_sha256": B133_SHA,
            "B1_feature_helper_sha256": engine.UPSTREAM_CODE_PINS["v2_features.py"],
            "B1_v122_formula_sha256": track.PINS, "industry": sector,
            "known_static_ST_master": names, "signed_B142": b147.signed.PINS}


def _sector_reference(engine):
    mapping, sectors, proof = engine.prior._sector_manifest()
    source_asof = proof.get("source", {}).get("asof", "")
    if (len(sectors) != 37 or len(mapping) != 5224
            or source_asof != "2026-12-01" or proof.get("sha256") != engine.prior.SECTOR_SHA):
        raise RuntimeError("B148_B1_OWNED_SECTOR_REFERENCE_WRONG_ASOF")
    # Underlying V5 source metadata is not a path dependency in this experiment.
    return mapping, sectors, {"local_path": str(engine.prior.SECTOR_PIN), "sha256": proof["sha256"],
        "bytes": proof["bytes"], "classification_observation_day": SECTOR_VINTAGE,
        "mapped_symbols": len(mapping), "sectors": len(sectors),
        "primary": "classifications enter routing strictly after the observation day",
        "retrospective": "STATIC_NON_PIT comparison only; outside design selection, fitted inputs and live"}


def _whitebox_native(code, native_frame, actions, calendar, target, candidate):
    """Evaluate exact W/Y and V122 on the same native prefix as the market projection."""
    _, engine, track, (reference, adjusted, formula) = _dependencies()
    native = track._native_prefix(native_frame, int(target[-1]))
    events = track._causal_events(actions, int(target[-1]))
    groups = track._segment_days(native, events, target)
    w = np.full(len(target), np.nan)
    y = w.copy()
    close = w.copy()
    rs = {name: w.copy() for name in ("ret20", "ret60", "vol60")}
    b1 = np.zeros(len(target), dtype=bool)
    evaluate_b1 = track.board_of(code)
    for epoch, selected in groups.items():
        days, rows = map(np.asarray, zip(*selected, strict=True))
        slots = np.searchsorted(target, days)
        effective = events[:epoch]
        last = int(days[-1])
        prices = adjusted(native, last, effective)
        indicators = formula.formula_features(formula.UntilD(prices, last))
        observed = indicators.iloc[rows]
        w[slots], y[slots], close[slots] = observed.W, observed.Y, observed.close
        for name, values in engine.features._market_epoch(prices, days, calendar).items():
            rs[name][slots] = values
        # W>Y is a necessary frozen V122 precondition. Only potential entry
        # rows need the exact remaining checks, which retain UNKNOWN as no hit.
        check = candidate[slots] & np.isfinite(w[slots]) & np.isfinite(y[slots]) & (w[slots] > y[slots])
        if evaluate_b1 is None or not np.any(check):
            continue
        price_array = prices[list(track.ENGINE_FIELDS)].to_numpy(dtype=np.float64)
        cursor = track._Cursor(reference, formula, native, effective, price_array,
                               indicators, prices.index.to_numpy())
        for day, row, slot in zip(days[check], rows[check], slots[check], strict=True):
            b1[slot] = cursor.score(int(day), int(row), evaluate_b1)["ENGINEERING_MATCH"] is True
    amount = engine.features._market_amount(native, calendar)[np.searchsorted(calendar, target)]
    trend = np.isfinite(w) & (w > y) & (b147._divide(close, y) < 1.15)
    bits = first_bull_flip(w, y).astype(np.uint8) | 2 * b1.astype(np.uint8)
    bit_fields = (amount, rs["ret20"], rs["ret60"], rs["vol60"], trend.astype(float))
    return bits, bit_fields


def _init_worker(warmup, axis, live_end=None):
    global _WORK
    b147._native_init(warmup, axis, live_end)
    _WORK = b147._NATIVE


def _stock_packet(code, frame, actions, flags, warmup, axis, *,
                  minimum_candidate, prior_tail=None, previous_static=np.nan, live_day=None):
    kb = _WORK[0]
    scale, shift = kb.owner.base.OLD._basis(warmup, actions)
    ix = np.searchsorted(warmup, axis)
    if live_day is None:
        normalized, volume, amount = b147._raw_timeline(frame, flags, warmup, (scale, shift))
    else:
        normalized, volume, amount = b147._raw_timeline(frame.iloc[-1:], flags, warmup, (scale, shift),
                                                       require_after=live_day)
        prior_values, prior_volume, prior_amount, prior_scale, prior_shift = prior_tail
        m = len(prior_scale)
        if (not np.allclose(scale[-m - 1:-1], prior_scale, rtol=2e-12, atol=2e-12)
                or not np.allclose(shift[-m - 1:-1], prior_shift, rtol=2e-12, atol=2e-12)):
            return None
        recent = slice(-m - 1, -1)
        normalized[recent], volume[recent], amount[recent] = prior_values, prior_volume, prior_amount
    dated_name = ""
    if live_day is not None:
        value = flags["name"].iloc[-1]
        if isinstance(value, str):
            dated_name = value.strip()
    base = b147._assemble_stock(kb, code, normalized, volume, amount, scale, shift, warmup, flags, ix,
                               dated_name, live_delimit=live_day, previous_static=previous_static)
    offsets, old_x, turnover, peers, paths, permissions, totals, static, unknown, tail, name = base
    full_return = b147._divide(normalized[:, 3] * scale + shift,
                              b147._lag(normalized[:, 3], 1) * scale + shift) - 1
    # Industry reference preserves B1-local SH/SZ denominator independently of pool size.
    if not code.endswith(".BJ"):
        target = axis if live_day is None else warmup[-2:]
        admitted = np.zeros(len(target), bool)
        selected = offsets[axis[offsets] >= minimum_candidate]
        admitted[selected + (live_day is not None)] = True
        bits, industry = _whitebox_native(code, frame, actions, warmup, target, admitted)
        if live_day is not None:
            bits, industry = bits[-1:], tuple(x[-1:] for x in industry)
    else:
        bits = np.zeros(len(ix), np.uint8)
        industry = tuple(np.full(len(ix), np.nan) for _ in SECTOR_FIELDS)
    fip = fip60(full_return)[ix[offsets]]
    x = np.column_stack([fip if key == "FIP_60" else old_x[:, OLD_FEATURE_COLUMNS[key]]
                         for key in FEATURES_WITHOUT_PEER]).astype(np.float32)
    return offsets, x, turnover, peers, paths, permissions, totals, static, unknown, tail, name, (
        bits, industry, full_return[ix])


def _native_worker(job):
    number, rows, minimum_candidate = job
    _, panel, warmup, axis, live_day = _WORK
    end = live_day or b147.HISTORY_END
    packets, missing = [], Counter()
    read_bytes = 0
    for i, code, flags, pin, prior, previous_static in rows:
        frame, actions, _, nbytes = panel.load_native(code, pin)
        read_bytes += nbytes
        if frame is None or frame.empty or actions is None:
            missing["native_or_adjustment_missing"] += 1
            continue
        if int(frame.index[-1]) > end or any(int(action[0]) > end for action in actions):
            raise RuntimeError(f"B148_NATIVE_PREFIX_EXCEEDS_CUTOFF:{code}:{end}")
        if live_day is not None and (int(frame.index[-1]) != end or prior is None):
            missing["accepted_day_or_prior_projection_missing"] += 1
            continue
        packet = _stock_packet(code, frame, actions, flags, warmup, axis,
                               minimum_candidate=minimum_candidate, prior_tail=prior,
                               previous_static=previous_static, live_day=live_day)
        if packet is None:
            missing["historical_affine_prefix_changed"] += 1
            continue
        packets.append((i, packet))
    return packets, {"shard": number, "pid": mp.current_process().pid, "bytes": read_bytes, "missing": dict(missing)}


def _execute_native(warmup, axis, records, *, live_day, workers, minimum_candidate):
    jobs = ((shard, rows, minimum_candidate) for shard, rows in b147._partition(records))
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn"), initializer=_init_worker,
                             initargs=(warmup, axis, live_day)) as pool:
        yield from pool.map(_native_worker, jobs, buffersize=workers)


def _storage(codes, shape):
    return {
        **{key: np.full(shape, np.nan) for key in b147.PATH_KEYS},
        **{key: np.zeros(shape, dtype=bool) for key in b147.FLAG_KEYS},
        "names": np.full(len(codes), "", dtype=object),
        "names_source": np.full(len(codes), "CANNOT_CONFIRM", dtype=object),
    }


def _telemetry(telemetry):
    return {"shards": len(telemetry), "native_worker_pids": sorted({r["pid"] for r in telemetry}),
            "native_bytes": sum(r["bytes"] for r in telemetry),
            "native_missing": dict(sum((Counter(r["missing"]) for r in telemetry), Counter()))}


def _add_snapshot(state, i, packet, *, position, live):
    offsets, x, amount, peers, paths, flags, daily, static, unknown, tail, name, extra = packet
    bits, sector, market_ew = extra
    if not live:
        valid = offsets > 0
        state["stocks"][i] = offsets[valid] - 1, x[valid], amount[valid]
        for key, values in zip(b147.PATH_KEYS + b147.FLAG_KEYS, paths + flags, strict=True):
            state["data"][key][i] = values[1:]
        state["peers"][i] = peers[1:]
        state["bits"][i] = bits[1:]
        for target, values in zip(state["sector"], sector, strict=True):
            target[i] = values[1:]
        b147._reduce_totals(state["totals"], daily)
        state["ew"][i] = market_ew
    else:
        if len(offsets):
            d0, x0, a0 = state["stocks"][i]
            state["stocks"][i] = np.r_[d0, offsets + position], np.concatenate((x0, x)), np.r_[a0, amount]
        for key, values in zip(b147.PATH_KEYS + b147.FLAG_KEYS, paths + flags, strict=True):
            state["data"][key][i, position] = values[0]
        state["peers"][i, -1] = peers[-1]
        state["bits"][i, position] = bits[0]
        for target, values in zip(state["sector"], sector, strict=True):
            target[i, position] = values[0]
        for key in daily:
            state["totals"][key][-1] += daily[key][0]
        state["ew"][i, -1] = market_ew[-1]
        if name:
            state["data"]["names"][i] = name
            state["data"]["names_source"][i] = f"{state['data']['calendar'][position]}_DATED_SELECTOR"
    state["static"][i] = static
    state["unknown_st"] += unknown
    if state["tails"] is not None:
        state["tails"][i] = tail


def _historical_projection(*, workers, live):
    kb, engine, _, _ = _dependencies()
    panel = engine.panel
    files, native, calendar, warmup, owner_proof = panel.manifest()
    if len(calendar) != 1675 or tuple(calendar[[0, -1]]) != (20200102, b147.HISTORY_END):
        raise RuntimeError("B148_SIGNED_HISTORICAL_CALENDAR_MISMATCH")
    axis = np.r_[20191231, calendar]
    if not np.array_equal(warmup[-len(axis):], axis):
        raise RuntimeError("B148_HISTORICAL_OWNER_AXIS_MISMATCH")
    frame, panel_proof = panel.panel_rows(files, axis)
    codes = np.asarray(sorted(code for code in frame["ts_code"].unique() if b147.board_of(code) < 4))
    index = {code: i for i, code in enumerate(codes)}
    records = [(index[code], code, b147._flags(group), panel.native_pin(native.get(code)), None, np.nan)
               for code, group in frame.groupby("ts_code", sort=False) if code in index]
    del frame, native
    shape = (len(codes), len(calendar))
    data = _storage(codes, shape)
    data.update(calendar=calendar, codes=codes, feature_names=FEATURES)
    state = {"data": data, "warmup": warmup, "facts": {}, "stocks": {}, "tails": {} if live else None,
             "static": np.full(len(codes), np.nan), "unknown_st": 0,
             "peers": np.full((len(codes), len(calendar) + b147.PEER_LOOKBACK), np.nan),
             "bits": np.zeros(shape, np.uint8), "sector": [np.full(shape, np.nan) for _ in SECTOR_FIELDS],
             "ew": np.full((len(codes), len(axis)), np.nan),
             "totals": {key: np.zeros(len(axis), dtype=float) for key in kb.TOTAL_FIELDS}}
    start, telemetry = time.monotonic(), []
    minimum = 20261104 if live else 20230101
    for packets, receipt in _execute_native(warmup, axis, records, live_day=None, workers=workers,
                                            minimum_candidate=minimum):
        for i, packet in packets:
            _add_snapshot(state, i, packet, position=None, live=False)
        telemetry.append(receipt)
        if len(telemetry) % workers == 0:
            print(json.dumps({"phase": "B148_NATIVE", "shards": len(telemetry), "total": b147.SHARDS,
                              "seconds": time.monotonic() - start}), flush=True)
    if len(state["stocks"]) < 3000:
        raise RuntimeError("B148_HISTORICAL_READER_TOO_FEW_SYMBOLS")
    data["provenance"] = {"signed_price_reader": owner_proof, "owner_projection": panel_proof,
                          "missing_static_ST_before_signed_name_veto": state["unknown_st"],
                          "native": _telemetry(telemetry)}
    return state


def _append_day(state, day, *, workers):
    data = state["data"]
    _, engine, _, _ = _dependencies()
    panel = engine.panel
    reader, _ = panel.owner()._reader()
    accepted, snapshots, receipt = b147._project_accepted_date(day, panel.owner(), reader)
    index = {code: i for i, code in enumerate(data["codes"])}
    position = len(data["calendar"])
    warmup = np.r_[state["warmup"], day]
    state["warmup"] = warmup
    data["calendar"] = np.r_[data["calendar"], day]
    prior = state["tails"]
    state["tails"] = {}
    records = [(index[code], code, b147._flags(group), panel.native_pin(snapshots.get(code)),
                prior.get(index[code]), state["static"][index[code]])
               for code, group in accepted.groupby("ts_code", sort=False) if code in index]
    del accepted, snapshots
    n = len(data["codes"])
    for key in b147.PATH_KEYS:
        data[key] = np.column_stack((data[key], np.full(n, np.nan)))
    for key in b147.FLAG_KEYS:
        data[key] = np.column_stack((data[key], np.zeros(n, bool)))
    state["sector"] = [np.column_stack((a, np.full(n, np.nan))) for a in state["sector"]]
    for key in ("peers", "ew"):
        state[key] = np.column_stack((state[key], np.full(n, np.nan)))
    state["bits"] = np.column_stack((state["bits"], np.zeros(n, np.uint8)))
    state["totals"] = {key: np.r_[value, 0.] for key, value in state["totals"].items()}
    receipts = []
    for packets, info in _execute_native(warmup, np.array([day]), records, live_day=day, workers=workers,
                                         minimum_candidate=day):
        for i, packet in packets:
            _add_snapshot(state, i, packet, position=position, live=True)
        receipts.append(info)
    projected = len(state["tails"])
    # A missing increment is not a tradable bar; preserve older tail only.
    for i in prior.keys() - state["tails"].keys():
        values, volumes, amounts, scale, shift = prior[i]
        state["tails"][i] = (np.vstack((values[1:], np.full((1, 4), np.nan))),
            np.r_[volumes[1:], np.nan], np.r_[amounts[1:], np.nan], np.r_[scale[1:], scale[-1]],
            np.r_[shift[1:], shift[-1]])
    receipt.update(_telemetry(receipts), after_exact_source_and_affine=projected, owner_market_scope="PARTIAL")
    state["facts"][day] = receipt
    print(json.dumps({"phase": "B148_LIVE_NATIVE", "date": day, "reader_candidates": len(records),
                      "missing": receipt["native_missing"]}), flush=True)


def _tail_set(x, percent, top):
    count = (len(x) * percent + 99) // 100
    order = np.argsort(-x, kind="stable")
    return order[:count] if top else order[len(x) - count:]


def _hot_lag_bits(fields, codes, sector_map, sectors):
    """B1-33/B1-35 frozen Hot60 + industry R20 and turnover tails, using static map only."""
    amount, r20, r60, vol, trend = fields
    industry = np.array([sector_map.get(code, -1) for code in codes])
    shsz = np.array([not code.endswith(".BJ") for code in codes])
    groups = [np.flatnonzero(shsz & (industry == s)) for s in range(len(sectors))]
    heat = np.full((len(sectors), amount.shape[1]), np.nan)
    for s, rows in enumerate(groups):
        known = np.isfinite(r60[rows]).sum(axis=0)
        heat[s] = b147._divide(np.nansum(r60[rows], axis=0), known)
    hit = np.zeros(amount.shape, bool)
    for day, values in enumerate(heat.T):
        offered = np.flatnonzero(shsz & np.isfinite(vol[:, day]))
        allow = np.zeros(len(codes), bool)
        allow[offered] = True
        allow[offered[_tail_set(vol[offered, day], 30, True)]] = False
        known_sectors = np.flatnonzero(np.isfinite(values))
        hot = known_sectors[_tail_set(values[known_sectors], 20, True)]
        for s in hot:
            group = groups[s]
            common = np.isfinite(amount[group, day]) & (amount[group, day] > 0) & np.isfinite(r20[group, day])
            names = group[common]
            if len(names) < 8:
                continue
            low_amount = _tail_set(amount[names, day], 50, False)
            lagging = _tail_set(r20[names, day], 50, False)
            names = names[np.intersect1d(low_amount, lagging, assume_unique=True)]
            hit[names, day] = allow[names] & (trend[names, day] == 1)
    return hit


def _pool_rows(stocks, peers, calendar, kind, *, minimum_day, workers):
    rows, codes, fields, amounts = [], [], [], []
    minimum = int(np.searchsorted(calendar, minimum_day))
    for i, (days, feats, amount) in stocks.items():
        valid = days >= minimum
        if kind == "light":
            valid &= amount < POOL_CUT
        if np.any(valid):
            rows.append(days[valid])
            codes.append(np.full(np.count_nonzero(valid), i, np.int32))
            fields.append(feats[valid])
            amounts.append(amount[valid])
    day, code = np.concatenate(rows).astype(np.int32), np.concatenate(codes)
    permutation = np.lexsort((code, day))
    day, code = day[permutation], code[permutation]
    market_values = np.concatenate(fields)[permutation]
    amount = np.concatenate(amounts)[permutation]
    raw_fip = market_values[:, FIP_COLUMN].copy()
    peer, receipt = b147._peer_values(peers, day, code, len(calendar), workers=workers)
    raw = np.column_stack((market_values[:, :PEER_COLUMN], peer.astype(np.float32), market_values[:, PEER_COLUMN:]))
    # Lower DGW ID means smoother directional information. Preserve raw ID separately.
    raw[:, FIP_COLUMN] *= -1
    x = np.empty(raw.shape, np.float32)
    starts = np.searchsorted(day, np.arange(len(calendar) + 1))
    for d in np.flatnonzero(np.diff(starts)):
        sl = slice(starts[d], starts[d + 1])
        x[sl] = b147.rank_block(raw[sl])
    return {"signal": day, "code": code, "amount20": amount, "x": x, "fip_60": raw_fip,
            "fip_rank": x[:, FIP_COLUMN], "peer": receipt}


def _cohort_labels(data, *, make_benchmark):
    """One shared broad cohort per scheduled horizon. Candidate labels need only H3/H5/H10."""
    calendar, symbols = data["calendar"], data["codes"]
    day, code = data["signal"], data["code"]
    all_days = np.arange(len(calendar))
    order = np.argsort(code, kind="stable")
    starts = np.searchsorted(code[order], np.arange(len(symbols) + 1))
    baseline_horizons = BENCHMARK_HORIZONS if make_benchmark else ()
    scheduled = {h: (np.zeros(len(calendar)), np.zeros(len(calendar), np.int32),
                     np.full(len(calendar), -1, np.int32)) for h in (*baseline_horizons, 2)}
    candidate = {field: {h: np.full(len(day), -1, np.int32) if field in ("exit", "early_exit")
                         else np.full(len(day), np.nan) for h in HORIZONS} for field in LABEL_FIELDS}
    trigger = np.zeros(len(day), bool)
    members = Counter()
    for i, symbol in enumerate(symbols):
        rows = order[slice(*starts[i:i + 2])]
        if not make_benchmark and not len(rows):
            continue
        o, low, c, scale, shift = (data[key][i] for key in (
            "market_open", "market_low", "market_close", "action_scale", "action_shift"))
        flags = tuple(data[key][i] for key in b147.FLAG_KEYS)
        args = (o, c, scale, shift, *flags)
        if make_benchmark:
            for h, (sums, counts, max_exit) in scheduled.items():
                net, exit_idx, _ = b147._net_label(*args, all_days, all_days + h, h == 2)
                known = np.isfinite(net) & np.isfinite(c)
                if h == 5 and np.any(known):
                    members[symbol[-2:]] += 1
                sums += np.where(known, net, 0.)
                counts += known
                max_exit[:] = np.maximum(max_exit, np.where(known, exit_idx, -1))
        if len(rows):
            selected = day[rows]
            d1 = selected + 1
            early = (d1 < len(calendar)) & (c[np.minimum(d1, len(calendar) - 1)] < low[selected])
            trigger[rows] = early
            for h in HORIZONS:
                fixed = b147._net_label(*args, selected, selected + h, False)
                stop = b147._net_label(*args, selected, selected + np.where(early, 2, h), early)
                for field, values in zip(LABEL_FIELDS, (*fixed, *stop), strict=True):
                    candidate[field][h][rows] = values
    early_sums, early_counts, early_exit = scheduled.pop(2)
    candidate.update(benchmark={h: b147._divide(sums, counts) for h, (sums, counts, _) in scheduled.items()},
                     benchmark_exit={h: e for h, (_, _, e) in scheduled.items()},
                     benchmark_count={h: n for h, (_, n, _) in scheduled.items()}, early_trigger=trigger,
                     benchmark_early=b147._divide(early_sums, early_counts), benchmark_early_exit=early_exit,
                     benchmark_members=dict(members))
    return candidate


def _finish(state, *, live, workers, reference):
    data = state["data"]
    kb, engine, _, _ = _dependencies()
    calendar, codes = data["calendar"], data["codes"]
    market, regime, daily = b147._market(kb, state["totals"])
    broad = state["ew"][:, 1:].copy()
    bj = np.array([code.endswith(".BJ") for code in codes])
    broad[np.ix_(bj, calendar < 20211115)] = np.nan
    market_ew = b147._divide(np.nansum(broad, axis=0), np.isfinite(broad).sum(axis=0))
    b60 = market[:, b147.MARKET.index("B60")]
    data.update(market=market, regime=regime, market_daily=daily, market_ew_ret1=market_ew,
                b60_change_1d=b60 - b147._lag(b60, 1))
    names, name_receipt = b147._display_names()
    for i, code in enumerate(codes):
        if not data["names"][i] and code in names:
            data["names"][i] = names[code]
            data["names_source"][i] = "STATIC_DISPLAY_20260812"
    filtered, veto = b147._static_veto(state["stocks"], codes, calendar, names, name_receipt)
    mapping, sectors, _ = _sector_reference(engine)
    heat = _hot_lag_bits(state["sector"], codes, mapping, sectors)
    bits = state["bits"]
    window_start = 20261104 if live else int(calendar[0])
    result = {}
    for pool in ("wide", "light"):
        pool_data = {**data, **_pool_rows(filtered, state["peers"], calendar, pool,
                                        minimum_day=window_start, workers=workers), "pool": pool}
        c, d = pool_data["code"], pool_data["signal"]
        laggard = heat[c, d].astype(np.uint8) * 4
        pool_data.update(whitebox_bits=bits[c, d] | np.where(calendar[d] > SECTOR_VINTAGE, laggard, 0),
                         static_non_pit_whitebox_bits=bits[c, d] | laggard,
                         provenance={**data["provenance"], "source_reference": reference,
                                     "static_ST_veto": veto, "peer": pool_data["peer"],
                                     "feature_names": list(FEATURES), "macro_columns_in_model": 0,
                                     "benchmark_and_stress": "Signed broad main/ChiNext/STAR and BJ since 2021-11-15; stress uses equal same-day constituent returns",
                                     "whitebox": "bit1 exact W <= Y to W > Y on two adjacent known market dates; bit2 frozen V122; bit4 B1-33 published Hot60 laggard"},
                         live_provenance={"status": "PARTIAL", "dated_sources": state["facts"], "FIT": 0, "sample_FIT": 0,
                                          "name_reference": name_receipt})
        if pool == "wide":
            pool_data.update(_cohort_labels(pool_data, make_benchmark=not live))
        else:
            wide = result["wide"]
            stride = len(codes)
            wide_index = wide["signal"].astype(np.int64) * stride + wide["code"]
            light_index = d.astype(np.int64) * stride + c
            selected = np.searchsorted(wide_index, light_index)
            if np.any(selected >= len(wide_index)) or not np.array_equal(light_index, wide_index[selected]):
                raise RuntimeError("B148_LIGHT_IS_NOT_EXACT_SUBSET")
            for key in LABEL_FIELDS:
                pool_data[key] = {h: wide[key][h][selected] for h in HORIZONS}
            for key in ("benchmark", "benchmark_exit", "benchmark_count", "benchmark_early",
                        "benchmark_early_exit", "benchmark_members"):
                pool_data[key] = wide[key]
            pool_data["early_trigger"] = wide["early_trigger"][selected]
        result[pool] = pool_data
    return result


def load_history(*, workers=WORKERS):
    reference = preflight()
    return _finish(_historical_projection(workers=workers, live=False), live=False, workers=workers,
                   reference=reference)


def load_live(*, workers=WORKERS):
    reference = preflight()
    state = _historical_projection(workers=workers, live=True)
    for day in b147.LIVE_DATES:
        _append_day(state, day, workers=workers)
    return _finish(state, live=True, workers=workers, reference=reference)
