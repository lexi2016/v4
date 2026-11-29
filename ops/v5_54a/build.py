"""Build the V5-54A D27 isolation files through the bound V4 selector Reader."""

from argparse import ArgumentParser
from collections import Counter
from datetime import datetime, timedelta
import os
from pathlib import Path
import resource
import sys
from time import perf_counter

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "v5_54a"

from .contract import (
    BUILD, DATE, DRAFT, GENERATION, PROJECTION, PROJECTION_LIMIT, R02_ID, R02_SHA, SAFETY,
    decode, descriptor, encode, encode_parts, require, row_parts, sha256, validate,
)
from .projection import BASE_DATE, COLUMNS, EVENTS, STREAMS, WINDOW_COLUMNS, WINDOW_DATES, recall, window_row

EXT_SHA = "59d830815e8bcb48d22445a143844fc5a12116b60dba32d5b2ae14d3125d8be8"
EXT_ID = "13iXyht5FMi9nF5ASRw3LUxf-UkXQOLHz"
WATCH_SHA = "61e07b311bb3c44a4db0e18a1da19ff2d4aa488cccf81f60b334cf88654dca19"
WATCH_ID = "1N5yQvs1dOuHZuMc_DFhU-r8UrcV07xhe"
FORMAL_POINTERS = {
    "PV_EXT_R01/HOLD_R02/current_pv_extended_manifest.json":
        "1cce75c297200fecba9b6be92f7b45e5f82f56675bf1d7f7a279caf2a94aa47c",
    "PV_R01/current_manifest.json": "49e5b99fd22429ed912fbc97311722c145c374b1899eecc44010db4957323055",
}
DENOMINATORS = {
    "market_symbols": 5574, "r5_endpoints": 5569, "six_closes_complete": 5562,
    "observed_window_slots": 27855, "expected_window_slots": 27870, "missing_window_slots": 15,
}


def put_new(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)


def pin(path, digest, size=None):
    raw = path.read_bytes()
    require(sha256(raw) == digest and (size is None or len(raw) == size), f"INPUT_DRIFT:{path.name}")
    return decode(raw), descriptor(raw)


def rank_inputs(watch, refs, legacy, base_set):
    universe = watch["auditable_universe"]
    require(universe["columns"] == ["symbol", "gate", "channel_mask", "D1_hit_count"], "V5_50_COLUMNS")
    masks = {channel: 1 << index for index, channel in enumerate(universe["channel_mask_lsb_order"])}
    amounts = set(universe["amount_top200_ordered"])
    d1 = {code for code, gate, mask, hits in universe["rows"] if mask & masks["D1_name_code_alias"] and hits > 0}
    daily_b = {code for code, ref in refs.items() if any(ref.get(f"b{i}_raw") is True for i in (1, 2, 3))}
    require(daily_b == {code for code, _, mask, _ in universe["rows"] if mask & masks["B1_B2_B3"]}, "B123_DRIFT")
    pool = {code for code, ref in refs.items() if ref["in_display_pool_295"] is True}
    top = {code for code, ref in refs.items() if ref["top200_rank"] is not None}
    tiers = {item["symbol"]: key for key, items in watch["watchlist"].items() if key != "veto" for item in items}
    veto = {item["symbol"]: ["V5_50_VETO"] for item in watch["watchlist"]["veto"]}
    require(tuple(map(len, (amounts, d1, daily_b, pool, top, tiers, veto))) == (200, 39, 42, 295, 200, 32, 9),
            "OTHER_CHANNEL_DENOMINATOR")
    require(pool | legacy == base_set and len(legacy) == 13 and not pool & legacy, "BASE_ROSTER")
    channels = {
        "frozen_display295": pool, "watchlist_backflow13": legacy, "V5_50_accepted_tiers": set(tiers),
        "D1_verified_hits": d1, "V4_frozen_Top200": top, "turnover_Top200": amounts, "daily_original_B123": daily_b,
    }
    existing = set().union(*channels.values())
    require(existing <= refs.keys() and veto.keys() <= refs.keys(), "OTHER_CHANNEL_OUT_OF_SCOPE")
    return existing, {name: len(codes) for name, codes in channels.items()}, tiers, veto


