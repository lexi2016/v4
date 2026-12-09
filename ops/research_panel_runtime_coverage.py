"""Verify the published A-share QFQ coverage declaration and its quarantine."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

_COVERAGE_SCHEMA = "a_share_qfq_daily_symbol_coverage.v1"
_SYMBOL = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _mapping(value: object) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _symbols(value: object) -> set[str]:
    if not isinstance(value, list) or any(
        not isinstance(code, str) or not _SYMBOL.fullmatch(code) for code in value
    ):
        raise ValueError("A_QFQ_COVERAGE_SYMBOLS_INVALID")
    result = set(value)
    if len(result) != len(value):
        raise ValueError("A_QFQ_COVERAGE_SYMBOLS_DUPLICATED")
    return result


def verify_a_qfq_coverage(
    receipt: Mapping[str, Any],
    *,
    business_date: str,
    row_count: int,
    coverage_rate: float,
    artifact_hashes: Mapping[str, str],
    allowed_input_path: Callable[[Path | str], Path],
) -> dict[str, int | float | str]:
    formula = _mapping(receipt.get("formula"))
    failed_admission = ("ORIGINAL_ACCEPTED_FLOOR_FAILED", "ORIGINAL_TARGET_ACCEPTED_KEYS_LOST")
    for evidence in (receipt, formula):
        reason = evidence.get("reason")
        if isinstance(reason, str) and reason.split(":", 1)[0] in failed_admission:
            raise ValueError("A_QFQ_PRODUCER_ADMISSION_FAILED")
    coverage = _mapping(formula.get("daily_symbol_coverage"))
    raw_ready = receipt.get("accepted_target_date_file_count")
    if not coverage:
        if (receipt.get("status") == "PARTIAL" or "daily_symbol_coverage" in formula
                or (type(raw_ready) is int and row_count != raw_ready)):
            raise ValueError("A_QFQ_COVERAGE_EVIDENCE_MISSING")
        return {}
    scope = _mapping(receipt.get("scope_eligibility"))
    eligible = scope.get("eligible_target_count")
    nominal = receipt.get("target_count")
    obsolete = scope.get("verified_obsolete_count")
    unresolved = scope.get("unresolved_eligible_count")
    if (coverage.get("schema") != _COVERAGE_SCHEMA
            or coverage.get("target_date") != int(business_date)
            or formula.get("status") != "READY"
            or any(type(count) is not int or count < 0 for count in
                   (raw_ready, eligible, nominal, obsolete, unresolved))
            or not 0 < raw_ready <= eligible <= nominal):
        raise ValueError("A_QFQ_COVERAGE_BINDING_INVALID")

    accepted = _symbols(coverage.get("accepted_target_codes"))
    factors = _symbols(coverage.get("factor_excluded_target_codes"))
    raw_quarantine = _symbols(coverage.get("raw_quarantined_target_codes"))
    if (coverage.get("raw_accepted_count") != raw_ready
            or accepted & factors or (accepted | factors) & raw_quarantine
            or len(accepted) + len(factors) != raw_ready
            or eligible - raw_ready != unresolved
            or nominal - eligible != obsolete
            or len(raw_quarantine) != unresolved + obsolete
            or not math.isclose(coverage_rate, raw_ready / eligible, abs_tol=1e-9, rel_tol=0)):
        raise ValueError("A_QFQ_COVERAGE_ARITHMETIC_MISMATCH")

    authority = _mapping(formula.get("authority"))
    counts = _mapping(formula.get("counts"))
    if (row_count <= 0 or row_count != len(accepted)
            or authority.get("selector_increment_rows") != row_count
            or any(
                _mapping(counts.get(role)).get("target_date_symbols") != row_count
                or receipt.get(f"{role}_sha256") != artifact_hashes[role]
                for role in ("selector", "backtest")
            )):
        raise ValueError("A_QFQ_PAIRED_COVERAGE_MISMATCH")

    reference = _mapping(formula.get("quarantine_manifest"))
    path = reference.get("path")
    digest = reference.get("sha256")
    if not isinstance(path, str) or not path or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ValueError("A_QFQ_QUARANTINE_REF_INVALID")
    try:
        raw_quarantine_manifest = allowed_input_path(path).read_bytes()
    except OSError as error:
        raise ValueError("A_QFQ_QUARANTINE_UNREADABLE") from error
    if hashlib.sha256(raw_quarantine_manifest).hexdigest() != digest:
        raise ValueError("A_QFQ_QUARANTINE_SHA256_MISMATCH")
    manifest = _mapping(json.loads(raw_quarantine_manifest))
    reasons = _mapping(manifest.get("reasons"))
    generation = authority.get("generation_id")
    if (not isinstance(generation, str) or not generation
            or manifest.get("generation_id") != generation
            or manifest.get("excluded_from_accepted") is not True
            or set(reasons) != factors | raw_quarantine):
        raise ValueError("A_QFQ_QUARANTINE_MEMBERSHIP_MISMATCH")
    for code in factors:
        entry = _mapping(reasons[code])
        factor = _mapping(entry.get("factor_evidence"))
        if (entry.get("factor_only") is not True
                or entry.get("reason") != "DAILY_ADJUSTMENT_INPUT_UNAVAILABLE"
                or factor.get("status") not in {"NO_APPROVED_SAME_DAY_FACTOR_SOURCE", "UNSUPPORTED_MARKET"}
                or factor.get("target_date") != int(business_date) or factor.get("ts_code") != code):
            raise ValueError(f"A_QFQ_FACTOR_EXCLUSION_UNVERIFIED:{code}")
    if any(_mapping(reasons[code]).get("reason") != "ORIGINAL_RAW_TARGET_QUARANTINE" for code in raw_quarantine):
        raise ValueError("A_QFQ_RAW_EXCLUSION_UNVERIFIED")

    return {
        "qfq_accepted_coverage_rate": row_count / eligible,
        "qfq_eligible_target_count": eligible,
        "qfq_raw_accepted_count": raw_ready,
        "qfq_factor_excluded_count": len(factors),
        "qfq_raw_quarantined_count": len(raw_quarantine),
        "qfq_quarantine_manifest_sha256": digest,
    }
