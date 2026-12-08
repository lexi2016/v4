"""Frozen forward shadow snapshots and an immutable, sequenced daily ledger."""
from datetime import date, datetime, time
from math import isclose
from hashlib import sha256
import fcntl
import os
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

from evidence import canonical, digest, read
from signed_inputs import BASE_SHA, OPS, R09_SHA, pinned

ZONE = ZoneInfo("Asia/Shanghai")
ARM = "PQ_70_30__TAIL_OFF"
BASELINE = "V4_DUALCORE"
CONTROL = "G1_BALANCED__H10_BUF20"
WINDOW_START = date(2026, 12, 9)
GENESIS = "0" * 64
W2_POLICY = "8b7afc48237cdc8542870398a0cdb361a8f3fc22daebe0434ca8af98945cdc84"


def now():
    return datetime.now(ZONE)


def market_clock(session):
    return (datetime.combine(session, time(9, 15), ZONE), datetime.combine(session, time(9, 30), ZONE))


def clock_status(stamped, session, previous):
    auction, entry = market_clock(session)
    previous_close = datetime.combine(previous, time(15), ZONE)
    if stamped >= entry or stamped >= auction or stamped < previous_close:
        return "CLOCK_VIOLATION_INVALID"
    return "FROZEN_PROSPECTIVE"


def contract(lock, manifest, config):
    from pq_model import FAMILIES, GRID
    from path_features import MODEL_FEATURES
    from r07_account import GATES

    if (lock["selection"]["selected_arm"] != ARM or list(MODEL_FEATURES) != lock["features"]
            or len(MODEL_FEATURES) != 39 or GRID[ARM] != (.7, False)):
        raise ValueError("R09_FROZEN_POLICY_MISMATCH")
    heads = {key: lock["models"][key]["refit"] for key in FAMILIES}
    if any(v["features"] != lock["features"] or len(v["coefficient"]) != 39 for v in heads.values()):
        raise ValueError("R09_REFIT_DIMENSION_MISMATCH")
    source = pinned(config["incumbent"]["path"], config["incumbent"]["sha256"])
    if source["W2_policy_sha256"] != W2_POLICY:
        raise ValueError("DUALCORE_W2_POLICY_PIN_MISMATCH")
    calendar_path = OPS.parent / "contracts/market_calendar_2026.json"
    return {
        "task": "V4-W5-R01-PATCHES-SHADOW-RISKPLAN",
        "registered_at": now().isoformat(),
        "OWNER_AUTHORIZED_PROXY_RESEARCH": True, "pit_certified": False, "FIT": 0,
        "RESEARCH_ONLY": True, "orders_sent": False, "production_allowed": False, "buy_gate_updated": False,
        "HISTORICAL_2022_2026_STATUS": "REVEALED_DIAGNOSTIC",
        "historical_relabeling": "New metadata only; original R06–R09 strings and bytes are immutable.",
        "frozen": {
            "arm": ARM, "account": CONTROL, "weights": {"z_return": .7, "z_clean_top200": .3},
            "tail": "OFF", "features": lock["features"], "heads": heads,
            "refit_parameter_sha256": sha256(canonical(heads)).hexdigest(), "R09_lock_sha256": R09_SHA,
            "code_sha256": lock["code_sha256"], "upstream_sha256": lock["upstream_sha256"],
            "market_manifest_sha256": BASE_SHA, "anchor_generation": manifest["source_generation"],
            "signed_market_identity": "SH_SZ_FULL_A_SIGNED_20Y",
            "signed_market_files_sha256": {key: item["sha256"] for key, item in manifest["files"].items()},
            "G1_exposure_caps": GATES["G1_BALANCED"], "main_cost_bp": 60, "aux_cost_bp": 40,
            "W3_scope": "Append only date partitions from W3-P0; rebase pre-event slices by published scale bridge in memory.",
            "day0_W3_identity": config["continuations"][0]["sha256"],
            "V4_DUALCORE_W2_policy_sha256": W2_POLICY,
        },
        "clock": {
            "timezone": "Asia/Shanghai", "scheduled_entry_open": "09:30:00",
            "auction_start": "09:15:00", "clock_rule": "previous market close <= signal_frozen_at < auction start < scheduled_entry_open_at",
            "late_status": "CLOCK_VIOLATION_INVALID", "timestamp_origin": "local wall clock captured at final append; no supplied timestamp",
            "2026_calendar_sha256": digest(calendar_path),
            "after_2026": "The first evidence-backed, hash-pinned official 2027 calendar is registered as a metadata event in the same ledger before use. Its session list and raw SHA are immutable. Unknown dates block intake.",
        },
        "ledger": {
            "append_only": True, "relative_path": "shadow_ledger", "hash_chain": "SHA-256 of UTF-8 canonical JSON with prev_sha256",
            "epoch_start": WINDOW_START.isoformat(), "unique_original_row": "entry_day",
            "correction": "Append supersedes_record_id. A correction cannot confer a timely freeze or change original accepted signals.",
            "observation": "Opening outcomes are appended to their original record after data is available; no forward clock is inferred from historical bars.",
        },
        "sealed_evaluation": {
            "start_entry_session": WINDOW_START.isoformat(), "count_consecutive_market_sessions": 60,
            "incomplete": "Record invalid/missing days and fail window integrity. Do not extend or choose a different start.",
            "buffer_support": "Collect ten same-clock buffer-support sessions after the last entry. No new positions are admitted during these sessions. Missing support is stated and blocks complete evaluation.",
            "reveal": "Once the last cohort reaches scheduled H10 next-open exit, both costs are evaluated once. Record unresolved delayed or buffer exits at boundary and track their closure separately.",
            "account": "Each arm and cost begins with normalized NAV=1 and no positions; compare on one common calendar and one strict quote tape.",
            "legs": [ARM, BASELINE], "B1_horizon": 10, "PFT_horizon": 5,
            "metrics": ["selection_pools", "strict_open_accept_and_reject_by_reason", "avg_invested", "ann_vol",
                        "corr_vs_dualcore", "same_capital_daily_spread", "top200_observable", "top200_hit_rate", "top200_lift"],
            "top200": "R09 strict H2: rank observable next-open to second-close returns in signed common pool; pool-rate-weighted lift denominator. Unknown and non-observable are reported.",
            "same_capital_daily_spread": "Paired raw daily net return PQ minus Dualcore at the same cost. NAV series have common starting capital.",
            "clock_exclusions": "No historical/rejected/late row contributes. Append-only corrections never change accepted original candidate sets.",
            "parameter_changes_within_window": False,
        },
    }