def five_day(ctx, source, formula_gate, refs, calendar):
    days = calendar[-29:]
    require(days[-6:] == [BASE_DATE, *WINDOW_DATES] and len(days) == 29, "WINDOW_CALENDAR")
    # Read the frozen numeric readiness gates and original formula fields, keeping the projection narrow.
    frame = source.read_frame(ctx, [*source.PRICE, *WINDOW_COLUMNS],
                              [("ts_code", "in", sorted(refs)), ("trade_date", "in", days)])
    require(not frame.duplicated(["ts_code", "trade_date"]).any(), "DUPLICATE_READER_ROWS")
    require(set(frame.ts_code) == refs.keys(), "READER_SYMBOL_COVERAGE")
    window = frame.trade_date.astype(str).isin(WINDOW_DATES)
    require(all(frame.loc[window, key].isna().all() for key in WINDOW_COLUMNS[-3:]), "LIMIT_UP_SOURCE_DRIFT")
    rows = [window_row(code, list(t.itertuples(index=False)), days, source, formula_gate, refs[code])
            for code, t in frame.groupby("ts_code", sort=False)]
    missing = sum(row[1].bit_count() for row in rows)
    coverage = {
        "market_symbols": len(rows), "r5_endpoints": sum(row[3] is not None for row in rows),
        "six_closes_complete": sum(row[2] is True for row in rows),
        "observed_window_slots": 5 * len(rows) - missing, "expected_window_slots": 5 * len(rows),
        "missing_window_slots": missing,
    }
    require(coverage == DENOMINATORS, f"FROZEN_DENOMINATOR:{coverage}")
    return rows, coverage, len(frame)


def annotate(row, tier=None):
    missing = any(row["out_of_window_anchors"][name] is None for name in ("last_n_high", "last_n_low", "last_b1_or_key_k"))
    mode, anchor = ("OHLCV_ONLY", "ANCHOR_UNKNOWN") if missing else ("OHLCV_WITH_ANCHORS", "ANCHOR_KNOWN")
    attrs = {} if tier is None else {"channel_tier": tier}
    return {**row, "supply_mode": mode, "anchor_status": anchor, **attrs}


def history_rows(ctx, source, refs, codes, days, identity, tiers):
    if not codes:
        return [], 0
    schema = set(source.parquet.read_schema(ctx.panel).names)
    columns = [*source.PRICE, *source.FORM, *(key for key in source.SUSPENSION_COLS if key in schema)]
    frame = source.read_frame(ctx, columns, [("ts_code", "in", codes), ("trade_date", "<=", source.DAY)])
    require(set(frame.ts_code) == set(codes) and not frame.duplicated(["ts_code", "trade_date"]).any(),
            "ANCHOR_READER_COVERAGE")
    print(f"60-day and anchor source: {len(frame):,} rows across {len(codes)} symbols", flush=True)
    rows = []
    for code, group in frame.groupby("ts_code", sort=False):
        series = list(group.itertuples(index=False))
        row, _ = source.stock_record(code, series, days, refs[code], identity, False)
        by_day = {int(item.trade_date): (index, item) for index, item in enumerate(series, 1)}
        bars = []
        for bar in row["daily_bars"]:
            index, item = by_day.get(bar[0], (0, None))
            lines = [None, None]
            if index >= 114 and source.all_positive((item.zge_white_line, item.zge_yellow_line)):
                lines = [source.num(item.zge_white_line), source.num(item.zge_yellow_line)]
            bars.append([*bar, *lines])
        require(bars[-1][-2:] == [refs[code][key] for key in ("zge_white_line", "zge_yellow_line")],
                "SIGNAL_DAY_LINE_DRIFT")
        rows.append(annotate({**row, "daily_bars": bars}, tiers.get(code)))
    return rows, len(frame)


