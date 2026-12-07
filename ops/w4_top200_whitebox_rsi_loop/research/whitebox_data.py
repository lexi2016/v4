"""Phase custody and the reused causal W4 quote/label adapters."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ARCHIVE = Path.home() / "Desktop/待删除文件夹"
OLD_W4 = ARCHIVE / "V4_W4_PICK_TOP200_DATA_01/research"
TOP = ARCHIVE / "V4_DIAG_TOP200_PORTRAIT_01"
B3 = ARCHIVE / "V4_SUB_B2B3_DNA_EVENT_01"
TASK = "V4-W4-TOP200-WHITEBOX-RSI-LOOP-01"
SCOPE = "OWNER_AUTHORIZED_PROXY_RESEARCH"
CUTOFF = "2021-12-31"
IS_FIRST = "2008-01-02"
OOS_FIRST = "2022-01-04"
OOS_END = "2026-12-04"
SMOKE_LAST = "2008-01-18"
SMOKE_DAYS = (
    "2008-01-02", "2008-01-03", "2008-01-04", "2008-01-07", "2008-01-08",
    "2008-01-09", "2008-01-10", "2008-01-11", "2008-01-14", "2008-01-15",
)
REQUIRED = ("quotes", "pool", "calendar", "baselines")
OPTIONAL = ("incumbent", "industry", "recent_cap", "confirmed_regime")
SAFETY = {
    "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
    "orders_sent": False, "pit_certified": False, "FIT": 0, "B2_runs": 0,
    "8873_18874_access": 0, "owner_scope": SCOPE,
}
PROXY_DISCLOSURE = (
    "Frozen static-ST common-pool membership uses historical inputs assembled with a static ST reference. "
    "Membership can reflect information unavailable at the historical decision date and introduce "
    "prospective selection bias. Owner authorized use of the identical frozen pool across the incumbent "
    "and white-box arms. No PIT certification, actual order-book fill, or live eligibility is established."
)
IS_PINS = {
    "quotes": "801b8a6c72a4ae752899682878f6370b6f0f4620b0f88ff241c6eb8b76dd95a4",
    "pool": "4a843b888da6024657282cae08e2ee217ccb5992cd5b41aead5e7018236711bc",
    "calendar": "8d061765e3dfa8936b5e0b0778c6d1038fabed9f5f79dbf75ac5eec3177a37fa",
}


def digest(path):
    with Path(path).open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def json_scalar(value):
    """Convert only NumPy's JSON-compatible scalar kinds."""
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    if isinstance(value, np.str_):
        return str(value)
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def canonical_hash(obj):
    return sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                             allow_nan=False, default=json_scalar).encode()).hexdigest()


def read_json(path):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError(f"Duplicate JSON field {key}")
            out[key] = value
        return out
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique)


def write_json(path, obj):
    content = json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2,
                         allow_nan=False, default=json_scalar)
    with Path(path).open("x", encoding="utf-8") as stream:
        stream.write(content + "\n")


def validate_witness(witness, inputs):
    blocked = witness.get("blocked_open_attempts", [])
    valid = (
        witness.get("phase") == "IS" and witness.get("status") == "PASS"
        and witness.get("owner_scope") == SCOPE and witness.get("pit_certified") is False
        and witness.get("network_allowed") is False and witness.get("is_input_max_date") == CUTOFF
        and re.fullmatch("[a-f0-9]{64}", witness.get("profile_sha256", ""))
        and len(blocked) >= 7 and all(x["errno"] == 1 and x["bytes_read"] == 0 for x in blocked)
        and all(witness.get(key) == 0 for key in (
            "IS_2022_plus_quote_bytes", "IS_2022_plus_parquet_footer_bytes", "IS_2022_plus_read_bytes"
        ))
    )
    allowed = {item["key"]: item["path"] for item in witness.get("allowed_input_opens", [])}
    if not valid or any(allowed.get(key) != str(inputs[key]) for key in REQUIRED):
        raise ValueError("IS_SANDBOX_WITNESS_INVALID")
    return witness


def claim_once(custody, manifest, lock_sha):
    witness = read_json(custody)
    if (witness.get("status") != "AUTHORIZED" or witness.get("attempt") != 1
            or witness.get("lock_sha256") != lock_sha
            or witness.get("manifest_sha256") != digest(manifest)):
        raise ValueError("OOS_CUSTODY_AUTHORIZATION_INVALID")
    marker = custody.with_name("OOS_ANALYSIS_ATTEMPT_USED.json")
    write_json(marker, {"task": TASK, "status": "ATTEMPT_CLAIMED",
                        "lock_sha256": lock_sha, "custody_sha256": digest(custody),
                        "manifest_sha256": witness["manifest_sha256"]})
    return marker


