"""ACT-125 one-time, externally anchored shadow activation."""

from argparse import ArgumentParser
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import stat

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from research.qgqm_act124 import qgqm_v1_2_runtime_sop_runner as sop
from research.qgqm_act125.trusted_clock import RoutedTrustedClock

RESEARCH = Path(__file__).resolve().parents[1]
T0 = "2026-12-04"
LOWER = "2025-10-23"
UPPER = "2027-06-30"
ENTRY = "2026-12-07"
BASIS = "RAW_WITH_ADJ_FACTOR_MULTIPLY"
CLOSE = datetime.fromisoformat(T0 + "T15:00:00+08:00")
FACTOR_READY = datetime.fromisoformat(T0 + "T18:00:00+08:00")
OPEN = datetime.fromisoformat(ENTRY + "T09:30:00+08:00")
CLOCK_MARGIN = timedelta(seconds=1)
RULESET = 28670633
RULE_TYPES = frozenset(("deletion", "non_fast_forward", "required_linear_history"))
RULESET_API = "https://api.github.com/repos/lexi2016/v4/rulesets/28670633"
ROSTER_LF_SHA256 = "ef6c5fce6f240983954be44459b9454497a8e24b67595c22236f5998461a098b"
ROSTER_SHA256 = "bc37347ddb20fdd7ace444b956c8344c237f28dc76c8b91e500758d92e8df710"
CALENDAR_SHA256 = "890beadd32cf0817f2202cee93635ce34bd3c16344b785b90ea6ede5e9a742e9"
RELEASE_ID = "qgqm-v12-act123-t0-20261204"
LEDGER_ID = "qgqm-v12-live-shadow-20261204"
LEDGER_NAME = "qgqm_v12_shadow.sqlite3"
RELEASE_SIGNER_ID = "qgqm-v12-release-signer-fd247e00d41e5d0a"
SOURCE_KEY_SHA256 = "c3252b014cd5b152f2af8298af61fb52f496230f6eb7a4661d984f10a9b54ccd"
GOVERNANCE = {
    "RESEARCH_ONLY": True, "PFT_V4_ZERO_CONTACT": True, "production_allowed": False,
    "buy_gate_updated": False, "orders_sent": False, "FIT_THIS_ROUND": 0,
    "FIT_CUMULATIVE": 291, "minute_read": 0, "sealed_historical_eval_bytes": 0,
}
GateError = sop.GateError


def clock_between(now):
    if now.utcoffset() is None or not CLOSE + CLOCK_MARGIN <= now < OPEN - CLOCK_MARGIN:
        raise GateError("ACT125_TRUSTED_TIME_OUTSIDE_ACTIVATION_WINDOW")
    return now


def checked_file(path, expected_sha):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise GateError("ACT125_EXACT_REGULAR_INPUT_REQUIRED")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected_sha:
        raise GateError("ACT125_INPUT_HASH_MISMATCH")
    return raw


def input_object(path, expected_sha):
    return json.loads(checked_file(path, expected_sha), object_pairs_hook=sop._pairs)


def axis(calendar, roster):
    if (len(calendar) != 409 or tuple(sorted(set(calendar))) != tuple(calendar)
            or sop.digest(calendar) != CALENDAR_SHA256):
        raise GateError("ACT125_EXACT_DISTINCT_409_SESSION_CALENDAR_REQUIRED")
    if (calendar[0], calendar[272], calendar[273], calendar[-1]) != (LOWER, T0, ENTRY, UPPER):
        raise GateError("ACT125_CALENDAR_BOUNDARY_MISMATCH")
    if (len(roster) != 3875 or sop.digest(roster) != ROSTER_SHA256
            or sha256("\n".join(roster).encode()).hexdigest() != ROSTER_LF_SHA256):
        raise GateError("ACT125_FROZEN_ORDERED_ROSTER_REQUIRED")
    return tuple(calendar[:273])