def run(baseline, watch_path, output):
    begin = perf_counter()
    sys.path.insert(0, str(baseline / "PV_EXT_R01" / "HOLD_R02"))
    import export_hold_patch as frozen_hold
    import build_pv_extended as source
    import build_market_r02 as market_source

    require(output.is_dir(), "MISSING_OUTPUT_DIRECTORY")
    require(not (output / DRAFT).exists() and not (output / PROJECTION).exists()
            and not list(output.glob("V5_54A_PV_EXT_20261127_PART*.json")), "OUTPUT_ALREADY_MATERIALIZED")
    before = frozen_hold.vendor_proof()
    formal = {path: pin(baseline / path, digest)[1] for path, digest in FORMAL_POINTERS.items()}
    put_new(output / "frozen_before.json", encode({"vendor": before, "formal_pointer_inputs": formal}))
    meta, refs = source.load_r02()
    require(meta["generation"] == GENERATION and meta["trade_date"] == DATE, "R02_IDENTITY")
    watch, watch_desc = pin(watch_path, WATCH_SHA, 101_474)
    official, ext_desc = pin(baseline / "PV_EXT_R01/HOLD_R02" / frozen_hold.BODY, EXT_SHA, 2_066_304)
    official_manifest, _ = pin(baseline / next(iter(FORMAL_POINTERS)), next(iter(FORMAL_POINTERS.values())))
    require(official_manifest["drive_id"] == EXT_ID and official_manifest["sha256"] == EXT_SHA, "FORMAL_EXT_BINDING")
    require(watch["generation"] == official["generation"] == GENERATION
            and watch["market_date_D"] == official["trade_date"] == DATE
            and watch["rule_hash"] == official["rule_hash"] == meta["rule_hash"]
            and watch["price_basis"] == official["price_basis"] == meta["price_basis"] == "QFQ_ASOF"
            and official["paired_feature_id"] == R02_ID and official["paired_feature_sha256"] == R02_SHA
            and official["source_binding"] == meta["source_binding"] and len(official["rows"]) == 308,
            "FROZEN_INPUT_RELATION")
    o_date = watch["watch_date"]
    cursor = watch["D1"]["T_latest_post_bjt"]
    require((o_date, cursor) == ("2026-11-30", "2026-11-29T21:13:49.608+08:00"), "D1_CURSOR_BINDING")
    legacy = source.read_watchlist(baseline / "PV_EXT_R01" / source.WATCHLIST_NAME,
                                   frozen_hold.WATCH_ID, frozen_hold.WATCH_SHA, refs)
    base = {row["symbol"] for row in official["rows"]}
    other, channel_counts, watch_tiers, veto = rank_inputs(watch, refs, legacy, base)
    root = Path(os.environ["V4_RESEARCH_PANEL_A_DATA_ROOT"])
    with source.request_binding(root):
        ctx = source.SourceContext(root, 20261127)
        require(ctx.generation == GENERATION and ctx.receipt_ref["sha256"] == meta["source_binding"]["selector_manifest_sha256"]
                and ctx.identity["input_sha256"] == meta["source_binding"]["input_sha256"], "READER_SOURCE_BINDING")
        product = Path(os.environ["V4_A_SHARE_DAILY_PRODUCT_ROOT"]) / "daily_products/a_share/index.json"
        score = decode(product.read_bytes())["score_action"][source.DAY]
        numeric = score["numeric_manifest"]
        require(score["source_generation"] == GENERATION
                and numeric["sha256"] == meta["source_binding"]["numeric_manifest_sha256"], "NUMERIC_MANIFEST_BINDING")
        pin(Path(numeric["path"]), numeric["sha256"])
        expected_basis = {"price_basis": "QFQ_ASOF", "volume_basis": "QFQ_EVENT_VOLUME",
                          "amount_basis": "RAW_TURNOVER", "asof_date": 20261127}
        require(ctx.footer["market_basis"]["A"] == expected_basis, "READER_PRICE_BASIS")
        _, pins = source.rule_pins(ctx)
        require(pins == meta["rule_hashes"] and pins["canonical"] == meta["rule_hash"], "READER_RULE_HASHES")
        calendars = [[str(d) for d in ctx.calendars[exchange] if d <= 20261127][-60:] for exchange in ("SH", "SZ", "BJ")]
        days = calendars[0]
        require(len(days) == 60 and all(days == calendar for calendar in calendars)
                and list(map(int, days)) == official["trade_days"], "SIXTY_DAY_CALENDAR")
        rows, denominator, projected_source = five_day(ctx, source, market_source.gate, refs, days)
        selected = recall(rows, refs, other, veto)
        net = {item[0] for item in selected["selected"]}
        print(f"5-day source: {projected_source:,} rows, {denominator}; recalled {len(net)} net, {len(other)} previously registered", flush=True)
        prior_pkg = base | watch_tiers.keys()
        tiers = watch_tiers | {code: tier for code, _, tier in selected["selected"]}
        new_codes = sorted((prior_pkg | net) - base)
        identity = dict(generation_id=GENERATION, input_sha256=meta["source_binding"]["input_sha256"],
                        rule_sha256=pins["n_rule"], helper_sha256=pins["n_helper"],
                        calendar_sha256=ctx.export_calendar_seed()["sha256"],
                        price_basis_sha256=ctx.snapshot_ref["sha256"], price_basis="QFQ_ASOF")
        new_rows, history_count = history_rows(ctx, source, refs, new_codes, days, identity, tiers)
        ctx.unchanged()
    reused = [annotate(row, tiers.get(row["symbol"])) for row in official["rows"]]
    require(base == {row["symbol"] for row in reused} and not net & other, "RECALL_OR_REUSE_DRIFT")
    final_vendor = frozen_hold.vendor_proof()
    require(before == final_vendor and all(pin(baseline / path, digest)[1] == formal[path]
               for path, digest in FORMAL_POINTERS.items()), "FINAL_SOURCE_DRIFT")
    input_binding = {
        "r02": {"drive_id": R02_ID, "sha256": R02_SHA, "bytes": source.R02_BYTES},
        "existing_60_day_r02": {"drive_id": EXT_ID, **ext_desc},
        "V5_50": {"drive_id": WATCH_ID, **watch_desc},
        "existing_backflow": {"drive_id": frozen_hold.WATCH_ID, "sha256": frozen_hold.WATCH_SHA},
        "formal_pointers": formal,
        "reader": meta["source_binding"],
        "rules_and_calendar": identity,
    }
    shared = {"version": BUILD, "D": DATE, "O": o_date, "T": cursor, "generation": GENERATION,
              "QFQ_ASOF": DATE, "rule_hash": meta["rule_hash"], "rule_hashes": pins,
              "input_binding": input_binding, "safety": SAFETY}
    part_contract = {key: official[key] for key in (
        "trade_days", "daily_bar_columns", "out_of_window_anchor_columns", "anchor_contract", "units",
        "formula_version", "canonical_formula_version", "historical_PIT", "price_basis", "volume_basis", "amount_basis",
    )}
    part_contract["line_series"] = {
        "existing_r02": official["line_series"],
        "new_symbols": "Exact frozen Reader values when the existing 114-bar and positive paired-line requirements are met",
    }
    shared_part = {**shared, "payload_contract": part_contract}
    part_rows, wait = row_parts([*reused, *new_rows], shared_part)
    parts, entries, mapping = encode_parts(part_rows, shared_part)
    available = set(mapping)
    deferred = set(selected["DEFERRED_CAPACITY"])
    registered = other | net | deferred
    unavailable = registered - available
    coverage = {
        "registered_pool": len(registered), "version_supply_pool": len(available), "pending_supply": len(unavailable),
        "other_channels_registered_unique": len(other), "other_channel_counts_overlapping": channel_counts,
        "five_day_net_added": len(net), "five_day_deferred_capacity": len(deferred),
        "existing_60_day_exact_reuse": len(reused), "new_60_day_rows": len(available - base),
        "anchor_unknown": sum(row["anchor_status"] == "ANCHOR_UNKNOWN" for group in part_rows for row in group),
        "history_slots": 60 * len(available), "strict_5day": denominator,
        "hard_veto_avoid": len(selected["hard_veto_avoid_list"]),
    }
    pending = [[code, "DEFERRED_CAPACITY" if code in deferred else
                "PART_CAPACITY" if code in wait else "OTHER_CHANNEL_RESEARCH_QUEUE"]
               for code in sorted(unavailable)]
    require(available <= registered and len(available) + len(unavailable) == len(registered), "SUPPLY_COVERAGE")
    light = {
        **shared, "schema": "v5.54a.five_day.v1", "coverage": coverage,
        "close_start": BASE_DATE, "window_dates": WINDOW_DATES, "r5_formula": "C(D)/C(20261120)-1",
        "columns": COLUMNS, "missing_slots_mask_order_lsb": WINDOW_DATES, "null_token": "UNKNOWN",
        "coverage_notes": "Missing source rows are UNKNOWN, never zero returns or suspensions. Event false requires valid false on all five days.",
        "recall_rules": {
            "round_robin": STREAMS, "original_event_fields": EVENTS,
            "sort": "Descending number of triggered original events, descending R5, descending max positive-day volume/amount ratios, respectively. Ties by symbol.",
            "thresholds": "Original events any proven true, R5>0, vol_ratio_60>1 with pct_chg>0, amount_ratio_20>1 with pct_chg>0",
            "filter": "SH/SZ; exclude risk names, verified hard veto, dual veto unknown and invalid A/D posture; deduplicate fixed other channels; D observe only",
            "completed_history_reuse": "NO_BOUND_COMPLETED_EVIDENCE",
        },
        "recall": selected, "pending_supply": pending, "rows": rows,
    }
    light_raw = encode(light)
    require(0 < len(light_raw) <= PROJECTION_LIMIT, f"FIVE_DAY_TOO_LARGE:{len(light_raw)}")
    manifest = {
        **shared_part, "schema": "v5.54a.isolated_manifest.v1", "part_count": len(entries), "parts": entries,
        "symbol_count": len(mapping), "symbol_to_part": mapping, "coverage": coverage,
        "five_day_file": {"path": PROJECTION, **descriptor(light_raw)}, "pending_supply": pending,
    }
    for name, raw in parts.items():
        put_new(output / name, raw)
    put_new(output / PROJECTION, light_raw)
    draft = encode(manifest)
    put_new(output / DRAFT, draft)
    review_clock = datetime.fromisoformat(cursor)
    request = {key: shared[key] for key in ("version", "D", "O", "T", "generation")}
    request["expires_at"] = review_clock + timedelta(hours=1)
    require(len(validate(output, sha256(draft), request, review_clock, preupload=True)) == len(mapping),
            "POSITIVE_CROSS_PART")
    evidence = {
        "status": "LOCAL_BUILD_PASS", "coverage": coverage, "parts": entries,
        "projection": {"path": PROJECTION, **descriptor(light_raw)},
        "draft": {"path": DRAFT, **descriptor(draft)},
        "reader_rows": {"five_day_warmup_projection": projected_source, "new_anchor_history": history_count},
        "wall_seconds": round(perf_counter() - begin, 3),
        "peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "vendor": final_vendor, "formal_pointer_inputs": formal, "input_binding": input_binding,
        "launchd_loaded_by_this_task": False, "PAR_uploads": 0, **SAFETY,
    }
    put_new(output / "local_build_evidence.json", encode(evidence))
    print(f"LOCAL_BUILD_PASS parts={len(parts)} symbols={len(mapping)} projection_bytes={len(light_raw)}", flush=True)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--watch", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.baseline.resolve(), args.watch.resolve(), args.output.resolve())
