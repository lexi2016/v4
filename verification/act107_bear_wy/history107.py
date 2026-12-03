"""Prove exact keyed historical F1-F4 membership without reopening legacy native prices."""
from collections import defaultdict

from scope107 import native, pinned_json, source_paths

FAMILIES = ("F1", "F2", "F3", "F4")


def labels(calendar):
    reports = {name: pinned_json(*items) for name, items in source_paths().items()}
    r99, r101, r102, r103, r104 = reports.values()
    same_dates = r99["dates"] == r101["dates"] == r102["trade_dates"] == calendar
    native.require(same_dates, "frozen F1–F4 calendar differs from ACT106")
    a = r102["event_audit"]
    proofs = r104["family_D_definition_identity"]
    native.require(a["source_date_index"] == "zero-based in trade_dates"
                   and a["columns"][:2] == ["D_index", "ticker_index"]
                   and a["family_columns"][:2] == ["event_idx", "original_rank"],
                   "ACT102 event encoding differs")
    keys, result = {}, {}
    for fam in FAMILIES[:3]:
        rank_rows = []
        for event_idx, rank, *_ in a["occurrence"][fam]:
            d, tick = a["events"][event_idx][:2]
            code = a["tickers"][tick]
            native.require(0 <= d < len(calendar) and native.NATIVE_ID.fullmatch(code), "invalid legacy key")
            rank_rows.append((d, rank, code))
        native.require(rank_rows == sorted(rank_rows) and
                       all(rank == (rank_rows[i-1][1]+1 if i and rank_rows[i-1][0] == d else 1)
                           for i, (d, rank, _) in enumerate(rank_rows)), f"{fam} historical rank identity")
        signed = r102["pool_identity_proof"][fam]
        raw_hash = signed["raw_D_sha256"]
        n = len(rank_rows)
        native.require(n == signed["raw_D_count"] == proofs[fam]["raw_D_count"] and
                       raw_hash == proofs[fam]["raw_D_sha256"] and proofs[fam]["ACT102_exact"],
                       f"{fam} signed count or raw digest mismatch")
        if fam in ("F1", "F2"):
            m = r103["candidate_audit"]
            q = r103["G1_identity"]["raw_flag_coverage"][fam]
            native.require(m["columns"][:3] == ["D_index", "original_rank", "ticker"]
                           and [tuple(row[:3]) for row in m["rows"][fam]] == rank_rows
                           and n == q["original_count"] and raw_hash == q["raw_D_sha256"]
                           and proofs[fam]["ACT103_exact"] and proofs[fam]["ACT099_exact"],
                           f"{fam} ACT103 full ordered cross-check failed")
            match = "ACT103 raw ordered keys match ACT102 exactly; ACT104R1 binds to ACT099"
        else:
            native.require(raw_hash == r99["H1"]["F3_fixed_horizon_controls_pool_sha256"]
                           == r101["qa"]["F3_pool_sha256"]
                           and n == r99["H1"]["F3_eligible_triggers"]
                           and signed["ACT099_100_101_exact"] and proofs[fam]["ACT099_100_101_exact"],
                           "F3 ACT099/ACT101 source binding failed")
            match = "ACT102 full ranked pool, bound to identical ACT099/ACT101 raw digest"
        keys[fam] = {(d, code) for d, _, code in rank_rows}
        native.require(len(keys[fam]) == n, f"{fam} duplicate signal keys")
        result[fam] = dict(raw_candidates=n, raw_pool_sha256=raw_hash, source=match)

    f4_count = r99["H1"]["F4_eligible_extreme_FB_triggers"]
    f4_hash = r99["H1"]["F4_fixed_horizon_controls_pool_sha256"]
    native.require(f4_count == proofs["F4"]["raw_D_count"] and f4_hash == proofs["F4"]["raw_D_sha256"]
                   and proofs["F4"]["ACT099_exact"], "F4 ACT099/ACT104R1 source binding failed")
    date_idx = {d: i for i, d in enumerate(calendar)}
    complete = {}
    for fee in ("20", "40"):
        for arm in ("F4-COLD-FB-T2", "F4-COLD-FB-T5"):
            book = r99["account_traces"][fee][arm]
            native.require(book["approval_columns"] == ["decision_D", "cap", "held_after_close",
                                                         "ordered_code_and_mask", "candidate_n"]
                           and book["terminal_D_censored_candidates"] == 0
                           and not any(book["rejected"].values()), "incomplete F4 approval log")
            rec = [(date_idx[day], code) for day, _, _, picked, count in book["approvals"]
                   for code, mask in picked]
            days = [r[0] for r in book["approvals"]]
            native.require(days == sorted(set(days)) and len(rec) == len(set(rec)) == f4_count
                           and all(len(row[3]) == row[4] for row in book["approvals"])
                           and all(mask == 1 and native.NATIVE_ID.fullmatch(code)
                                   for row in book["approvals"] for code, mask in row[3]),
                           "F4 approval keys do not cover all raw candidates")
            complete[f"{fee}:{arm}"] = rec
    full = next(iter(complete.values()))
    native.require(all(rec == full for rec in complete.values()), "F4 exact four approval key lists differ")
    keys["F4"] = set(full)
    result["F4"] = dict(raw_candidates=f4_count, raw_pool_sha256=f4_hash, complete_traces=list(complete),
                        source="all ACT099 candidates approved per D in all four signed traces; no rejects or censoring")
    lookup = defaultdict(list)
    for i, fam in enumerate(FAMILIES):
        for d, code in keys[fam]:
            lookup[code].append((d, i))
        result[fam]["keyed_date_code_sha256"] = native.digest(native.json_bytes(sorted(keys[fam])))
    return lookup, dict(status="CONFIRMED", source_pins={k: sha for k, (_, sha) in source_paths().items()},
                        family=result, keyed_symbols=len(lookup),
                        scope="actual frozen historical membership, including additions outside the legacy source only if keyed")


def fail_closed_labels(calendar):
    try:
        return labels(calendar)
    except (ValueError, OSError, KeyError, IndexError, TypeError) as exc:
        return {}, dict(status="CANNOT_CONFIRM", reason=f"{type(exc).__name__}: {exc}")