def source_manifest(path, *, is_only):
    obj = read_json(path)
    identities = obj["files"]
    if not set(REQUIRED) <= identities.keys() or set(identities) - set(REQUIRED + OPTIONAL):
        raise ValueError("UNKNOWN_OR_MISSING_INPUT_ROLE")
    if is_only and "recent_cap" in identities:
        raise ValueError("RECENT_MARKET_CAP_FORBIDDEN_BEFORE_LOCK")
    cutoff = CUTOFF if is_only else OOS_END
    for key, item in identities.items():
        source = Path(item["path"])
        if str(source) != obj.get(key) or not source.is_absolute() or source.is_symlink():
            raise ValueError(f"INPUT_SOURCE_SUBSTITUTION_{key}")
        if is_only and key in IS_PINS and item["sha256"] != IS_PINS[key]:
            raise ValueError(f"IS_NONPURE_PIN_{key}")
        if key in ("quotes", "pool") and item["max_date"] != cutoff:
            raise ValueError(f"INPUT_DATE_BOUND_MISMATCH_{key}")
        if not source.is_file() or source.stat().st_size != item["bytes"] or digest(source) != item["sha256"]:
            raise ValueError(f"INPUT_IDENTITY_MISMATCH_{key}")
        if key in ("quotes", "pool") and pq.ParquetFile(source).metadata.num_rows != item["rows"]:
            raise ValueError(f"INPUT_ROW_COUNT_MISMATCH_{key}")
    return obj


def source_modules():
    sys.path.insert(0, str(OLD_W4))
    try:
        from run_w4 import frozen_data_modules, frozen_top200_modules

        stage0, tape_module, labels, _ = frozen_top200_modules()
        loader, _, factor = frozen_data_modules(tape_module)
    finally:
        sys.path.remove(str(OLD_W4))
    return stage0, loader, labels, factor


def reference_hashes():
    files = [
        OLD_W4 / "run_w4.py", OLD_W4 / "w4_core.py",
        *(TOP / name for name in ("top200_stage0.py", "top200_tape.py", "top200_labels.py",
                                   "top200_compute.py")),
        *(B3 / name for name in ("sub_inputs.py", "sub_factors.py", "sub_residual_stable.py",
                                  "B2B3_STAGE0_DICTIONARY.json", "stage1/B2B3_STAGE1_LOCK.json")),
    ]
    return {str(path): digest(path) for path in files}


def strict_open_flags(days, codes, valid, raw):
    """Reject all proven upper-band openings and unresolved opening bases.

    This includes non-flat limit openings. Nominal limits use comparable,
    cent-exact previous raw closes. A possible historical ST band is unknown.
    The same nominal logic rejects lower-band exits and unknown exit quotes.
    """
    _, loader, _, _ = source_modules()
    op, close, factor = (raw[x] for x in ("open", "close", "qfq_relative_factor"))
    buy_limit, unknown, sell_stop, missing = (np.zeros(valid.shape, dtype=bool) for _ in range(4))
    pre = loader._nominal_bands(codes, False)
    post = loader._nominal_bands(codes, True)
    count = np.zeros(len(codes), dtype=int)
    max_price = 2**53 / 100
    for d, day in enumerate(days):
        today = valid[d]
        count += today
        missing[d] = ~today
        if not d:
            unknown[d] = today
            sell_stop[d] = True
            continue
        band = post if day >= loader.REFORM else pre
        previous, opening = close[d - 1], op[d]
        comparable = (
            today & valid[d - 1] & (previous < max_price) & (opening < max_price)
            & (factor[d] > 0) & (factor[d - 1] > 0)
            & np.isclose(factor[d], factor[d - 1], rtol=1e-10, atol=0)
        )
        pc = np.rint(np.where(comparable, previous, 0.) * 100).astype(np.int64)
        oc = np.rint(np.where(comparable, opening, 0.) * 100).astype(np.int64)
        exact = (comparable & (np.abs(previous * 100 - pc) < 1e-5)
                 & (np.abs(opening * 100 - oc) < 1e-5))
        known = exact & (band > 0) & (count > 5)
        upper = (pc * (100 + band) + 50) // 100
        lower = (pc * (100 - band) + 50) // 100
        st_upper = (pc * 105 + 50) // 100
        st_lower = (pc * 95 + 50) // 100
        buy_limit[d] = known & (oc == upper) & (oc > pc)
        unknown[d] = today & (~known | (oc > upper) | (oc < lower)
                             | ((oc == st_upper) & (oc > pc))) & ~buy_limit[d]
        sell_stop[d] = (~known | (oc > upper) | ((oc <= lower) & (oc < pc))
                        | ((oc == st_lower) & (oc < pc)))
    return buy_limit, unknown, sell_stop, missing