def inspect_chain(directory):
    rows = []
    for i, path in enumerate(sorted(Path(directory).glob("*.json")), 1):
        row = read(path)
        rid = row["record_id"]
        block = {k: v for k, v in row.items() if k != "record_id"}
        if (path.name != f"{i:08d}_{rid}.json" or row["sequence"] != i
                or row["prev_sha256"] != (rows[-1]["record_id"] if rows else GENESIS)
                or sha256(canonical(block)).hexdigest() != rid):
            raise ValueError("SHADOW_CHAIN_INVALID")
        rows.append(row)
    return rows


def append(directory, record, *, snapshot_session=None, previous_session=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".append.lock").open("ab") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        rows = inspect_chain(directory)
        ids = {row["record_id"]: row for row in rows}
        ref, kind = record.get("supersedes_record_id"), record["kind"]
        same_day = [row for row in rows if row["entry_day"] == record["entry_day"]]
        if kind == "CALENDAR_REGISTRATION":
            existing = next((row for row in rows if row["kind"] == kind), None)
            if existing:
                if any(existing.get(key) != value for key, value in record.items()):
                    raise ValueError("OFFICIAL_CALENDAR_EXTENSION_DRIFT")
                return {"status": "NOOP_CALENDAR_ALREADY_REGISTERED"}
        if kind == "SNAPSHOT" and any(row["kind"] == "SNAPSHOT" for row in same_day):
            return {"status": "NOOP_ALREADY_RECORDED", "entry_day": record["entry_day"]}
        if kind == "CORRECTION" and (ref not in ids or ids[ref]["entry_day"] != record["entry_day"]):
            raise ValueError("INVALID_CORRECTION_REFERENCE")
        if kind == "OBSERVATION" and (record["frozen_record_id"] not in ids
                or ids[record["frozen_record_id"]]["status"] != "FROZEN_PROSPECTIVE"
                or ids[record["frozen_record_id"]]["entry_day"] != record["entry_day"]):
            raise ValueError("OBSERVATION_REQUIRES_VALID_FREEZE")
        if kind == "OBSERVATION" and any(row["kind"] == kind for row in same_day):
            return {"status": "NOOP_ALREADY_OBSERVED", "entry_day": record["entry_day"]}
        if kind not in ("SNAPSHOT", "CORRECTION", "OBSERVATION", "CALENDAR_REGISTRATION"):
            raise ValueError("UNSUPPORTED_LEDGER_EVENT")
        stamped = now()
        row = dict(record, recorded_at=stamped.isoformat(), sequence=len(rows)+1,
                   prev_sha256=rows[-1]["record_id"] if rows else GENESIS)
        if kind == "SNAPSHOT":
            row["status"] = clock_status(stamped, snapshot_session, previous_session)
            if row["status"] == "FROZEN_PROSPECTIVE" and set(row["legs"] or {}) != {ARM, BASELINE}:
                raise ValueError("TIMELY_FREEZE_WITHOUT_BOTH_LEGS")
            row["scheduled_entry_open_at"] = market_clock(snapshot_session)[1].isoformat()
            row["signal_frozen_at"] = stamped.isoformat() if row["status"] == "FROZEN_PROSPECTIVE" else None
            if row["status"] != "FROZEN_PROSPECTIVE":
                row["attempted_at"] = stamped.isoformat()
                row["legs"] = None
        if kind == "CORRECTION":
            if set(record) != {"kind", "entry_day", "supersedes_record_id", "note"}:
                raise ValueError("CORRECTION_IS_ANNOTATION_ONLY")
            row["status"] = "CORRECTION_ANNOTATION_ONLY"
        rid = sha256(canonical(row)).hexdigest()
        row["record_id"] = rid
        target = directory / f"{row['sequence']:08d}_{rid}.json"
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=directory, suffix=".pending", delete=False) as output:
                temp = Path(output.name)
                output.write(canonical(row) + b"\n")
                output.flush()
                os.fsync(output.fileno())
            os.link(temp, target)
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return row


