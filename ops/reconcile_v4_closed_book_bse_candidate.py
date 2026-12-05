"""Reconcile BSE security identities in an already bounded V4 raw candidate."""

from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import shutil

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

if __package__:
    from .export_v4_closed_book_raw_candidate import BSE_OPEN, END, SCHEMA, date_from_int, evidence, json_ref, sha
else:
    from export_v4_closed_book_raw_candidate import BSE_OPEN, END, SCHEMA, date_from_int, evidence, json_ref, sha


BAR = ["open", "high", "low", "close", "amount_raw", "volume_raw"]
FIRST_INITIAL_920 = date(2024, 4, 22)
CODE = re.compile(r"[0-9]{6}\.BJ")


def date_mapping(mapping, initial_documents):
    if (mapping["schema"] != "v4_closed_book_bse_code_mapping_evidence_v1" or
            date.fromisoformat(mapping["stock_code_change_effective"]) <= date_from_int(END)):
        raise ValueError("BSE_CODE_CHANGE_INSIDE_EXPORT_WINDOW")
    lookup = {}
    for row in mapping["rows"]:
        old, new = row["old_code"], row["new_code"]
        if (not CODE.fullmatch(old) or not CODE.fullmatch(new) or
                old.startswith("920") or not new.startswith("920") or old in lookup or new in lookup):
            raise ValueError("BSE_ALIAS_NOT_BIJECTIVE")
        listed = max(date_from_int(BSE_OPEN), date.fromisoformat(row["listed_date_as_published"]))
        lookup[old] = lookup[new] = (old, listed)
    for document in initial_documents:
        if document["schema"] != "v4_closed_book_official_bse_initial_listings_v1":
            raise ValueError("UNKNOWN_BSE_INITIAL_LISTING_EVIDENCE")
        for record in document["entries"]:
            code = record["code"]
            listed = date.fromisoformat(record["listed_date"])
            if (not CODE.fullmatch(code) or not code.startswith("920") or listed < FIRST_INITIAL_920 or
                    code in lookup or not record["url"].startswith("https://www.bse.cn/")):
                raise ValueError("BSE_INITIAL_LISTING_EVIDENCE_CONFLICT")
            lookup[code] = (code, listed)
    return lookup


def reconcile_bse(table, mapping):
    frame = table.to_pandas()
    frame["source_code"] = frame.security_code
    lookup = frame.source_code.map(mapping)
    counts = {
        "input_rows": len(frame), "input_source_codes": int(frame.source_code.nunique()),
        "unknown_source_identity_by_code": frame.loc[lookup.isna(), "source_code"].value_counts().to_dict(),
    }
    frame = frame.loc[lookup.notna()].copy()
    frame["security_code"] = lookup.loc[frame.index].map(lambda pair: pair[0])
    before_listed = frame.trade_date.lt(lookup.loc[frame.index].map(lambda pair: pair[1]))
    counts["before_official_listing_by_code"] = frame.loc[before_listed, "source_code"].value_counts().to_dict()
    frame = frame.loc[~before_listed].copy()
    frame["historical_code_source"] = frame.security_code != frame.source_code
    counts["rekeyed_source_rows"] = int(frame.historical_code_source.sum())
    counts["source_coverage_after_listing"] = {
        source: {"historical_code": str(group.security_code.iloc[0]), "rows": len(group),
                 "start": group.trade_date.min().isoformat(), "end": group.trade_date.max().isoformat()}
        for source, group in frame.groupby("source_code", sort=True)
    }

    keys = ["security_code", "trade_date"]
    overlapping = frame.duplicated(keys, keep=False)
    conflicts, conflict_indices = [], []
    exact_duplicates = 0
    for (code, day), group in frame.loc[overlapping].groupby(keys, sort=True):
        if len(group[BAR].drop_duplicates()) == 1:
            exact_duplicates += len(group) - 1
        else:
            conflicts.append({"historical_code": code, "trade_date": day.isoformat(),
                              "source_bars": group[["source_code", *BAR]].to_dict("records")})
            conflict_indices.extend(group.index)
    canonical = (frame.drop(index=conflict_indices)
                 .sort_values([*keys, "historical_code_source"], kind="stable")
                 .drop_duplicates(keys))
    counts.update({
        "identical_alias_rows_removed": exact_duplicates,
        "price_conflict_keys": len(conflicts), "price_conflict_source_rows": len(conflict_indices),
        "rows": len(canonical), "historical_codes": int(canonical.security_code.nunique()),
    })
    if sum((counts["rows"], exact_duplicates, len(conflict_indices),
            sum(counts["unknown_source_identity_by_code"].values()),
            sum(counts["before_official_listing_by_code"].values()))) != len(table):
        raise ValueError("BSE_RECONCILIATION_CONSERVATION_FAILURE")
    return pa.Table.from_pandas(canonical[SCHEMA.names], schema=SCHEMA, preserve_index=False), counts, conflicts