def provider_attestation(ruleset):
    """Accept positive server evidence including an explicit empty bypass list."""
    conditions = ruleset.get("conditions", {}).get("ref_name", {})
    if (ruleset.get("id") != RULESET or ruleset.get("target") != "branch"
            or ruleset.get("source") != "lexi2016/v4"
            or ruleset.get("enforcement") != "active"
            or ruleset.get("current_user_can_bypass") != "never"
            or ruleset.get("bypass_actors") != []
            or conditions.get("exclude") != []
            or set(conditions.get("include", ())) != {
                sop.LIVE_HEAD_REF, "refs/heads/qgqm-v12-trusted-head-act124-rehearsal"}):
        raise GateError("ACT125_SERVER_RULESET_OR_EMPTY_BYPASS_UNPROVEN")
    configured = {r.get("type") for r in ruleset.get("rules", ())}
    if configured != RULE_TYPES:
        raise GateError("ACT125_EXACT_BRANCH_RULES_UNPROVEN")
    return sop.ProviderAttestation(sop.LIVE_GIT_URL, sop.LIVE_HEAD_REF, True, True, True, True)


def verify_rules(config):
    proof = config["provider_proof"]
    if proof["ruleset_url"] != RULESET_API:
        raise GateError("ACT125_RULES_PROOF_PROVIDER_MISMATCH")
    return provider_attestation(input_object(proof["ruleset_path"], proof["ruleset_sha256"]))


def _private_file(path, mode):
    status = path.lstat()
    if (not stat.S_ISREG(status.st_mode) or stat.S_IMODE(status.st_mode) != mode
            or status.st_uid != os.getuid() or status.st_nlink != 1 or path.resolve() != path):
        raise GateError("ACT125_TRUST_FILE_PERMISSIONS_OR_OWNER_INVALID")
    return path.read_bytes()


def _signer(root, role, expected_id=None, expected_pub_sha=None):
    directory = root / role
    public = _private_file(directory / "public.raw", 0o400)
    key = Ed25519PrivateKey.from_private_bytes(_private_file(directory / "key.raw", 0o600))
    digest = sha256(public).hexdigest()
    ident = f"qgqm-v12-{role.replace('_', '-')}-{digest[:16]}"
    if (key.public_key().public_bytes_raw() != public or (expected_id and expected_id != ident)
            or (expected_pub_sha and expected_pub_sha != digest)):
        raise GateError("ACT125_SIGNER_BINDING_INVALID")
    return ident, public, key


def load_approved_trust(proof):
    root = Path.home() / ".qgqm_v12_keys"
    release_id, release_pub, release_signer = _signer(root, "release_signer", RELEASE_SIGNER_ID)
    trusted = json.loads(_private_file(root / "trusted_release_keys.json", 0o400))
    if trusted.get(release_id) != release_pub.hex():
        raise GateError("ACT125_RELEASE_SIGNER_NOT_IN_TRUST_REGISTRY")
    _, source_pub, source_signer = _signer(root, "data_source_signer", expected_pub_sha=SOURCE_KEY_SHA256)
    operator_dir = Path(proof["independent_operator_root"])
    if operator_dir.resolve(strict=True) != operator_dir or operator_dir.is_relative_to(root):
        raise GateError("ACT125_INDEPENDENT_OPERATOR_TRUST_LOCATION_REQUIRED")
    operator_id, operator_pub, operator_signer = _signer(
        operator_dir, "external_operator", proof["operator_signer_id"], proof["operator_public_sha256"])
    if len({release_pub, source_pub, operator_pub}) != 3:
        raise GateError("ACT125_SIGNER_ROLE_COLLISION")
    integrity_key = _private_file(root / "ledger_hmac" / "key.raw", 0o600)
    if len(integrity_key) != 32:
        raise GateError("ACT125_LEDGER_HMAC_LENGTH_INVALID")
    return Trust(release_id, {release_id: release_pub}, release_signer.sign,
                 source_pub, source_signer.sign, operator_id, {operator_id: operator_pub},
                 operator_signer.sign, integrity_key)


@dataclass(frozen=True)
class Trust:
    release_id: str
    trusted_release_keys: dict
    sign_release: object
    source_public_key: bytes
    sign_source: object
    operator_id: str
    operator_keys: dict
    sign_operator: object
    integrity_key: bytes

    def atomic_keys(self):
        return {"integrity_key": self.integrity_key, "trusted_release_keys": self.trusted_release_keys,
                "source_public_key": self.source_public_key}