def scored_legs(stage, frozen, artifact, date_d):
    from path_features import extend_design
    from pq_model import FAMILIES, daily_orders
    from whitebox_account import TIERS
    from whitebox_features import make_features
    from whitebox_model import make_design

    d = len(stage.tape.days) - 1
    heads = [frozen["heads"][key] for key in FAMILIES]
    baseline = pinned(artifact["path"], artifact["sha256"])
    if (baseline["arm"] != BASELINE or baseline["signal_date"] != date_d
            or baseline["planned_trade_date"] <= date_d
            or baseline["W2_policy_sha256"] != frozen["V4_DUALCORE_W2_policy_sha256"]
            or baseline["market_regime"] != stage.raw_regimes[d]
            or baseline["FIT"] != 0 or baseline["orders_sent"] is not False):
        raise ValueError("DUALCORE_AUTHORITY_OR_POLICY_MISMATCH")
    legs = baseline["legs"]
    if set(legs) != {"B1", "PFT"} or any(len(set(x["candidate_codes"])) != len(x["candidate_codes"])
                                       or len(x["candidate_codes"]) > 5
                                       or not set(x["candidate_codes"]).issubset(set(stage.tape.codes))
                                       for x in legs.values()):
        raise ValueError("DUALCORE_CANDIDATE_IDENTITY")
    pft_active = stage.raw_regimes[d] == "R1"
    expected = {"B1": (10, TIERS[stage.confirmed[d]-1] * (.5 if pft_active else 1.) / 50),
                "PFT": (5, .5 / 25 if pft_active else 0.)}
    for name, (horizon, budget) in expected.items():
        leg = legs[name]
        if (leg["holding_sessions"] != horizon or
                (leg["candidate_codes"] and (budget <= 0. or not isclose(
                    leg["target_weight_per_ticket"], budget, abs_tol=1e-10, rel_tol=0.)))):
            raise ValueError(f"DUALCORE_FROZEN_BUDGET_MISMATCH {name}")
    design = extend_design(stage, make_design(stage, make_features(stage)))
    ranks, latest = daily_orders(stage, design, d, d+1, heads, ARM, capture_latest=True)
    if not latest:
        raise ValueError("PQ_EMPTY_SCORED_POOL")
    pq_top, pq_buffer = ranks[0]
    codes = stage.tape.codes
    return {ARM: {"candidate_codes": [str(codes[i]) for i in pq_top],
                  "buffer_top20pct_codes": [str(codes[i]) for i in sorted(pq_buffer)],
                  "scored_pool": latest[0]["scored_pool"]},
            BASELINE: {name: {key: item[key] for key in ("candidate_codes", "holding_sessions",
                                                       "target_weight_per_ticket")}
                       for name, item in legs.items()}}, latest