def fingerprint(digest, table):
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, SCHEMA) as writer:
        writer.write_table(table.combine_chunks())
    digest.update(sink.getvalue())


def rewrite(raw: Path, output: Path, mapping):
    old = pq.ParquetFile(raw)
    if old.schema_arrow != SCHEMA:
        raise ValueError("UNEXPECTED_PRIOR_RAW_SCHEMA")
    bse_parts = []
    unaffected_groups = 0
    unaffected_rows = 0
    old_digest = hashlib.sha256()
    with pq.ParquetWriter(output, SCHEMA, compression="zstd") as writer:
        for index in range(old.num_row_groups):
            group = old.read_row_group(index)
            is_bse = pc.equal(group["exchange"], "BJ")
            sh_sz = group.filter(pc.invert(is_bse))
            if sh_sz.num_rows:
                fingerprint(old_digest, sh_sz)
                writer.write_table(sh_sz)
                unaffected_groups += 1
                unaffected_rows += sh_sz.num_rows
            bse_parts.append(group.filter(is_bse))
        bse, reconciliation, conflicts = reconcile_bse(pa.concat_tables(bse_parts), mapping)
        writer.write_table(bse)
    old.close()

    new_digest = hashlib.sha256()
    with pq.ParquetFile(output) as written:
        if written.metadata.num_rows != unaffected_rows + bse.num_rows:
            raise ValueError("ROW_COUNT_MISMATCH_AFTER_BSE_RECONCILIATION")
        for index in range(unaffected_groups):
            fingerprint(new_digest, written.read_row_group(index))
    if old_digest.digest() != new_digest.digest():
        raise ValueError("SH_SZ_ROWS_CHANGED_DURING_BSE_RECONCILIATION")
    reconciliation["sh_sz_reused_rows"] = unaffected_rows
    reconciliation["sh_sz_arrow_ipc_sha256"] = old_digest.hexdigest()
    return bse, reconciliation, conflicts