@dataclass(frozen=True)
class StagedSession:
    day: str
    available_at: str
    payload: bytes
    sha256: str


def load_sessions(stage_root, stage_sha, calendar, roster, now):
    approved_days = axis(calendar, roster)
    manifest = input_object(stage_root / "manifest.json", stage_sha)
    if (manifest["schema"] != "ACT125_BAOSTOCK_BOUNDED_STAGE_1" or manifest["status"] != "READY"
            or manifest["provider"] != "BaoStock" or manifest["basis"] != BASIS
            or manifest["calendar_sha256"] != sop.digest(calendar)
            or manifest["roster_sha256"] != ROSTER_SHA256
            or manifest["roster_lf_sha256"] != ROSTER_LF_SHA256
            or manifest["first"] != LOWER or manifest["last"] != T0
            or manifest["sealed_historical_eval_bytes"] != 0 or manifest["completed_sessions"] != 273
            or manifest["t0_active_roster"] < 1 or not manifest["t0_inventory_match"]
            or manifest["t0_factor_reconciliation_comparable"] < 1
            or manifest["t0_factor_reconciliation_mismatches"] != 0):
        raise GateError("ACT125_SOURCE_ATTESTATION_INVALID")
    entries = manifest["sessions"]
    if tuple(item["day"] for item in entries) != approved_days:
        raise GateError("ACT125_SOURCE_MUST_HAVE_EXACT_CONTIGUOUS_PREFIX")
    allowed_at = sop._timestamp(manifest["available_at"])
    probe_at = sop._timestamp(manifest["close_probe_at"])
    if not FACTOR_READY + CLOCK_MARGIN <= probe_at <= allowed_at <= now:
        raise GateError("ACT125_SOURCE_NOT_CONFIRMED_AFTER_CLOSE")
    if {item.name for item in stage_root.iterdir()} != {"manifest.json", *(day + ".json" for day in approved_days)}:
        raise GateError("ACT125_STAGED_SOURCE_FILES_DO_NOT_MATCH_EXACT_PREFIX")
    sessions = []
    for item in entries:
        day = item["day"]
        content = checked_file(stage_root / (day + ".json"), item["sha256"])
        if len(content) != item["bytes"]:
            raise GateError("ACT125_SOURCE_LENGTH_MISMATCH")
        sessions.append(StagedSession(day, manifest["available_at"], content, item["sha256"]))
    return sessions, manifest


def sign_sessions(radar, scope, sessions, trust, now):
    result = {}
    for session in sessions:
        message = radar.session_signature_payload(
            scope, session.day, session.sha256, session.available_at, len(session.payload))
        signature = trust.sign_source(message)
        radar.verify_source_entry(
            scope, (session.day, session.sha256, session.available_at, signature.hex(), len(session.payload)), now=now)
        result[session.day] = radar.SignedSession(
            session.payload, session.sha256, session.available_at, signature)
    return result


@contextmanager
def local_fence(path):
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(path.with_name(path.name + ".writer.lock"), flags, 0o600)
    try:
        metadata = os.fstat(fd)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or stat.S_IMODE(metadata.st_mode) != 0o600 or metadata.st_nlink != 1):
            raise GateError("ACT125_LOCAL_WRITER_LOCK_INVALID")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise GateError("ACT125_LOCAL_WRITER_ALREADY_PRESENT") from exc
        yield
    finally:
        os.close(fd)


def exact_store_path(path):
    path = Path(path)
    if (path.name != LEDGER_NAME or path.resolve(strict=False) != path
            or path.parent.resolve(strict=True) != path.parent or not path.parent.is_dir()
            or stat.S_IMODE(path.parent.stat().st_mode) != 0o700
            or path.parent.stat().st_uid != os.getuid()):
        raise GateError("ACT125_LIVE_LEDGER_PATH_INVALID")
    return path


def store_exists(path):
    return any(os.path.lexists(path.with_name(path.name + suffix)) for suffix in ("", "-wal", "-shm", "-journal"))


