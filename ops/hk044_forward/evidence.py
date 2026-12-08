"""Validate evidence identity and causal clocks before emitting any decisions."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from .rules import numeric

HKT = ZoneInfo("Asia/Hong_Kong")
SHA = re.compile(r"[0-9a-f]{64}")
CODE = re.compile(r"HK\.[0-9]{5}")
POS_SOURCE_TYPES = {"HKEX_OMD_POS_FINAL", "V4_VERIFIED_HKEX_FINAL_POS"}
DEPTH_SOURCE_TYPES = {"HKEX_OMD_DEPTH", "V4_VERIFIED_LIVE_DEPTH"}
CLOSE_SOURCE_TYPES = {"HKEX_OFFICIAL_CLOSE", "V4_VERIFIED_HK_FINAL_CLOSE"}
SFC_SOURCE = "https://www.sfc.hk/en/News-and-announcements/High-shareholding-concentration-announcements"


class EvidenceError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def valid_sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def session_date(value):
    result = date.fromisoformat(value)
    require(value == result.isoformat(), "session must use YYYY-MM-DD")
    return value


def stamp(value):
    require(isinstance(value, str), "a timezone-aware timestamp is required")
    result = datetime.fromisoformat(value)
    require(result.utcoffset() is not None, "timestamp requires an explicit offset")
    return result.astimezone(HKT)


def at(session, clock):
    return datetime.combine(date.fromisoformat(session), time.fromisoformat(clock), HKT)


def positive(value):
    return numeric(value) and value > 0


def keyed(rows):
    require(isinstance(rows, list), "records must be a list")
    by_code = {}
    for row in rows:
        require(isinstance(row, dict), "invalid record")
        code = row.get("code")
        require(isinstance(code, str) and CODE.fullmatch(code), "invalid HK security identifier")
        require(code not in by_code, "duplicate security evidence")
        by_code[code] = row
    return by_code


def envelope(raw, phase, session, source_types=None):
    require(raw.get("phase") == phase and raw.get("session") == session, "evidence phase or session mismatch")
    require(raw.get("market") == "HK_CONNECT", "evidence market mismatch")
    require(valid_sha(raw.get("raw_sha256")), "upstream receipt SHA-256 is required")
    require(isinstance(raw.get("source_id"), str) and raw["source_id"].strip(), "source identity is required")
    if source_types is not None:
        require(raw.get("source_type") in source_types, "unadmitted quote source type")


def nightly(raw, session, now, config):
    envelope(raw, "night", session, {"V4_D1_FEATURE_PROJECTION"})
    prior = session_date(raw["prior_service_date"])
    require(prior < session, "previous service session must precede target")
    require(raw.get("full_session") is True, "only a verified full service session is admitted")
    require(raw.get("adjustment") == "UNADJUSTED_HKD", "D-1 quote basis must be unadjusted HKD")
    for field in ("manifest_sha256", "generation_sha256", "eligibility_sha256", "calendar_sha256"):
        require(valid_sha(raw.get(field)), f"missing D-1 lineage field {field}")
    sfc = raw["sfc"]
    require(sfc.get("source_url") == config["sfc_source"], "unrecognized SFC source")
    coverage = session_date(sfc["as_of"])
    require(coverage == prior and valid_sha(sfc.get("sha256")),
            "SFC exclusion snapshot must cover the D-1 as-of date")
    latest = session_date(sfc["last_notice"])
    require(latest <= coverage, "SFC notice is newer than its as-of date")
    first = at(prior, "16:10:00")
    deadline = at(session, "09:00:00")
    captured = stamp(raw["received_at"])
    require(first <= captured <= now < deadline, "D-1 freeze missed its causal window")
    rows = keyed(raw["rows"])
    for row in rows.values():
        require(row.get("d1_date") == prior, "D-1 row date mismatch")
        require(all(key in row and (row[key] is None or type(row[key]) is bool)
                    for key in ("eligible", "sfc_excluded")), "D-1 eligibility must be bool or unknown")
    return rows


def evidence_clock(row, now):
    event, received = stamp(row["event_at"]), stamp(row["received_at"])
    require(event <= received <= now, "noncausal or future event timing")
    require(valid_sha(row.get("evidence_sha256")), "record evidence SHA-256 missing")
    return event, received


def auction_state(row, session, now, deadline):
    if row is None:
        return "MISSING_SOURCE"
    if row.get("source_type") not in POS_SOURCE_TYPES:
        return "MISSING_SOURCE"
    if not row.get("event_at") or not row.get("received_at"):
        return "MISSING_SOURCE"
    event, received = evidence_clock(row, now)
    if received >= deadline or now >= deadline:
        return "LATE_IEP"
    if not at(session, "09:20:00") <= event <= at(session, "09:22:00"):
        return "INVALID_POS_EVENT_TIME"
    if row.get("is_final") is not True or not positive(row.get("iep_hkd")):
        return "MISSING_IEP"
    if not all(positive(row.get(k)) for k in ("exchange_prev_close_hkd", "pos_reference_hkd")):
        return "MISSING_REFERENCE"
    return "FINAL_IEP"


def quote_state(row, session, now, start, end, max_age, exit_model=None):
    if row is None:
        return "NO_FILL", "MISSING_SOURCE"
    source = row.get("source_type")
    if source not in DEPTH_SOURCE_TYPES and not (exit_model is not None and source == "HKEX_CAS_EXECUTABLE_CONTRA"):
        return "NO_FILL", "UNADMITTED_DEPTH_SOURCE"
    if not row.get("event_at") or not row.get("received_at"):
        return "NO_FILL", "MISSING_DEPTH_CLOCK"
    event, received = evidence_clock(row, now)
    if not at(session, start) <= event <= received < at(session, end) or (now - event).total_seconds() > max_age:
        return "STALE_QUOTE", "DEPTH_CLOCK"
    if not at(session, start) <= now < at(session, end):
        return "STALE_QUOTE", "STAGE_CLOCK"
    if exit_model is not None:
        if source == "HKEX_CAS_EXECUTABLE_CONTRA":
            if not at(session, exit_model["exit_cas_final_start"]) <= event <= at(session, "16:10:00"):
                return "STALE_QUOTE", "CAS_EVENT_OUTSIDE_FINAL_MATCH"
        elif event >= at(session, exit_model["exit_continuous_end_exclusive"]):
            return "STALE_QUOTE", "CONTINUOUS_BOOK_AFTER_CLOSE"
    if source == "HKEX_CAS_EXECUTABLE_CONTRA" and row.get("is_final_executable_contra") is not True:
        return "NO_FILL", "CAS_AVAILABLE_CONTRA_UNKNOWN"
    return "VALID_DEPTH", None


def verify_market_packet(packet, config):
    """Validate a registered live capture receiver's signature over the full packet."""
    if not packet["rows"] and packet.get("source_type") == "LOCAL_NO_SOURCE":
        return
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    source = packet.get("source_id")
    authority = config["market_packet_authorities"].get(source)
    require(authority is not None, "no approved signed market-packet authority for source")
    require(packet.get("phase") in authority["phases"], "packet signer is not authorized for phase")
    try:
        sig = base64.b64decode(packet["signature_b64"], validate=True)
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(authority["ed25519_public_key_hex"]))
        signed = {k: v for k, v in packet.items() if k != "signature_b64"}
        key.verify(sig, canonical(signed).encode())
    except (ValueError, KeyError, TypeError, binascii.Error, InvalidSignature) as error:
        raise EvidenceError("market-packet signature failed") from error