def update_calendar(prior, output, bse):
    calendar = pq.read_table(prior)
    bse_days = set(bse["trade_date"].to_pylist())
    days = calendar["trade_date"].to_pylist()
    if bse_days.difference(days):
        raise ValueError("BSE_DATE_OUTSIDE_EXPORTED_CALENDAR")
    observed = pa.array([day in bse_days for day in days])
    index = calendar.schema.get_field_index("observed_bj_bar")
    if observed.equals(calendar["observed_bj_bar"].combine_chunks()):
        shutil.copyfile(prior, output)
    else:
        pq.write_table(calendar.set_column(index, "observed_bj_bar", observed), output, compression="zstd")
    missing = [day.isoformat() for day in days if date_from_int(BSE_OPEN) <= day and day not in bse_days]
    return len(bse_days), missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("prior-manifest", "mapping", "bse-calendar", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    for key in ("prior-manifest-sha256", "mapping-sha256", "bse-calendar-sha256",
                "run-id", "code-commit", "prior-export-commit"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--initial-evidence", action="append", nargs=2, metavar=("PATH", "SHA256"), required=True)
    args = parser.parse_args()

    manifest, prior_manifest = json_ref({"path": args.prior_manifest, "sha256": args.prior_manifest_sha256})
    if (manifest["schema"] != "v4.closed_book_candidate.v1" or
            manifest["status"] != "HOLD_NOT_ISSUED" or manifest["canary"] or "bse_reconciliation" in manifest):
        raise ValueError("UNEXPECTED_PRIOR_CANDIDATE")
    mapping, mapping_ref = json_ref({"path": args.mapping, "sha256": args.mapping_sha256})
    bse_calendar, bse_calendar_ref = json_ref({"path": args.bse_calendar, "sha256": args.bse_calendar_sha256})
    documents = [json_ref({"path": path, "sha256": pin}) for path, pin in args.initial_evidence]
    lookup = date_mapping(mapping, [document for document, _ in documents])
    prior = args.prior_manifest.parent
    files = manifest["files"]
    raw = prior / "raw_daily.parquet"
    calendar = prior / "trading_calendar.parquet"
    prior_payloads = [evidence(raw, files["raw_prices"]["sha256"]), evidence(calendar, files["calendar"]["sha256"])]

    args.output.mkdir()
    new_raw = args.output / raw.name
    new_calendar = args.output / calendar.name
    bse, summary, conflicts = rewrite(raw, new_raw, lookup)
    evidence_path = args.output / "bse_reconciliation.json"
    reconciliation = {
        "basis": ("Use the historically effective code before the official switch. "
                  "Exact alias duplicates use the then-effective code's source row when available. "
                  "Conflicting source bars are preserved here and omitted from the raw candidate."),
        "use_for_daily_eligibility": False,
        "official_mapping": mapping_ref, "initial_listing_evidence": [ref for _, ref in documents],
        "summary": summary, "conflicts": conflicts,
    }
    evidence_path.write_text(json.dumps(reconciliation, indent=2, sort_keys=True) + "\n")
    observed_days, missing = update_calendar(calendar, new_calendar, bse)
    official_bse = {date.fromisoformat(day) for day in bse_calendar["sessions"]}
    observed_bse = {day for day in bse["trade_date"].to_pylist() if date(2022, 1, 1) <= day}
    if (bse_calendar["schema"] != "v4_closed_book_bse_calendar_evidence_v1" or
            len(official_bse) != bse_calendar["session_count"]):
        raise ValueError("UNEXPECTED_BSE_CALENDAR_EVIDENCE")
    manifest["calendar_basis"]["BJ"] = {
        "official_2022_2024": bse_calendar_ref, "official_session_count": len(official_bse),
        "official_difference_days": sorted(day.isoformat() for day in official_bse ^ observed_bse),
        "2021": "Opening day official, remainder observed on the SSE session axis",
    }
    manifest["run_id"] = args.run_id
    manifest["prior_candidate"] = {
        "manifest": prior_manifest, "payloads": prior_payloads, "export_commit": args.prior_export_commit,
    }
    manifest["reconciliation_code"] = {"commit": args.code_commit, "sha256": sha(Path(__file__))}
    manifest["identity_basis"] = (
        "Source codes with SHA-bound BSE official historical aliases and listing dates. "
        "Complete daily identity and eligibility across all exchanges remain uncertified."
    )
    manifest["bse_reconciliation"] = {**evidence(evidence_path), "path": evidence_path.name}
    manifest["summary"]["rows_by_exchange"]["BJ"] = bse.num_rows
    manifest["summary"]["codes_by_exchange"]["BJ"] = summary["historical_codes"]
    manifest["summary"]["calendar_days_by_exchange"]["BJ"] = observed_days
    manifest["summary"]["missing_observed_sessions"]["BJ"] = missing
    for role, path in (("raw_prices", new_raw), ("calendar", new_calendar)):
        files[role] = {**files[role], **evidence(path), "path": path.name}
    files["raw_prices"]["rows"] = sum(manifest["summary"]["rows_by_exchange"].values())
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
