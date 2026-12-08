"""Verify historical provenance without changing any historical asset."""
import base64
from collections import Counter
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re


def digest(path):
    with Path(path).open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(Path(path).read_bytes())


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def write(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n")


def pinned(path, expected):
    actual = digest(path)
    if expected != actual:
        raise ValueError(f"SHA256_MISMATCH {Path(path).name}")
    return read(path)


ASSETS = {
    "R06_CONTRAST": ("is/W4_R06_STAGE1_LOCK.json", "control/is.bound.sandbox.sb",
                     "control/oos.sandbox.sb", "is/IS_SANDBOX_WITNESS_EXECUTION.json",
                     "is/SMOKE_RUN.log", "is/FULL_IS_RUN.log", "oos/ONE_PASS_OOS.log",
                     "oos/STAGE_RECEIPT.json", "oos/OOS_LAUNCH_CONTROL.log"),
    "R06": ("is/W4_R06_STAGE1_LOCK.json", "control/is.bound.sandbox.sb",
            "control/oos.sandbox.sb", "is/IS_SANDBOX_WITNESS_EXECUTION.json",
            "is/FIT_PROGRESS.jsonl", "is/SMOKE_RUN.log", "is/FULL_IS_RUN.log",
            "oos/ONE_PASS_OOS.log", "oos/STAGE_RECEIPT.json", "oos/OOS_LAUNCH_CONTROL.log"),
    "R07": ("is/W4_R07_STAGE1_LOCK.json", "control/is.bound.sandbox.sb", "control/oos.sandbox.sb",
            "is/IS_SANDBOX_WITNESS_EXECUTION.json", "is/SMOKE_RUN.log", "is/FULL_IS_RUN.log",
            "oos/ONE_PASS_OOS.log", "oos/ONE_PASS_OOS_CONTINUED.log", "oos/OOS_CONTINUATION_USED.json",
            "oos/OOS_CONTINUATION_CONTROL.log", "oos/OOS_CUSTODY_AUTHORIZATION.json",
            "oos/OOS_ANALYSIS_ATTEMPT_USED.json", "oos/OOS_SOURCE_BINDING_ATTEMPT.json",
            "oos/OOS_PAYLOAD_EXECUTION_STARTED.json", "oos/OOS_PHASE_ROLE_VIEW.json", "oos/OOS_LAUNCH_CONTROL.log",
            "oos/STAGE_RECEIPT.json", "control/OOS_PREPAYLOAD_CONTINUATION_REVIEW.json",
            "control/OOS_PREPAYLOAD_CONTINUATION_PREFLIGHT.json", "control/PRE_OOS_REVIEW_RECEIPT.json"),
    "R08_REJECTED": ("is/W4_R08_STAGE1_LOCK.json", "is.sb", "IS_PROFILE_PRE_SMOKE_FIX.sb",
                     "IS_PROFILE_SMOKE_ATTEMPT_2.sb", "FULL_IS.log", "SMOKE.log", "SMOKE_ATTEMPT_1.log",
                     "SMOKE_ATTEMPT_2.log", "is/FIT_JOURNAL.jsonl", "is/UNIT_TESTS_AND_SMOKE_RECEIPT.json"),
    "R08": ("is/W4_R08_STAGE1_LOCK.json", "is.sb", "oos.sb", "FULL_IS.log", "SMOKE.log", "ONE_PASS_OOS.log",
            "is/FIT_JOURNAL.jsonl", "is/UNIT_TESTS_AND_SMOKE_RECEIPT.json", "PRE_OOS_REVIEW_RECEIPT.json",
            "REJECTED_IS_RECEIPT.json", "oos/OOS_ATTEMPT_USED.json", "oos/OOS_INPUTS.json",
            "oos/OOS_RECEIPT.json"),
    "R09": ("is/W4_R09_STAGE1_LOCK.json", "is.sb", "oos.sb", "FULL_IS.log", "SMOKE.log", "ONE_PASS_OOS.log",
            "is/FIT_JOURNAL.jsonl", "is/R09_PRE_FIT_CONTRACT.json", "is/UNIT_TESTS_AND_SMOKE_RECEIPT.json",
            "PRE_FIT_REVIEW.json", "PRE_OOS_REVIEW_RECEIPT.json", "oos/OOS_ATTEMPT_USED.json",
            "oos/OOS_PAYLOAD_STARTED.json", "oos/OOS_INPUTS.json", "oos/OOS_RECEIPT.json"),
}


def fits(path, historical_round):
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    old = historical_round == "R06"
    key = "trial_id" if old else "tag"
    started = "FIT_SOLVER_ENTERED" if old else "FIT_STARTED"
    finished = "FIT_FINISHED"
    found = [row for row in rows if row["event"] in (started, finished)]
    start_ids, end_ids = [Counter(row[key] for row in found if row["event"] == event)
                          for event in (started, finished)]
    if start_ids != end_ids or max(start_ids.values(), default=0) != 1:
        raise ValueError(f"HISTORICAL_FIT_PAIRING_FAILED {historical_round}")
    return {"count": len(start_ids), "solver_calls": found, "source_sha256": digest(path)}


def comparisons(round_key, root):
    sources = {}
    for name in ASSETS[round_key]:
        path = root / name
        if path.is_file():
            sources[name] = path
    if round_key == "R06":
        sources.update({str(p.relative_to(root)): p for p in sorted((root / "is").glob("*FIT_CHECKPOINT.json"))})
    if round_key == "R08_REJECTED":
        sources.update({str(p.relative_to(root)): p for p in sorted((root / "frozen_rejected_source").rglob("*.py"))})
    return sources


def appendix(roots):
    entries, journals = [], {}
    for key, assets in ASSETS.items():
        directory = Path(roots[key])
        source = comparisons(key, directory)
        for name in [*assets, *sorted(source.keys() - set(assets))]:
            if name not in source:
                entries.append({"run": key, "name": name, "status": "UNVERIFIED_MISSING",
                                "reason": "Named original is absent at the run custody path",
                                "source": str(directory / name)})
                continue
            raw = source[name].read_bytes()
            sha = sha256(raw).hexdigest()
            if digest(source[name]) != sha:
                raise ValueError(f"APPENDIX_CONCURRENT_SOURCE_DRIFT {key} {name}")
            entries.append({"run": key, "name": name, "status": "VERIFIED_LOCAL_SHA256",
                            "source": str(source[name]), "bytes": len(raw), "sha256": sha,
                            "mtime_ns": source[name].stat().st_mtime_ns,
                            "original_bytes_encoding": "base64", "original_bytes": base64.b64encode(raw).decode()})
            if re.search(r"/FIT_(PROGRESS|JOURNAL)\.jsonl$", name):
                journals[key] = fits(source[name], key)
    observed = {key: item["count"] for key, item in journals.items()}
    if observed != {"R06": 24, "R08_REJECTED": 12, "R08": 12, "R09": 18}:
        raise ValueError(f"HISTORICAL_SOLVER_SUM_MISMATCH {observed}")
    for key in ("R06_CONTRAST", "R07"):
        record = read(Path(roots[key]) / "is" / f"W4_{key.split('_')[0]}_STAGE1_LOCK.json")
        if record["FIT"] != 0:
            raise ValueError(f"EXPECTED_ZERO_FIT {key}")
        observed[key] = 0
    rejected = read(Path(roots["R08"]) / "REJECTED_IS_RECEIPT.json")
    retired = [x for x in entries if x["run"] == "R08_REJECTED" and x["status"] != "UNVERIFIED_MISSING"]
    retired_digests = {x["name"]:x["sha256"] for x in retired}
    if (retired_digests["is/W4_R08_STAGE1_LOCK.json"] != rejected["lock_sha256"]
            or retired_digests["is/FIT_JOURNAL.jsonl"] != rejected["retained_fit_journal_sha256"]
            or len([x for x in retired_digests if x.startswith("frozen_rejected_source/")]) != 8):
        raise ValueError("REJECTED_R08_CUSTODY_FAILED")
    rejected_lock = read(Path(roots["R08_REJECTED"]) / "is/W4_R08_STAGE1_LOCK.json")
    for name, digest_value in rejected_lock["code_sha256"].items():
        if retired_digests.get(f"frozen_rejected_source/{name}") != digest_value:
            raise ValueError(f"REJECTED_R08_SOURCE_PIN_MISMATCH {name}")
    entries.append({"run": "R08_REJECTED", "name": "oos/ONE_PASS_OOS.log", "status": "UNVERIFIED_MISSING",
                    "reason": "Rejected target-universe branch was sealed before OOS; no run log expected"})
    return {
        "historical_scope": {"2008_2021": "IS", "2022_2026": "REVEALED_DIAGNOSTIC",
                             "labels_are_metadata_only_original_bytes_unchanged": True},
        "historical_fit_count": sum(observed.values()), "historical_fit_count_by_run": observed,
        "FIT": 0, "originals": entries, "solver_journals": journals,
        "sandbox_explanation": ("Original profiles are retained byte-for-byte. IS used a physical prefix, "
            "allow-listed dependencies and negative probes of forbidden row/footer opens. Positive, negative and "
            "zero-byte outcomes are in original witness receipts and lock fields. R07 continuation records "
            "separate pre-payload launch failure from the one payload. R08 rejected lock is not the released lock."),
        "verification_rule": "Each embedded original can be base64-decoded and compared to its SHA-256.",
    }