def verified_store(atomic, path, scope, journal, trust, now):
    latest = journal.read(now)
    revision, state = latest
    if revision.revision is None or state is None or state["fence"] is not None or state["head"] is None:
        raise GateError("ACT125_EXTERNAL_HEAD_CHECKPOINT_NOT_RELEASABLE")
    head = state["head"]
    store = atomic.AtomicStore.open(path, scope.release.sha256, trusted_head=(head["seq"], head["digest"]),
                                    now=now, **trust.atomic_keys())
    return store, latest


def authenticated_candidates(rows):
    result = {}
    for event in ("E_SURGE", "E_PULLBACK"):
        matching = [row for row in rows if row["event_context"] == event]
        selected = [row for row in matching if row["low_amount_membership"]]
        result[event] = {"trigger_count": len(matching), "low_amount_count": len(selected)}
        for label, tier in (("D2A_TOP_PICK", "Q5"), ("D2A_BOTTOM_ANTI", "Q1")):
            ranked = (row for row in selected if row["dna_tier"] == tier)
            result[event][label] = sorted(
                ({"security_id": row["security_id"], "rank": row["rank"], "rank_N": row["rank_N"],
                  "raw_score": row["raw_score"], "event": event, "planned_entry": ENTRY}
                 for row in ranked), key=lambda row: row["rank"], reverse=tier == "Q1")
    return result


def transacted_activation(bundle, path, journal, trust, scope, sessions, clock):
    """No candidate result crosses this boundary without final external readback."""
    radar, _, atomic = bundle.load()
    now = lambda: clock_between(clock())
    with local_fence(path):
        latest = journal.read(now())
        if latest[0].revision is not None or store_exists(path):
            raise GateError("ACT125_GENESIS_MUST_BE_ONE_TIME")
        packets = sign_sessions(radar, scope, sessions, trust, now())
        held = journal.begin(latest, now())
        try:
            created = atomic.AtomicStore.create(path, scope, now=now(), **trust.atomic_keys())
            checkpoint = journal.checkpoint(held, created.authenticated_head(now=now()), now())
            journal.end(checkpoint, now())
            _, genesis = verified_store(atomic, path, scope, journal, trust, now())
        except Exception as exc:
            raise sop.PendingCheckpoint("ACT125_GENESIS_REQUIRES_EXPLICIT_RECOVERY") from exc

        preview = radar.preview_authorized_forward(scope, scope.t0 + 1, packets, now=now())
        if (preview.status != "AUTHORIZED_FORWARD_LABEL" or preview.as_of_close != T0
                or preview.planned_entry_date != ENTRY):
            raise GateError("ACT125_AUTHORIZED_T0_LABEL_NOT_AVAILABLE")
        snapshot = radar.label_payload(scope, preview)
        ledger = preview.byte_ledger
        if (ledger["sealed_historical_eval_bytes"] != 0 or ledger["bootstrap_warmup_bytes"] <= 0
                or ledger["forward_observation_bytes"] <= 0
                or ledger["bootstrap_read_reason"] != "AUTHORIZED_BOOTSTRAP_DECODED"):
            raise GateError("ACT125_AUTHORIZED_INPUT_BYTE_LEDGER_INVALID")

        store, latest = verified_store(atomic, path, scope, journal, trust, now())
        if latest != genesis or store.restored_observations(now=now())[0]:
            raise GateError("ACT125_GENESIS_STATE_CHANGED")
        _, entries, _ = radar._require_projection(scope, preview.cache)
        radar.verify_label_issue_time(scope, T0, ENTRY, snapshot["issued_at"], entries, admitted_at=now())
        held = journal.begin(latest, now())
        try:
            admitted_at = now()
            store.append_observation(scope, preview, now=admitted_at)
            appended_head = store.authenticated_head(now=now())
            checkpoint = journal.checkpoint(held, appended_head, now())
            journal.end(checkpoint, now())
            final_store, (final_revision, final_state) = verified_store(
                atomic, path, scope, journal, trust, now())
            snapshots, _ = final_store.restored_observations(now=now())
            if (len(snapshots) != 1 or snapshots[0]["as_of_close"] != T0
                    or final_state["head"]["seq"] != appended_head[0]
                    or final_state["head"]["digest"] != appended_head[1]):
                raise GateError("ACT125_FINAL_OBSERVATION_OR_HEAD_MISMATCH")
        except Exception as exc:
            raise sop.PendingCheckpoint("ACT125_T0_CHECKPOINT_REQUIRES_EXPLICIT_RECOVERY") from exc
    return {"status": "ACT125_T0_20261204_EXTERNALLY_ANCHORED", "T0": T0, "planned_entry": ENTRY,
            "available_at": sessions[-1].available_at, "issued_at": snapshot["issued_at"],
            "admitted_at": admitted_at.isoformat(), "byte_ledger": ledger,
            "source_packet_digests": {item.day: item.sha256 for item in sessions},
            "genesis_head": genesis[1]["head"] | {"remote_commit": genesis[0].revision},
            "external_head": final_state["head"] | {"remote_commit": final_revision.revision},
            "groups": authenticated_candidates(preview.rows), **GOVERNANCE}