@dataclass(slots=True)
class Stage:
    tape: object
    labels: object
    legacy_limit: object
    entry_blocked: np.ndarray
    entry_unknown: np.ndarray
    exit_blocked: np.ndarray
    missing: np.ndarray
    factor_module: object
    routes: pd.DataFrame
    baselines: pd.DataFrame
    incumbent: pd.DataFrame | None
    industry: dict
    cap: dict
    confirmed: np.ndarray
    raw_regimes: np.ndarray
    start: int
    stop: int


def regime_confirmation(regimes):
    """Incumbent B1 confirms a different regime on the second observation."""
    raw = [int(x[1:]) for x in regimes]
    output = np.empty(len(raw), dtype=np.int8)
    current = previous = raw[0]
    for i, value in enumerate(raw):
        if value == previous:
            current = value
        output[i] = current
        previous = value
    return output


def csv_bounds(path, *, date_column, start, end):
    result = pd.read_csv(path, dtype={date_column: str, "ts_code": str})
    values = result[date_column]
    if values.isna().any() or not values.str.fullmatch(r"\d{4}-\d{2}-\d{2}").all():
        raise ValueError(f"BAD_INPUT_DATE {path}")
    if not result.empty and not start <= values.min() <= values.max() <= end:
        raise ValueError(f"INPUT_DATE_OUTSIDE_DECLARED_PHASE {path}")
    return result


def read_stage(manifest, *, phase):
    is_only = phase != "oos"
    end = SMOKE_LAST if phase == "smoke" else CUTOFF if is_only else OOS_END
    first = IS_FIRST if is_only else OOS_FIRST
    stage0, loader, labels, factors = source_modules()
    route = csv_bounds(manifest["calendar"], date_column="trade_date", start="2006-01-01",
                       end=CUTOFF if is_only else OOS_END)
    route = route.loc[route.trade_date <= end].reset_index(drop=True)
    if (route.empty or route.trade_date.iloc[-1] != end or not route.trade_date.is_monotonic_increasing
            or not route.trade_date.is_unique or not route.market_regime.isin(["R1","R2","R3","R4","R5"]).all()):
        raise ValueError("CALENDAR_BAD_BOUND_OR_REGIME")
    days = route.trade_date.to_numpy(dtype="datetime64[D]")
    start = int(np.searchsorted(days, np.datetime64(first)))
    if not 1 <= start < len(days) or str(days[start]) != first:
        raise ValueError("CALENDAR_MISSING_SCORE_START_OR_WARMUP")
    # Decode only projected market data fields from the already bound file.
    filters = [("trade_date", "<=", date.fromisoformat(end))]
    quote = pq.read_table(manifest["quotes"], columns=list(stage0.PRICE_COLUMNS),
                          filters=filters, use_threads=False).to_pandas()
    pool = pq.read_table(manifest["pool"], columns=["trade_date", "ts_code"],
                         filters=filters, use_threads=False).to_pandas()
    if (str(quote.trade_date.min()) != str(days[0]) or str(quote.trade_date.max()) != end
            or str(pool.trade_date.max()) != end):
        raise ValueError("DECODED_PHASE_QUOTE_OR_POOL_BOUND_MISMATCH")
    raw_routes = route.market_regime.to_numpy(dtype=str)
    tape = loader._aligned(quote, pool, days, raw_routes, start, {"phase": phase})
    qd, qs = loader._axis_keys(quote, days, tape.codes)
    raw = {}
    for field in ("open", "high", "low", "close", "qfq_relative_factor"):
        source = field if field == "qfq_relative_factor" else "raw_" + field
        raw[field] = np.full(tape.close.shape, np.nan)
        raw[field][qd, qs] = quote[source].to_numpy(dtype=float)
    del quote, pool, qd, qs
    valid = (tape.ohlc_valid & tape.volume_positive & ~tape.suspended
             & loader._bar_valid(raw["open"], raw["high"], raw["low"], raw["close"]))
    legacy = labels.raw_limits(days, tape.codes, valid, raw, raw["qfq_relative_factor"],
                               loader._opening_flags, loader._nominal_bands, loader.REFORM, tape.suspended)
    blocked, unknown, exits, missing = strict_open_flags(days, tape.codes, valid, raw)
    del raw
    limit = CUTOFF if is_only else OOS_END
    base = csv_bounds(manifest["baselines"], date_column="trade_date", start=first, end=limit)
    incumbent = (csv_bounds(manifest["incumbent"], date_column="trade_date", start=first, end=limit)
                 if "incumbent" in manifest else None)
    confirmed = regime_confirmation(raw_routes)
    if "confirmed_regime" in manifest:
        source = csv_bounds(manifest["confirmed_regime"], date_column="trade_date", start=first, end=limit)
        mapping = dict(zip(source.trade_date, source.confirmed_regime, strict=True))
        for d in range(start, len(days)):
            current = mapping.get(str(days[d]))
            if current is not None:
                if not re.fullmatch(r"R[1-5]", str(current)):
                    raise ValueError("INVALID_CONFIRMED_REGIME")
                confirmed[d] = int(current[1:])
    industry, cap = {}, {}
    for key, column, target in (("industry", "industry", industry), ("recent_cap", "current_market_cap", cap)):
        if key in manifest:
            values = pd.read_csv(manifest[key], dtype={"ts_code": str})
            if values.ts_code.duplicated().any() or values.asof_date.nunique() != 1:
                raise ValueError(f"STATIC_METADATA_IDENTITY_FAIL_{key}")
            target.update({code: (value, asof) for code, value, asof in
                           zip(values.ts_code, values[column], values.asof_date, strict=True)
                           if pd.notna(value)})
    stop = start + len(SMOKE_DAYS) if phase == "smoke" else len(days)
    return Stage(tape, labels, legacy, blocked, unknown, exits, missing, factors, route,
                 base, incumbent, industry, cap, confirmed, raw_routes, start, stop)


