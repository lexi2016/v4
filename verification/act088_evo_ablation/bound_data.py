"""ACT-088-GO source custody and in-memory causal projections."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "act084_refined_account"))
from acct_inputs import ORACLE, bind, board, file_sha, module_refs, rank_key
from hist_inputs import tape_metadata

FIRST, LAST, ALIGN = 20190102, 20231229, 20200117
HORIZON = 10
UNKNOWN = "UNKNOWN_L2"
DOT_ID = "1NN9MjRyW4_ybzaabC-zl3upGr9aACKWE"
DOT_SHA = "bfba6cddd5e15c4c0cd937750d0ed9988ea09a271fb188beb3175ac1e68cf4a5"
ALLOWED_NATIVE = "a56c962378a5d3dd86a90186cc830ee6c8fd968557ce6eddeb310d203c5ff3c0"
PREDECESSOR = "ACT084_REFINED_MODE_ACCOUNT_20261201.S3kE26jJ"
SAMPLE_CODES = ("000001.SZ", "300750.SZ", "600000.SH")


def dot_l2(path):
    payload = path.read_bytes()
    if len(payload) != 1611010 or sha256(payload).hexdigest() != DOT_SHA:
        raise ValueError("Dot V5-80 File ID, byte count or SHA mismatch")
    data = json.loads(payload)
    symbolCol = data["columns"].index("symbol")
    l2Col = data["columns"].index("l2")
    l2 = {r[symbolCol]: r[l2Col] for r in data["rows"]}
    if len(l2) != len(data["rows"]) or len(l2) != 5579:
        raise ValueError("Dot static L2 map has duplicate or missing identity")
    if any(not isinstance(v, str) or v not in data["l2_dictionary"] for v in l2.values()):
        raise ValueError("Dot L2 classification conflicts with its dictionary")
    return l2


def bind_sources(out):
    root = out.parent.parent
    source = root / PREDECESSOR
    state = bind(source)
    inp, _ = module_refs()
    probes = inp.verify_profile("compute")
    probes["sealed_recorder_read_denied"] = inp.sandbox_check(
        "file-read-data", HERE.parent / "act086_frozen_contract" / "run_act086_forward_paper_recorder.py"
    ) == 1
    if not all(probes.values()):
        raise PermissionError("ACT088 sandbox allowlist probes failed")

    original = json.loads((source / "X_FREEZE.json").read_bytes())
    method = json.loads((source / "METHOD_FREEZE.json").read_bytes())
    confirm = json.loads((source / "Y_IMPLEMENTATION_FREEZE.json").read_bytes())
    tape_path = source / "FROZEN_SIGNAL_INPUTS.zip"
    tape_sha = file_sha(tape_path)
    if not (tape_sha == original["manifest"] == confirm["x_sha"]
            and file_sha(source / "METHOD_FREEZE.json") == confirm["method_sha"]
            and original["historical_outcomes"] == 0
            and not tape_path.stat().st_mode & 0o222):
        raise ValueError("ACT084 frozen signal input changed")
    with ZipFile(tape_path) as z:
        meta = json.loads(z.read("META.JSON"))
    if not (meta["dates"] == state["dates"] and meta["breadth"] == state["breadth"].tolist()
            and meta["pins"] == state["pins"]
            and meta["act083_tape_sha"] == state["act083_tape_sha"]
            and state["pins"] == {k: method["pinned_inputs"][k] for k in state["pins"]}):
        raise ValueError("ACT084 and raw tape do not share locked source identity")

    days = state["dates"]
    if not (len(days) == 1214 and days[0] == FIRST and days[-1] == LAST and ALIGN in days):
        raise ValueError("evaluation period or session count changed")
    candidates = meta["candidates"]["MODE_A_CORE"]
    if (sum(map(len, candidates)), sum(map(bool, candidates))) != ORACLE["MODE_A_CORE"]:
        raise ValueError("MODE_A_CORE candidate oracle changed")
    counts = Counter(order[1] for batch in candidates for order in batch)
    for d, batch in enumerate(candidates):
        if (batch != sorted(batch, key=rank_key)
                or len({o[1] for o in batch}) != len(batch)
                or any(o[0] != d or not o[2] or board(o[1]) == "STAR" for o in batch)
                or batch and state["breadth"][d] >= .554590):
            raise ValueError("MODE_A_CORE mask or rank provenance changed")

    with ZipFile(state["act082_feature_path"]) as z:
        ledger = tape_metadata(z, state)["source_ledger"]
    entries = []
    for e, w in zip(state["entries"], ledger, strict=True):
        if (e["code"] != w["code"] or e["valid_prefix_bytes"] != w["bytes"]
                or e["date_header_sha256"] != w["date_keys_sha256"]
                or e["last_legal_date"] > LAST):
            raise ValueError("native prefix ledger or date boundary mismatch")
        if board(e["code"]) != "STAR":
            entries.append((e, w["raw_sha256"]))
    if not (len(entries) == 4451 and set(counts) <= {e["code"] for e, _ in entries}
            and inp.ROOT.name == ALLOWED_NATIVE):
        raise ValueError("full-A eligible bound universe changed")
    return state, entries, candidates, counts, probes, tape_sha


def causal_features(t, adj, history_index, n, offset):
    """Compute causal trailing ranges on positive-volume valid stock observations."""
    m = len(t)
    ranges = t["high"].astype(float) - t["low"]
    volume = t["volume"].astype(float)
    opening, closing = t["open"], t["close"]
    amp = np.full(m, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        amp[1:] = ranges[1:] * adj[1:] / (closing[:-1] * adj[:-1])
    _, source = module_refs()
    amplitude = source.moving_mean_exact(amp, 60)
    leg = np.full(m, np.nan)
    s1 = np.zeros(m, dtype=bool)
    if m >= 20:
        window = np.lib.stride_tricks.sliding_window_view(volume, 20)
        leg[19:] = np.mean(window[:, 15:], axis=1) / np.mean(window[:, :15], axis=1)
        upper = t["high"].astype(float) - np.maximum(opening, closing)
        wick = np.divide(upper, ranges, out=np.zeros(m), where=ranges > 0)
        s1[20:] = (volume[20:] >= 2.5 * np.median(window[:-1], axis=1)) & (
            (closing[20:] < opening[20:]) | (wick[20:] >= .45)
        )
    trigger_days = history_index[s1]
    last_trigger = np.searchsorted(trigger_days, history_index, side="right") - 1
    recent_s1 = np.zeros(m, dtype=bool)
    found = last_trigger >= 0
    recent_s1[found] = history_index[found] - trigger_days[last_trigger[found]] < 10
    inside = history_index >= offset
    loc = history_index[inside] - offset
    out = {k: np.full(n, np.nan) for k in ("amplitude", "leg")}
    out.update(s1_recent=np.ones(n, dtype=bool), qgqm_known=np.zeros(n, dtype=bool))
    out["amplitude"][loc] = amplitude[inside]
    out["leg"][loc] = leg[inside]
    out["s1_recent"][loc] = recent_s1[inside]
    # 20 previous positive-volume observations must have existed when the
    # earliest covered market session opened. No missing-history S1 pass.
    first_full = history_index[20] if m > 20 else np.iinfo(np.int64).max
    out["qgqm_known"][loc] = history_index[inside] - 9 >= first_full
    return out


def benchmark_outcomes(px):
    """Only common execution endpoints define the all-A denominator."""
    length = len(px["good"]) - HORIZON
    signal_observed = px["good"][:length]
    opening_observed = px["good"][1:length+1]
    can_buy = px["buy"][1:length+1]
    mature = can_buy & px["sell"][HORIZON:]
    ratio = np.zeros(length)
    ratio[mature] = px["close"][HORIZON:][mature] / px["open"][1:length+1][mature]
    return ratio, signal_observed, opening_observed, can_buy, mature


def price_observations(entry, expected, keep, state, calendar, offset):
    inp, src = module_refs()
    raw = inp.read_prefix(entry)
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"native OHLCV prefix changed: {entry['code']}")
    q = np.frombuffer(raw, dtype=src.NATIVE)
    if int(q["date"][-1]) > LAST:
        raise ValueError("evaluation consumed an out-of-window record")
    ix = np.searchsorted(calendar, q["date"])
    mask = ((ix < len(calendar)) & (calendar[np.minimum(ix, len(calendar)-1)] == q["date"])
            & src.price_mask(q))
    x, bars = ix[mask], q[mask]
    # Match ACT084's admitted forward adjustment, which uses valid price rows
    # before filtering zero-volume sessions. Per-feature windows use traded rows.
    f, _ = src.adjustments(bars["date"], bars["close"] * .01, state["actions"].get(entry["code"], []))
    active = bars["volume"] > 0
    traded, adj, pos = bars[active], f[active], x[active]
    recent = pos >= offset
    slots = pos[recent] - offset
    n = len(state["dates"])
    px = {k: np.full(n, np.nan) for k in ("open", "close")}
    px["open"][slots] = traded["open"][recent] * .01 * adj[recent]
    px["close"][slots] = traded["close"][recent] * .01 * adj[recent]
    good = np.isfinite(px["open"]) & np.isfinite(px["close"]) & (px["open"] > 0) & (px["close"] > 0)
    one = np.zeros(n, dtype=bool)
    one[slots] = traded["high"][recent] == traded["low"][recent]
    previous = np.full(n, np.nan)
    earlier = np.flatnonzero(recent)
    earlier = earlier[earlier > 0]
    previous[pos[earlier] - offset] = traded["close"][earlier-1] * .01 * adj[earlier-1]
    comparable = np.isfinite(previous) & (previous > 0)
    px["buy"] = good & (~one | (comparable & (px["open"] <= previous)))
    px["sell"] = good & (~one | (comparable & (px["close"] >= previous)))
    px["one_price_up"] = one & comparable & (px["open"] > previous)
    px["good"] = good
    outcomes = benchmark_outcomes(px)
    if keep:
        px.update(causal_features(traded, adj, pos, n, offset))
    return entry["code"], px if keep else None, outcomes, len(raw), int(q["date"][-1])


def load_prices(state, entries, counts, workers, canary=False):
    calendar = np.array(state["calendar"])
    offset = len(calendar) - len(state["dates"])
    prices = {}
    n = len(state["dates"]) - HORIZON
    ratios = np.zeros(n)
    raw_count = np.zeros(n, dtype=np.int32)
    opening_count = np.zeros_like(raw_count)
    buyable = np.zeros_like(raw_count)
    paired = np.zeros_like(raw_count)
    paired_without_d = np.zeros_like(raw_count)
    budget = total = latest = securities = 0

    if canary:
        entries = [(e, w) for e, w in entries if e["code"] in SAMPLE_CODES]
        if set(e["code"] for e, _ in entries) != set(SAMPLE_CODES):
            raise ValueError("representative frozen canary symbols unavailable")
    budget = sum(e["valid_prefix_bytes"] for e, _ in entries)
    def work(pair):
        e, expected = pair
        return price_observations(e, expected, canary or e["code"] in counts, state, calendar, offset)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for code, px, outcomes, consumed, date in pool.map(work, entries, buffersize=workers*2):
            ratio, covered, opening, bought, mature = outcomes
            securities += 1
            total += consumed
            latest = max(latest, date)
            if px is not None:
                prices[code] = px
            ratios += ratio
            raw_count += covered
            opening_count += opening
            buyable += bought
            paired += mature
            paired_without_d += mature & ~covered
            if securities % 1000 == 0:
                print(f"ACT088 bounded prefixes {securities}/{len(entries)}, bytes={total}", flush=True)
    if (total != budget or latest > LAST or np.any(opening_count < buyable)
            or np.any(buyable < paired) or np.any(paired <= 0) and not canary):
        raise ValueError("benchmark coverage or source read reconciliation failed")
    benchmark = dict(sum_gross_ratio=ratios, covered_at_signal=raw_count,
                     observed_opening=opening_count, buyable=buyable, paired=paired,
                     paired_without_D_bar=paired_without_d)
    receipt = dict(symbols=securities, candidates_symbols=len(prices), expected_prefix_bytes=budget,
                   actual_prefix_bytes=total, latest_record_date=latest, prohibited_2024_plus_bytes=0,
                   outside_raw_prefix_bytes=0, synthetic_bars=0)
    return prices, benchmark, receipt