def activate(config, stage_root, stage_sha):
    bundle = sop.FrozenBundle(RESEARCH)
    bundle.verify()
    clock = RoutedTrustedClock()
    now = clock_between(clock())
    path = exact_store_path(config["ledger_path"])
    if store_exists(path):
        raise GateError("ACT125_REAL_LEDGER_ALREADY_EXISTS")
    provider = sop.GitCasRef(config["bare_git_client"], sop.LIVE_GIT_URL, sop.LIVE_HEAD_REF,
                             verify_provider=lambda remote, ref: verify_rules(config))
    if provider.read().revision is not None:
        raise GateError("ACT125_EXTERNAL_HEAD_ALREADY_EXISTS")
    calendar, roster = tuple(config["calendar"]), tuple(config["roster"])
    if sop.digest(calendar) != config["approved_calendar_sha256"]:
        raise GateError("ACT125_APPROVED_CALENDAR_HASH_MISMATCH")
    sessions, manifest = load_sessions(stage_root, stage_sha, calendar, roster, now)
    clock_between(clock())
    trust = load_approved_trust(config["operator_trust"])
    certificate = sop.prepare_release(
        bundle, release_id=RELEASE_ID, signer_id=trust.release_id, effective_at=CLOSE,
        calendar=calendar, roster=roster, source_public_key=trust.source_public_key,
        date_upper=UPPER, price_basis=BASIS, sign=trust.sign_release,
        trusted_release_keys=trust.trusted_release_keys,
    )
    radar, _, _ = bundle.load()
    scope = radar.authorize_real_forward(
        certificate, calendar, roster, trusted_release_keys=trust.trusted_release_keys,
        source_public_key=trust.source_public_key, now=clock_between(clock()),
    )
    binding = sop.LedgerBinding("QGQM/P5.15", RELEASE_ID, certificate.sha256,
                                sop.FROZEN_SOURCE_BUNDLE_SHA256, LEDGER_ID)
    journal = sop.ExternalJournal(provider, binding, operator_id=trust.operator_id,
                                  operator_public_keys=trust.operator_keys, sign=trust.sign_operator)
    result = transacted_activation(bundle, path, journal, trust, scope, sessions, clock)
    return result | {"release_authorization": sop.release_transport(certificate) | {
        "activation_status": "T0_ACTIVE_EXTERNALLY_ANCHORED"}, "source_stage_sha256": stage_sha,
        "source_stage_t0_active_roster": manifest["t0_active_roster"],
        "source_bundle_sha256": sop.FROZEN_SOURCE_BUNDLE_SHA256,
        "ntp": {"route": "existing system SOCKS5 UDP", "samples": [asdict(p) for p in clock.last_readings]}}


def main():
    parser = ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--config-sha256", required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--stage-sha256", required=True)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()
    if os.path.lexists(args.result):
        raise GateError("ACT125_RESULT_EXISTS")
    config = input_object(args.config, args.config_sha256)
    result = activate(config, args.stage, args.stage_sha256)
    with args.result.open("xb") as stream:
        stream.write(sop.canonical(result))


if __name__ == "__main__":
    main()