def board(stage, d, *, strict):
    """Reproduce the legacy W4 H2 close board and report strict support separately."""
    tape, flags = stage.tape, stage.legacy_limit
    hits = np.full(len(tape.codes), np.nan, dtype=np.float32)
    if d + 2 >= len(tape.days):
        return hits
    enter, leave = d + 1, d + 2
    entry, close = tape.open[enter], tape.close[leave]
    if strict:
        entry_ok = ~(stage.entry_blocked[enter] | stage.entry_unknown[enter] | stage.missing[enter])
    else:
        flat = (entry == tape.high[enter]) & (entry == tape.low[enter]) & (entry == tape.close[enter])
        entry_ok = (flags.confirmed_bar[enter] & ~flags.open_blocked[enter]
                    & ~(flags.open_unknown[enter] & flat) & ~flags.known_suspended[enter])
    observed = (tape.common_pool[d] & entry_ok & flags.confirmed_bar[leave]
                & ~flags.close_blocked[leave] & ~flags.close_unknown[leave] & ~flags.known_suspended[leave]
                & np.isfinite(entry) & (entry > 0) & np.isfinite(close) & (close > 0))
    if observed.any():
        net = np.divide(close * .997, entry * 1.003, out=np.full_like(entry, np.nan), where=observed) - 1
        hits[observed] = stage.labels.topk_mask(net, observed, tape.codes, k=200)[observed]
    return hits


def smoke(manifest_path, out):
    manifest = source_manifest(manifest_path, is_only=True)
    stage = read_stage(manifest, phase="smoke")
    actual = tuple(map(str, stage.tape.days[stage.start:stage.stop]))
    if actual != SMOKE_DAYS:
        raise ValueError("SMOKE_DAY_LIST_MISMATCH")
    daily = []
    for d in range(stage.start, stage.stop):
        mask = stage.tape.common_pool[d]
        row = {"trade_date": str(stage.tape.days[d]), "possible": int(mask.sum())}
        for version, strict in (("strict", True), ("legacy", False)):
            hits = board(stage, d, strict=strict)
            row[f"{version}_observed"] = int(np.isfinite(hits).sum())
            row[f"{version}_winners"] = int(np.nansum(hits))
        daily.append(row)
    possible = sum(r["possible"] for r in daily)
    coverage = sum(r["strict_observed"] for r in daily) / possible
    legacy = sum(r["legacy_observed"] for r in daily) / possible
    if min(coverage, legacy) < .80 or any(min(r["strict_winners"], r["legacy_winners"]) != 200 for r in daily):
        raise ValueError(f"TEN_DAY_SMOKE_THRESHOLD_FAILED {coverage=} {legacy=}")
    data = {"task": TASK, "status": "PASS", "effective_denominator_rate": coverage,
            "legacy_effective_denominator_rate": legacy, "days": daily, "manifest_sha256": digest(manifest_path),
            "smoke_code_sha256": digest(Path(__file__)), "reference_sha256": reference_hashes(),
            "input_sha256": {key: value["sha256"] for key, value in manifest["files"].items()},
            "quote_decode_end": SMOKE_LAST, "physical_quote_bound_is": CUTOFF, **SAFETY}
    write_json(out / "SMOKE_RECEIPT.json", data)
    return data
