"""Four-end frozen source adapter. Importing it does not open a market payload."""
from collections import Counter, defaultdict
import re

import pyarrow as pa
import pyarrow.parquet as pq

from pipeline import ANCHOR, sha, stable

POOL_SALT = "ACT098_V21_CTRL_V1|"
POOL_SCHEMA = "canonical_security_id/sorted_UTF8/LF_terminal"
AUTHORIZED = ("daily", "adj_factor", "suspend_d", "trade_cal")
COLUMNS = {"daily": ("open", "high", "low", "close", "vol"), "adj_factor": ("adj_factor",),
           "suspend_d": ("suspend_type",)}
FIRST = "2018-06-01"
LAST = "2023-12-29"


def require(ok, explanation):
    if not ok:
        raise ValueError(explanation)


def open_authorized(ingress, master, controller_receipt, gate):
    """Check the gate before reopening only the signed manifest members."""
    require(len(gate) == 6 and all(gate.get(f"C{i}", {}).get("status") == "PASS" for i in range(1, 7)),
            "C1–C6 passage required")
    root = master["unified_source"]
    calendar = tuple(root["calendar_common"])
    all_days = [day.replace("-", "") for day in calendar]
    require(len(calendar) == 1358 and len(set(calendar)) == len(calendar) and calendar == tuple(sorted(calendar))
            and calendar[0] == FIRST and calendar[-1] == LAST, "signed calendar interval/count")
    audit = {}
    payload = {}
    for endpoint in AUTHORIZED:
        verified, buffers = ingress.verify_endpoint(endpoint, ingress.ENDS[endpoint],
                                                      root["source_manifests"][endpoint], all_days)
        receipt = controller_receipt["verified"][endpoint]
        bounded_receipt = {k: receipt[k] for k in verified}
        if endpoint == "trade_cal":
            # Old ingress records a label while the controller adds a reason to the same label.
            require(str(bounded_receipt["calendar_member_semantic_decode"]).startswith("NOT_RUN"),
                    "calendar must remain opaque")
            bounded_receipt["calendar_member_semantic_decode"] = verified["calendar_member_semantic_decode"]
        require(verified == bounded_receipt, "source identity changed after controller byte acceptance")
        audit[endpoint] = verified
        payload[endpoint] = buffers
    return calendar, payload, audit


def fixed_pool(pool):
    ids = pool["allowed_security_ids"]
    normalized = [str(s).strip().upper() for s in ids]
    require(normalized == ids and all(re.fullmatch(r"[0-9]{6}\.(SH|SZ)", s) for s in ids), "noncanonical allowed ID")
    require(len(ids) == len(set(ids)) == pool["allowed_pool_count"] == 4000 and ANCHOR not in ids,
            "allowed-pool size, uniqueness or anchor mismatch")
    attested = pool["prohibited_sets_excluded_zero_disclosure"]
    require(attested["all_intersections_zero"] is True and all(r["intersection_count"] == 0 for r in attested["groups"])
            and attested["prohibited_lists_embedded"] is False, "custodian exclusion attestation")
    require(sha(canonical_identity_bytes(ids)) == pool["allowed_pool_sha256_sorted_LF_terminal"], "custodian listing SHA")
    return frozenset(ids)


def canonical_identity_bytes(ids):
    return ("".join(s + "\n" for s in sorted(ids))).encode()


def first_date_id_set(buffer):
    p = pq.ParquetFile(pa.BufferReader(buffer))
    require("ts_code" in p.schema_arrow.names, "frozen 2018-06-01 identity column missing")
    return set(p.read(columns=["ts_code"], use_threads=False)["ts_code"].to_pylist())


def select_once(payloads, allowed, out_dir):
    """Read eligibility identities only, persist the exact eligible pool before any price decode."""
    key = FIRST.replace("-", "")
    daily = first_date_id_set(payloads["daily"][key])
    halts = first_date_id_set(payloads["suspend_d"][key])
    eligible = sorted((daily | halts) & allowed)
    pool_bytes = canonical_identity_bytes(eligible)
    with (out_dir / "eligible_20180601_pool.txt").open("xb") as fp:
        fp.write(pool_bytes)
    pool_digest = sha(pool_bytes)
    ranked = sorted((sha((POOL_SALT + s).encode()), s) for s in eligible)
    chosen = [s for _, s in ranked[:25]] if len(eligible) >= 20 else []
    evidence = {
        "status": "POOL_FROZEN" if len(eligible) >= 20 else "POOL_INSUFFICIENT",
        "qualifying_date": FIRST, "qualifying_sources": ["daily.ts_code", "suspend_d.ts_code"],
        "eligible_20180601_pool_count": len(eligible), "pool_manifest_sha256": pool_digest,
        "serialization": POOL_SCHEMA, "daily_id_count": len(daily), "suspend_d_id_count": len(halts),
        "salt_with_separator": POOL_SALT, "selected": chosen, "selected_count": len(chosen),
        "ranking": [{"security": s, "sha256": h} for h, s in ranked[:len(chosen)]],
        "anchor": ANCHOR, "pool_redraws": 0,
    }
    with (out_dir / "pool_freeze.json").open("xb") as fp:
        fp.write(stable(evidence) + b"\n")
    require(evidence["status"] == "POOL_FROZEN", "POOL_INSUFFICIENT")
    return chosen, evidence


def projected_rows(buffer, endpoint, ymd, selected, counters):
    require("20180601" <= ymd <= "20231229", "non-admitted inner observation date")
    path_schema = pq.ParquetFile(pa.BufferReader(buffer))
    cols = ["ts_code", "trade_date", *COLUMNS[endpoint]]
    names = set(path_schema.schema_arrow.names)
    require(set(cols) <= names, "incomplete signed observation schema")
    if endpoint == "suspend_d" and "suspend_timing" in names:
        cols.append("suspend_timing")
    counters["signed_partition_physical_rows"][endpoint] += path_schema.metadata.num_rows
    table = pq.read_table(pa.BufferReader(buffer), columns=cols,
                          filters=[("ts_code", "in", selected)], use_threads=False)
    rows = table.to_pylist()
    mapped = defaultdict(list)
    for r in rows:
        require(r["ts_code"] in selected and str(r["trade_date"]) == ymd,
                "predicate or intra-member date contradicts frozen manifest")
        mapped[r["ts_code"]].append(r)
    counters["selected_application_rows"][endpoint] += len(rows)
    return mapped


def observations(parser, calendar, payload, ids, counters):
    require(len(ids) == len(set(ids)) and ANCHOR in ids and 21 <= len(ids) <= 26,
            "exact control + separated anchor identity required")
    selected = list(ids)
    bars = {s: [] for s in ids}
    for day in calendar:
        key = day.replace("-", "")
        daily, factors, state = (projected_rows(payload[ep].pop(key), ep, key, selected, counters)
                                 for ep in AUTHORIZED[:3])
        for s in ids:
            d, a = daily.get(s, []), factors.get(s, [])
            require(len(d) <= 1 and len(a) <= 1, "duplicate signed security/day occurrence")
            factor = a[0]["adj_factor"] if a else None
            b = parser.Bar.from_source(day, d[0] if d else None, factor, state.get(s, []))
            bars[s].append(b)
    require(all(not records for records in payload.values()), "residual authenticated payload")
    ledger = {s: dict(Counter(b.status for b in series)) for s, series in bars.items()}
    return bars, ledger
