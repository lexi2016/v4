"""QGQM V1.2 pre-runtime boundary, approved by ACT-123 and rehearsed by ACT-124.

The public runtime wrapper can inspect readiness and exercise isolated fixtures.
ACT-125 must supply a separately approved live adapter, independent operator and
credential before real ledger mutation, packet intake or publication is possible.
The four frozen modules are dependencies and are never rewritten by this runner.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import base64
import fcntl
from importlib.machinery import ModuleSpec, NamespaceLoader, all_suffixes
import importlib.util
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, time
from types import ModuleType
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


FROZEN_SOURCE_BUNDLE_SHA256 = "6c8882c925b035dc9719b127db308f495273e143ba98e6935fcc3ffb1f1c35b4"
FROZEN_SOURCES = {
    "qgqm_v1_2_d2a_forward_radar.py": ("qgqm_act121", 41611, "c1efc8465738ae6837b9d09aabd72f1908373e9b6f16b82514586fd7ce161b67"),
    "qgqm_v1_2_forward_settlement.py": ("qgqm_act121", 15732, "2ac19d37e04b3ee44dc4abb897136d1bd5e3a4925a0e5f4054913d8bb54f4ab7"),
    "qgqm_v1_2_atomic_store.py": ("qgqm_act121", 18690, "a0670818b41a87d5278e8f347cb638bb0486962a99fb64a9ff956a535dd2cc8b"),
    "qgqm_v1_d2a_radar.py": ("qgqm_act117", 24355, "a07126f5c98a4f7046f1b66fbbdef8020b5290819a9e123901356f1b693571dd"),
}
SHANGHAI = ZoneInfo("Asia/Shanghai")
T0_CANDIDATE = "2026-12-04"
COLUMN_SHA256 = "7d3d0908fc499b3f80a97a016290b19aa2e6ac41cb2b66369dca0d94b2eecf39"
RELEASE_DOMAIN = "AUTHORIZED_BOOTSTRAP_AND_FORWARD_V1_2"
RELEASE_FIELDS = frozenset((
    "domain", "release_authorization_id", "approved_act_id", "signer_id", "source_module_sha256",
    "T0", "effective_at", "column_whitelist_sha256", "volume_unit", "trading_calendar_sha256",
    "security_roster_sha256", "data_source_sha256", "date_lower", "date_upper", "price_basis",
))
EXTERNAL_HEAD_FIELDS = frozenset((
    "project", "release_authorization_id", "release_sha256", "source_bundle_sha256",
    "ledger_id", "seq", "digest", "external_revision", "previous_external_head", "committed_at", "operator_identity",
))
APPROVAL_LINEAGE = {
    "approval_act_id": "ACT-123",
    "executable_payload_approved_act_id_constant": "ACT-122",
    "corrigendum_file_id": "1ZwlU6UVrXGzcSWdhFe1somzq7BsetWclGXBVCoA3h3A",
    "corrigendum_revision_id": "AHj4eMSGZ1Kn0cv37O89h_qrSzZr-qW-GWWMgkXk0XWpQt4k_dGr_Zd_UOmmykkyI6mPn2RtOA5-od5Z81eu9uZigLubR2EtZgewGnFi7f4",
}
LIVE_GIT_URL = "git@github.com:lexi2016/v4.git"
LIVE_HEAD_REF = "refs/heads/qgqm-v12-trusted-head"
GOVERNANCE = {
    "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False,
    "orders_sent": False, "PFT_V4_ZERO_CONTACT": True, "FIT_THIS_ROUND": 0,
    "FIT_CUMULATIVE": 291, "minute_read": 0, "actual_market_decoded_bytes_2024_plus": 0,
    "actual_T0": None, "real_intake_enabled": False,
}
_HEX = re.compile(r"[a-f0-9]{64}\Z")
_REVISION = re.compile(r"[a-f0-9]{40}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,160}\Z")
_PHASES = frozenset(("begin", "checkpoint", "release"))
_EPOCH = 2_208_988_800
_NTP_FRACTION = 1 << 32
_DEFAULT_NTP_HOSTS = ("time.apple.com", "time.cloudflare.com", "time.google.com")
_NTP_QUORUM_DEADLINE_SECONDS = 3.0
_NTP_MAX_UNCERTAINTY_SECONDS = 0.25


class GateError(PermissionError):
    """The job may not admit data or produce an output."""


class NtpTransportUnavailable(OSError):
    """The configured peer did not respond within the transport deadline."""


class PendingCheckpoint(GateError):
    """A local commit may exist without a confirmed external checkpoint."""


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(obj):
    return sha256(canonical(obj)).hexdigest()


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise GateError("DUPLICATE_JSON_FIELD")
        result[key] = value
    return result


def _canonical_object(raw):
    decoded = json.loads(raw, object_pairs_hook=_pairs)
    if type(decoded) is not dict or canonical(decoded) != raw:
        raise GateError("NONCANONICAL_OBJECT")
    return decoded


def _clock_time(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise GateError("TRUSTED_AWARE_CLOCK_REQUIRED")
    return value.astimezone(SHANGHAI)


def _timestamp(value):
    if type(value) is not str:
        raise GateError("TIMESTAMP_REQUIRED")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise GateError("TIMESTAMP_TIMEZONE_REQUIRED")
    return parsed


def _is_id(value):
    return type(value) is str and bool(_IDENTIFIER.fullmatch(value))


def _is_hash(value):
    return type(value) is str and bool(_HEX.fullmatch(value))


def _require_namespace_directory(path):
    if not path.is_dir() or path.is_symlink():
        raise GateError(f"FROZEN_NAMESPACE_DIRECTORY_REQUIRED:{path.name}")
    if any(os.path.lexists(path / ("__init__" + suffix)) for suffix in all_suffixes()):
        raise GateError(f"FROZEN_NAMESPACE_INITIALIZER_FORBIDDEN:{path.name}")


def _bind_namespace(name, path):
    """Bind only an exact namespace, without any executable package import."""
    _require_namespace_directory(path)
    expected = str(path)
    existing = sys.modules.get(name)
    if existing is not None:
        if type(existing) is not ModuleType:
            raise GateError(f"FROZEN_NAMESPACE_PRELOADED_FOREIGN:{name}")
        state = vars(existing)
        spec = state.get("__spec__")
        if (type(spec) is not ModuleSpec or spec.name != name or spec.origin is not None
                or spec.loader is not None and type(spec.loader) is not NamespaceLoader
                or state.get("__file__") is not None
                or tuple(state.get("__path__", ())) != (expected,)):
            raise GateError(f"FROZEN_NAMESPACE_PRELOADED_FOREIGN:{name}")
    else:
        existing = ModuleType(name)
        spec = ModuleSpec(name, loader=None, is_package=True)
        existing.__spec__ = spec
        existing.__package__ = name
        existing.__file__ = None
        sys.modules[name] = existing
    existing.__path__ = (expected,)
    spec.submodule_search_locations = existing.__path__
    if "." in name:
        parent, suffix = name.rsplit(".", 1)
        setattr(sys.modules[parent], suffix, existing)
    return existing


def verify_bundle(research_root):
    """Recompute file lengths and SHA-256 before any frozen module is imported."""
    root = Path(research_root).resolve(strict=True)
    _require_namespace_directory(root)
    for folder in sorted({metadata[0] for metadata in FROZEN_SOURCES.values()}):
        _require_namespace_directory(root / folder)
    manifest = {}
    for name, (folder, size, checksum) in FROZEN_SOURCES.items():
        directory = root / folder
        path = directory / name
        if directory.is_symlink() or path.is_symlink() or not path.is_file():
            raise GateError(f"FROZEN_SOURCE_NOT_REGULAR:{name}")
        with path.open("rb") as file:
            raw = file.read(size + 1)
        seen = sha256(raw).hexdigest()
        if len(raw) != size or seen != checksum:
            raise GateError(f"FROZEN_SOURCE_CHANGED:{name}")
        manifest[name] = {"bytes": len(raw), "sha256": seen}
    if digest(manifest) != FROZEN_SOURCE_BUNDLE_SHA256:
        raise GateError("FROZEN_SOURCE_BUNDLE_MISMATCH")
    return manifest


@dataclass(frozen=True)
class FrozenBundle:
    research_root: Path

    def verify(self):
        return verify_bundle(self.research_root)

    def load(self):
        """Import only the package files on the verified worktree path."""
        self.verify()
        root = self.research_root.resolve()
        if root != Path(__file__).resolve().parents[1]:
            raise GateError("VERIFIED_BUNDLE_NOT_RUNNER_SIBLING")
        # A stale pyc or an unrelated package loaded earlier cannot stand in
        # for the verified source. Compile the exact source bytes.
        for name, (folder, size, checksum) in FROZEN_SOURCES.items():
            qualified = f"research.{folder}.{name.removesuffix('.py')}"
            cached = sys.modules.get(qualified)
            if cached is not None and _LOADED_VERIFIED.get(qualified) is not cached:
                raise GateError("UNVERIFIED_PRELOADED_FROZEN_MODULE")
        _bind_namespace("research", root)
        ordered = (
            "qgqm_v1_d2a_radar.py", "qgqm_v1_2_d2a_forward_radar.py",
            "qgqm_v1_2_forward_settlement.py", "qgqm_v1_2_atomic_store.py",
        )
        for name in ordered:
            folder, size, checksum = FROZEN_SOURCES[name]
            package_name = f"research.{folder}"
            parent = _bind_namespace(package_name, root / folder)
            qualified = f"{package_name}.{name.removesuffix('.py')}"
            if qualified in _LOADED_VERIFIED:
                if sys.modules.get(qualified) is not _LOADED_VERIFIED[qualified]:
                    raise GateError("FROZEN_MODULE_IDENTITY_CHANGED")
                continue
            path = root / folder / name
            raw = path.read_bytes()
            if (len(raw), sha256(raw).hexdigest()) != (size, checksum):
                raise GateError(f"FROZEN_SOURCE_CHANGED:{name}")
            spec = importlib.util.spec_from_file_location(qualified, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[qualified] = module
            try:
                exec(compile(raw, str(path), "exec", dont_inherit=True), module.__dict__)
            except BaseException:
                del sys.modules[qualified]
                raise
            setattr(parent, name.removesuffix(".py"), module)
            _LOADED_VERIFIED[qualified] = module
        return tuple(_LOADED_VERIFIED[f"research.qgqm_act121.{name.removesuffix('.py')}"] for name in ordered[1:])


_LOADED_VERIFIED = {}


@dataclass(frozen=True)
class NtpReading:
    host: str
    offset_seconds: float
    delay_seconds: float
    root_dispersion_seconds: float


def _ntp_value(raw):
    left, right = struct.unpack("!II", raw)
    return left + right / _NTP_FRACTION


def _ntp_query(host, timeout=2.0):
    """One matched server reply with leap, mode, stratum and origin checks."""
    deadline = monotonic() + timeout
    addresses = socket.getaddrinfo(host, 123, type=socket.SOCK_DGRAM)
    recv = None
    for family, socktype, protocol, _, address in addresses:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            with socket.socket(family, socktype, protocol) as sock:
                sock.settimeout(min(1.0, remaining))
                sock.connect(address)
                started = monotonic()
                wall_sent = time() + _EPOCH
                integral = math.floor(wall_sent)
                if not 0 <= integral < _NTP_FRACTION:
                    raise GateError("UNSUPPORTED_NTP_ERA")
                tx = struct.pack("!II", integral, int((wall_sent - integral) * _NTP_FRACTION))
                sock.send(b"\x23" + bytes(39) + tx)
                recv = sock.recv(512)
                wall_received = time() + _EPOCH
                elapsed = monotonic() - started
            break
        except GateError:
            raise
        except OSError:
            continue
    if recv is None:
        raise NtpTransportUnavailable("NTP_SERVER_UNREACHABLE")
    if len(recv) < 48 or abs(wall_received - wall_sent - elapsed) > 0.05:
        raise GateError("NTP_INVALID_REPLY_OR_LOCAL_CLOCK_STEP")
    flags, stratum = recv[:2]
    if (flags >> 6 == 3 or (flags >> 3) & 7 not in (3, 4) or flags & 7 != 4
            or not 1 <= stratum <= 15 or recv[24:32] != tx):
        raise GateError("NTP_UNSYNCHRONIZED_OR_UNMATCHED")
    t2 = _ntp_value(recv[32:40])
    t3 = _ntp_value(recv[40:48])
    if not wall_sent - 10 < t2 <= t3 < wall_received + 10:
        raise GateError("NTP_INVALID_SERVER_TIMES")
    delay = wall_received - wall_sent - (t3 - t2)
    if delay < -0.02:
        raise GateError("NTP_INVALID_NEGATIVE_DELAY")
    dispersion = int.from_bytes(recv[8:12], "big") / 65536
    return NtpReading(host, ((t2 - wall_sent) + (t3 - wall_received)) / 2, max(0.0, delay), dispersion)


def clock_health(*, query=_ntp_query, hosts=_DEFAULT_NTP_HOSTS, max_offset=1.0):
    """Require two of three responsive peers; any received bad reply blocks.

    The installed operator manifest describes this fixed policy. It cannot
    weaken the ceiling on peer error, uncertainty or disagreement.
    """
    if len(hosts) != 3 or len(set(hosts)) != 3 or not 0 < max_offset <= 1.0:
        raise GateError("NTP_QUORUM_POLICY_INVALID")
    replies = Queue()

    def probe(host):
        try:
            replies.put((host, query(host), None))
        except Exception as exc:
            replies.put((host, None, exc))

    cutoff = monotonic() + _NTP_QUORUM_DEADLINE_SECONDS
    for host in hosts:
        # DNS may block beyond the socket timeout. The coordinator is
        # bounded independently, and its daemon probes own no state.
        Thread(target=probe, args=(host,), daemon=True).start()
    checks = {}
    for _ in hosts:
        try:
            host, measurement, error = replies.get(timeout=max(0.0, cutoff - monotonic()))
        except Empty:
            break
        if isinstance(error, GateError):
            raise GateError(f"NTP_RECEIVED_ANOMALOUS_REPLY:{host}") from error
        if isinstance(error, OSError):
            continue
        if error is not None or not isinstance(measurement, NtpReading):
            raise GateError(f"NTP_READING_INVALID:{host}") from error
        offset, delay, dispersion = (measurement.offset_seconds, measurement.delay_seconds,
                                     measurement.root_dispersion_seconds)
        uncertainty = delay / 2 + dispersion
        if (measurement.host != host or not all(map(math.isfinite, (offset, delay, dispersion)))
                or delay < 0 or dispersion < 0 or uncertainty > _NTP_MAX_UNCERTAINTY_SECONDS
                or abs(offset) + uncertainty > max_offset):
            raise GateError(f"NTP_DRIFT_OR_UNCERTAINTY:{host}")
        checks[host] = measurement
    if len(checks) < 2:
        raise GateError("NTP_QUORUM_UNAVAILABLE")
    offsets = [reading.offset_seconds for reading in checks.values()]
    if max(offsets) - min(offsets) > max_offset / 2:
        raise GateError("NTP_PEERS_DISAGREE")
    return tuple(checks[host] for host in hosts if host in checks)

class TrustedClock:
    """Bound clock freshness with monotonic elapsed time and detect wall steps."""

    def __init__(self):
        self._sample = None

    def __call__(self):
        real, steady = time(), monotonic()
        last = self._sample
        if last is not None and abs((real - last[0]) - (steady - last[1])) > 0.05:
            self._sample = None
            raise GateError("LOCAL_WALL_CLOCK_STEP")
        if last is None or steady - last[1] >= 30:
            clock_health()
            if abs((time() - real) - (monotonic() - steady)) > 0.05:
                self._sample = None
                raise GateError("LOCAL_WALL_CLOCK_STEP")
            self._sample = time(), monotonic()
        return datetime.now(SHANGHAI)


def _verify_signature(public, signature, message):
    if type(public) is not bytes or len(public) != 32 or type(signature) is not bytes or len(signature) != 64:
        raise GateError("TRUSTED_ED25519_IDENTITY_REQUIRED")
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, message)
    except InvalidSignature as exc:
        raise GateError("ED25519_SIGNATURE_REJECTED") from exc


def prepare_release(bundle, *, release_id, signer_id, effective_at, calendar, roster,
                    source_public_key, date_upper, price_basis, sign, trusted_release_keys):
    """Assemble and validate exact canonical bytes, without intake or activation."""
    radar, settlement, _ = bundle.load()
    calendar, roster = radar._session_list(calendar), radar._security_list(roster)
    if (T0_CANDIDATE not in calendar or calendar.index(T0_CANDIDATE) < 272
            or date_upper not in calendar or date_upper <= T0_CANDIDATE
            or type(source_public_key) is not bytes or len(source_public_key) != 32):
        raise GateError("AUTHORIZED_CALENDAR_ROSTER_SOURCE_REQUIRED")
    if not _is_id(release_id) or not _is_id(signer_id):
        raise GateError("RELEASE_IDENTITY_REQUIRED")
    payload = {
        "domain": RELEASE_DOMAIN, "approved_act_id": "ACT-122", "release_authorization_id": release_id,
        "signer_id": signer_id, "source_module_sha256": FROZEN_SOURCES["qgqm_v1_2_d2a_forward_radar.py"][2],
        "T0": T0_CANDIDATE, "effective_at": _clock_time(effective_at).isoformat(),
        "column_whitelist_sha256": COLUMN_SHA256, "volume_unit": "股",
        "trading_calendar_sha256": digest(calendar), "security_roster_sha256": digest(roster),
        "data_source_sha256": sha256(source_public_key).hexdigest(),
        "date_lower": calendar[calendar.index(T0_CANDIDATE) - 272],
        "date_upper": date_upper, "price_basis": price_basis,
    }
    if payload["price_basis"] not in {"RAW_WITH_ADJ_FACTOR_MULTIPLY", "VERIFIED_HFQ"}:
        raise GateError("EXPLICIT_VERIFIED_PRICE_BASIS_REQUIRED")
    if sum(T0_CANDIDATE <= day <= date_upper for day in calendar) < settlement.MIN_LABEL_SESSIONS + settlement.EXIT_OFFSET + 1:
        raise GateError("APPROVED_OBSERVATION_AND_MATURITY_SESSIONS_REQUIRED")
    if _timestamp(payload["effective_at"]) != radar._at_close(T0_CANDIDATE):
        raise GateError("ACT124_EFFECTIVE_AT_MUST_EQUAL_T0_CLOSE")
    raw = canonical(payload)
    assert set(payload) == RELEASE_FIELDS
    signature = sign(raw)
    _verify_signature(trusted_release_keys.get(signer_id), signature, raw)
    cert = radar.ReleaseAuthorization(raw, sha256(raw).hexdigest(), signature)
    # Verify against the approved effective instant, not an assertion that
    # the actual trusted wall clock has reached that instant.
    radar.authorize_real_forward(cert, calendar, roster, source_public_key=source_public_key,
                                 trusted_release_keys=trusted_release_keys, now=effective_at)
    return cert


def release_transport(certificate):
    """Encode losslessly. The envelope deliberately contains no key material."""
    payload = _canonical_object(certificate.payload)
    if set(payload) != RELEASE_FIELDS or sha256(certificate.payload).hexdigest() != certificate.sha256:
        raise GateError("INVALID_STAGED_RELEASE")
    return {"payload_base64": base64.b64encode(certificate.payload).decode("ascii"),
            "payload_sha256": certificate.sha256, "signature_hex": certificate.signature.hex(),
            "approval_lineage": dict(APPROVAL_LINEAGE), "activation_status": "PREPARED_NOT_ACTIVATED"}


@dataclass(frozen=True)
class LedgerBinding:
    project: str
    release_authorization_id: str
    release_sha256: str
    source_bundle_sha256: str
    ledger_id: str

    def validate(self):
        if (self.project != "QGQM/P5.15" or self.source_bundle_sha256 != FROZEN_SOURCE_BUNDLE_SHA256
                or not _is_hash(self.release_sha256)
                or not _is_id(self.release_authorization_id) or not _is_id(self.ledger_id)):
            raise GateError("EXTERNAL_LEDGER_BINDING_INVALID")


@dataclass(frozen=True)
class ExternalRef:
    revision: str | None
    raw: bytes | None
    parent: str | None = None
    parent_raw: bytes | None = None
    grandparent: str | None = None


@dataclass(frozen=True)
class ProviderAttestation:
    remote: str
    ref: str
    immutable_history: bool
    deletion_prevented: bool
    reset_authority_independent: bool
    writer_credential_independent: bool


class GitCasRef:
    """Versioned external storage. The provider conditionally updates the fixed ref."""

    def __init__(self, git_directory, remote, ref, *, fixture_root=None, verify_provider=None):
        chosen = Path(git_directory).resolve(strict=True)
        if not (chosen / "HEAD").is_file() or not (chosen / "objects").is_dir():
            raise GateError("DEDICATED_BARE_GIT_CLIENT_REQUIRED")
        self._directory, self._remote, self._ref = chosen, remote, ref
        self._fixture_root = None
        self._verify_provider = verify_provider
        if fixture_root is not None:
            root = Path(fixture_root).resolve(strict=True)
            provider = Path(remote).resolve(strict=True)
            if (root == provider or not provider.is_relative_to(root) or not chosen.is_relative_to(root)
                    or not ref.startswith("refs/heads/fixture-")):
                raise GateError("REHEARSAL_PROVIDER_SCOPE_INVALID")
            self._fixture_root = root
            self._remote = str(provider)
        elif (remote, ref) != (LIVE_GIT_URL, LIVE_HEAD_REF):
            raise GateError("UNAPPROVED_EXTERNAL_PROVIDER_REFERENCE")

    @property
    def rehearsal_only(self):
        return self._fixture_root is not None

    def probe(self):
        if self.rehearsal_only:
            return "ISOLATED_GIT_PROVIDER_REHEARSAL"
        attestation = self._verify_provider(self._remote, self._ref) if self._verify_provider else None
        required = ProviderAttestation(self._remote, self._ref, True, True, True, True)
        if type(attestation) is not ProviderAttestation or attestation != required:
            raise GateError("EXTERNAL_REF_PROTECTION_AND_INDEPENDENCE_UNVERIFIED")
        return "INDEPENDENT_PROTECTED_PROVIDER_VERIFIED"

    def _git(self, *args, raw=None):
        # Protect the Git subprocess from ambient repository, lazy fetch and
        # credential-display options. SSH uses independently provisioned config.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME="QGQM Trusted Head",
                   GIT_AUTHOR_EMAIL="qgqm-trusted-head@localhost", GIT_COMMITTER_NAME="QGQM Trusted Head",
                   GIT_COMMITTER_EMAIL="qgqm-trusted-head@localhost")
        # The local fixture receive-pack inherits Git command config.
        # Keep its receiver hook enabled while isolating live client hooks.
        hook_config = () if self.rehearsal_only else ("-c", "core.hooksPath=/dev/null")
        proc = subprocess.run(
            ["git", "--git-dir", str(self._directory), *hook_config, "-c",
             "protocol.ext.allow=never", *args], input=raw, capture_output=True, check=False, timeout=30, env=env,
        )
        return proc

    def _checked(self, *args, raw=None):
        proc = self._git(*args, raw=raw)
        if proc.returncode:
            raise GateError("EXTERNAL_GIT_TRANSPORT_OR_UPDATE_REJECTED")
        return proc.stdout

    def _latest_oid(self):
        proc = self._git("ls-remote", "--exit-code", "--refs", self._remote, self._ref)
        if proc.returncode == 2 and proc.stdout == b"":
            return None
        if proc.returncode:
            raise GateError("EXTERNAL_REF_NOT_QUERYABLE")
        fields = proc.stdout.decode("ascii").strip().split("\t")
        if len(fields) != 2 or fields[1] != self._ref or not _REVISION.fullmatch(fields[0]):
            raise GateError("EXTERNAL_REF_NOT_UNIQUE")
        return fields[0]

    def _record(self, oid):
        listing = self._checked("ls-tree", oid).decode("ascii").splitlines()
        if len(listing) != 1 or not re.fullmatch(r"100644 blob [a-f0-9]{40}\tstate.json", listing[0]):
            raise GateError("EXTERNAL_GIT_STATE_TREE_INVALID")
        size = self._checked("cat-file", "-s", f"{oid}:state.json").strip()
        if not size.isdigit() or not 0 < int(size) <= 32_768:
            raise GateError("EXTERNAL_STATE_SIZE_INVALID")
        raw = self._checked("show", f"{oid}:state.json")
        if len(raw) != int(size):
            raise GateError("EXTERNAL_STATE_SIZE_MISMATCH")
        parents = self._checked("show", "-s", "--format=%P", oid).decode().split()
        if len(parents) > 1 or parents and not _REVISION.fullmatch(parents[0]):
            raise GateError("EXTERNAL_GIT_HAS_NONLINEAR_HISTORY")
        return raw, parents[0] if parents else None

    def read(self):
        self.probe()
        rev = self._latest_oid()
        if rev is None:
            return ExternalRef(None, None)
        self._checked("fetch", "--no-tags", "--no-write-fetch-head", self._remote, self._ref)
        if self._latest_oid() != rev:
            raise GateError("EXTERNAL_REF_CHANGED_DURING_READ")
        raw, parent = self._record(rev)
        parent_raw, grandparent = self._record(parent) if parent else (None, None)
        return ExternalRef(rev, raw, parent, parent_raw, grandparent)

    def compare_and_set(self, expected, signed_state):
        """Send a child of the expected provider revision under exact lease."""
        self.probe()
        if expected is not None and not _REVISION.fullmatch(expected):
            raise GateError("EXTERNAL_CAS_EXPECTED_REVISION_INVALID")
        if self._latest_oid() != expected:
            raise GateError("EXTERNAL_CAS_STALE_REVISION")
        blob = self._checked("hash-object", "-w", "--stdin", raw=signed_state).strip()
        tree = self._checked("mktree", raw=b"100644 blob " + blob + b"\tstate.json\n").decode().strip()
        parent = ("-p", expected) if expected else ()
        oid = self._checked("commit-tree", tree, *parent, raw=b"Advance QGQM authenticated journal head\n").decode().strip()
        self._checked("push", "--porcelain", f"--force-with-lease={self._ref}:{expected or ''}",
                      self._remote, f"{oid}:{self._ref}")
        current = self.read()
        if current.revision != oid or current.raw != signed_state or current.parent != expected:
            raise GateError("EXTERNAL_CAS_READBACK_MISMATCH")
        return current


class ExternalJournal:
    """Authenticated latest head plus remote writer fence on one provider ref."""

    _STATE_FIELDS = frozenset(("schema", "binding", "previous_git_revision", "phase", "head",
                               "fence", "signed_at", "operator_identity"))
    _FENCE_FIELDS = frozenset(("fence_id", "acquired_at", "operator_identity"))
    _MESSAGE_DOMAIN = b"QGQM_ACT124_EXTERNAL_STATE_V1\0"

    def __init__(self, provider, binding, *, operator_id, operator_public_keys, sign):
        binding.validate()
        if not _is_id(operator_id) or type(operator_public_keys.get(operator_id)) is not bytes:
            raise GateError("EXTERNAL_OPERATOR_TRUST_REQUIRED")
        self.provider = provider
        self.binding = binding
        self._operator = operator_id
        self._keys = dict(operator_public_keys)
        self._sign = sign

    def _decode(self, raw, parent, now):
        envelope = _canonical_object(raw)
        if set(envelope) != {"state", "signature_hex"} or type(envelope["state"]) is not dict:
            raise GateError("EXTERNAL_SIGNATURE_ENVELOPE_REQUIRED")
        signature_hex = envelope["signature_hex"]
        if type(signature_hex) is not str or not re.fullmatch(r"[a-f0-9]{128}", signature_hex):
            raise GateError("EXTERNAL_SIGNATURE_BAD_ENCODING")
        state = envelope["state"]
        if (set(state) != self._STATE_FIELDS or state["schema"] != "QGQM_V12_EXTERNAL_STATE_1"
                or state["binding"] != asdict(self.binding) or state["previous_git_revision"] != parent
                or state["phase"] not in _PHASES or not _is_id(state["operator_identity"])):
            raise GateError("EXTERNAL_SIGNED_STATE_BINDING_INVALID")
        _verify_signature(self._keys.get(state["operator_identity"]), bytes.fromhex(signature_hex),
                          self._MESSAGE_DOMAIN + canonical(state))
        if _timestamp(state["signed_at"]) > now:
            raise GateError("EXTERNAL_STATE_FROM_FUTURE")
        if state["fence"] is not None:
            fence = state["fence"]
            if (type(fence) is not dict or set(fence) != self._FENCE_FIELDS or not _is_id(fence["fence_id"])
                    or fence["operator_identity"] not in self._keys
                    or _timestamp(fence["acquired_at"]) > _timestamp(state["signed_at"])):
                raise GateError("EXTERNAL_FENCE_INVALID")
        if state["head"] is not None:
            head = state["head"]
            identity = asdict(self.binding)
            if (type(head) is not dict or set(head) != EXTERNAL_HEAD_FIELDS
                    or any(head[k] != v for k, v in identity.items())
                    or type(head["seq"]) is not int or head["seq"] < 1 or not _is_hash(head["digest"])
                    or type(head["external_revision"]) is not int or head["external_revision"] < 1
                    or not _is_id(head["operator_identity"]) or head["operator_identity"] not in self._keys
                    or _timestamp(head["committed_at"]) > _timestamp(state["signed_at"])
                    or (head["previous_external_head"] is not None and not _is_hash(head["previous_external_head"]))):
                raise GateError("EXTERNAL_TRUSTED_HEAD_INVALID")
        return state

    @staticmethod
    def _transition(before, after):
        oldhead = before["head"] if before else None
        oldfence = before["fence"] if before else None
        head, fence = after["head"], after["fence"]
        phase = after["phase"]
        if before and _timestamp(before["signed_at"]) > _timestamp(after["signed_at"]):
            raise GateError("EXTERNAL_REVISION_CLOCK_REVERSED")
        if phase == "begin":
            if oldfence is not None or fence is None or head != oldhead:
                raise GateError("EXTERNAL_FENCE_COMPARE_AND_SET_REJECTED")
            if fence["operator_identity"] != after["operator_identity"] or fence["acquired_at"] != after["signed_at"]:
                raise GateError("EXTERNAL_FENCE_ISSUER_MISMATCH")
        elif phase == "checkpoint":
            if (oldfence is None or fence != oldfence or head is None
                    or head["operator_identity"] != after["operator_identity"]
                    or head["committed_at"] != after["signed_at"]):
                raise GateError("EXTERNAL_CHECKPOINT_REQUIRES_FENCE")
            if oldhead is None:
                if (head["external_revision"], head["previous_external_head"], head["seq"]) != (1, None, 1):
                    raise GateError("INVALID_GENESIS_CHECKPOINT")
            elif (head["external_revision"] != oldhead["external_revision"] + 1
                  or head["previous_external_head"] != digest(oldhead) or head["seq"] <= oldhead["seq"]):
                raise GateError("EXTERNAL_CHECKPOINT_MUST_ADVANCE")
        elif before is None or oldfence is None or fence is not None or head is None or head != oldhead:
            raise GateError("EXTERNAL_FENCE_RELEASE_INVALID")

    def read(self, now):
        now = _clock_time(now)
        actual = self.provider.read()
        if actual.revision is None:
            return actual, None
        state = self._decode(actual.raw, actual.parent, now)
        parent = None
        if actual.parent is not None:
            if actual.parent_raw is None:
                raise GateError("EXTERNAL_PREVIOUS_REVISION_REQUIRED")
            # The current Git commit supplies the parent OID. The parent
            # record signs its own preceding OID; its validated head values
            # are used to reject rollback masquerading as a new commit.
            parent = self._decode(actual.parent_raw, actual.grandparent, now)
        self._transition(parent, state)
        return actual, state

    def _advance(self, actual, state, *, phase, fence, head, now):
        now = _clock_time(now)
        candidate = {"schema": "QGQM_V12_EXTERNAL_STATE_1", "binding": asdict(self.binding),
                     "previous_git_revision": actual.revision, "phase": phase, "fence": fence, "head": head,
                     "signed_at": now.isoformat(), "operator_identity": self._operator}
        self._transition(state, candidate)
        signature = self._sign(self._MESSAGE_DOMAIN + canonical(candidate))
        raw = canonical({"state": candidate, "signature_hex": signature.hex()})
        self._decode(raw, actual.revision, now)
        confirmed = self.provider.compare_and_set(actual.revision, raw)
        if confirmed.raw != raw or confirmed.parent != actual.revision:
            raise GateError("EXTERNAL_SIGNED_READBACK_MISMATCH")
        return confirmed, candidate

    def begin(self, latest, now):
        actual, state = latest
        old_head = state["head"] if state else None
        now = _clock_time(now)
        fence = {"fence_id": secrets.token_hex(16), "acquired_at": now.isoformat(),
                 "operator_identity": self._operator}
        return self._advance(actual, state, phase="begin", fence=fence, head=old_head, now=now)

    def checkpoint(self, lease, new_head, now):
        actual, state = lease
        prior = state["head"]
        now = _clock_time(now)
        head = asdict(self.binding) | {
            "seq": new_head[0], "digest": new_head[1], "external_revision": prior["external_revision"] + 1 if prior else 1,
            "previous_external_head": digest(prior) if prior else None, "committed_at": now.isoformat(),
            "operator_identity": self._operator,
        }
        return self._advance(actual, state, phase="checkpoint", fence=state["fence"], head=head, now=now)

    def end(self, lease, now):
        actual, state = lease
        return self._advance(actual, state, phase="release", fence=None, head=state["head"], now=now)


def _head(state):
    record = state["head"] if state else None
    if record is None:
        raise GateError("EXTERNAL_TRUSTED_HEAD_REQUIRED")
    return record["seq"], record["digest"]


def _fingerprint_file(path):
    info = path.stat(follow_symlinks=False)
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)


class RuntimeSop:
    """Closed-by-default ACT-124 wrapper, with real readiness checks and fixture jobs."""

    _RECOVERY_DOMAIN = b"QGQM_ACT124_EXPLICIT_RECOVERY_V1\0"
    _RECOVERY_FIELDS = {"project", "release_sha256", "source_bundle_sha256", "ledger_id",
                        "expected_ref_revision", "fence_id", "old_head", "target_head", "scope",
                        "authorized_at", "expires_at", "authority_id"}

    def __init__(self, bundle, journal, path, *, integrity_key, trusted_release_keys, source_public_key,
                 clock=None, fixture_root=None, recovery_public_keys=None):
        journal.binding.validate()
        self.bundle = bundle
        self.journal = journal
        self.path = Path(path).absolute()
        if self.path.parent.is_symlink() or self.path.parent.resolve(strict=True) != self.path.parent:
            raise GateError("LEDGER_DIRECTORY_SYMLINK_FORBIDDEN")
        self._store_keys = {"integrity_key": integrity_key, "trusted_release_keys": dict(trusted_release_keys),
                            "source_public_key": source_public_key}
        self._recovery = dict(recovery_public_keys or {})
        self._is_fixture = fixture_root is not None
        if self._is_fixture:
            fixture_root = Path(fixture_root).resolve(strict=True)
            if (not journal.provider.rehearsal_only or not self.path.is_relative_to(fixture_root)
                    or not journal.binding.release_authorization_id.startswith("fixture:")
                    or not journal.binding.ledger_id.startswith("fixture:") or clock is None):
                raise GateError("FIXTURE_RUNTIME_SCOPE_REQUIRED")
        elif journal.provider.rehearsal_only or clock is not None:
            raise GateError("LIVE_PROVIDER_AND_TRUSTED_CLOCK_REQUIRED")
        self._clock = clock if self._is_fixture else TrustedClock()

    def _now(self):
        return _clock_time(self._clock())

    @contextmanager
    def _local_fence(self):
        lock = self.path.with_name(self.path.name + ".writer.lock")
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            stat = os.fstat(fd)
            if stat.st_uid != os.getuid() or stat.st_mode & 0o077 or stat.st_nlink != 1:
                raise GateError("LOCAL_WRITER_LOCK_PERMISSIONS_INVALID")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        except BlockingIOError as exc:
            raise GateError("LOCAL_SINGLE_WRITER_ROLE_ALREADY_HELD") from exc
        finally:
            os.close(fd)

    def _no_market_intake(self):
        if not self._is_fixture:
            raise GateError("ACT124_REAL_INTAKE_NOT_AUTHORIZED")

    def _open(self, store_class, state, now):
        trusted = _head(state)
        return store_class.open(self.path, self.journal.binding.release_sha256, now=now,
                                trusted_head=trusted, **self._store_keys)

    def _normal(self):
        _, _, atomic = self.bundle.load()
        now = self._now()
        latest = self.journal.read(now)
        _, state = latest
        if state and state["fence"] is not None:
            raise GateError("EXTERNAL_FENCE_HELD_EXPLICIT_RECOVERY_REQUIRED")
        store = self._open(atomic.AtomicStore, state, now)
        return store, latest

    def check_startup(self):
        """Normal startup verifies the latest external head before opening SQLite."""
        self.bundle.verify()
        with self._local_fence():
            store, latest = self._normal()
            record = latest[1]["head"]
            verified = store.authenticated_head(now=self._now())
            if verified != (record["seq"], record["digest"]):
                raise GateError("TRUSTED_STORE_HEAD_MISMATCH")
            return {"head": record, "source_bundle_sha256": FROZEN_SOURCE_BUNDLE_SHA256,
                    "real_intake_enabled": False, "isolated_rehearsal": self._is_fixture}

    def genesis(self, scope):
        self._no_market_intake()
        self.bundle.verify()
        with self._local_fence():
            _, _, atomic = self.bundle.load()
            if (scope.authorization_id != self.journal.binding.release_authorization_id
                    or scope.release.sha256 != self.journal.binding.release_sha256):
                raise GateError("GENESIS_SCOPE_BINDING_MISMATCH")
            latest = self.journal.read(self._now())
            if latest[0].revision is not None or os.path.lexists(self.path):
                raise GateError("ONE_TIME_GENESIS_REQUIRED")
            held = self.journal.begin(latest, self._now())
            try:
                store = atomic.AtomicStore.create(self.path, scope, now=self._now(), **self._store_keys)
                new_head = store.authenticated_head(now=self._now())
                advanced = self.journal.checkpoint(held, new_head, self._now())
                self.journal.end(advanced, self._now())
            except Exception as exc:
                raise PendingCheckpoint("GENESIS_INCOMPLETE_EXTERNAL_CONFIRMATION_REQUIRED") from exc
            return advanced[1]["head"]

    def _with_fixture_mutation(self, check, transact):
        self._no_market_intake()
        self.bundle.verify()
        with self._local_fence():
            store, latest = self._normal()
            starting_head = _head(latest[1])
            check(store, self._now())
            held = self.journal.begin(latest, self._now())
            try:
                outcome = transact(store, self._now())
            except Exception:
                # No terminal/label can publish unless the external anchor
                # is verified. On a precise no-op, an anchor-checked release
                # of the lease is safe. An uncertain local commit retains it.
                try:
                    self._open(type(store), held[1], self._now())
                    self.journal.end(held, self._now())
                except Exception:
                    raise PendingCheckpoint("EXTERNAL_CHECKPOINT_REQUIRED_AFTER_UNCERTAIN_LOCAL_COMMIT") from None
                raise
            try:
                new_head = store.authenticated_head(now=self._now())
                advanced = held if new_head == starting_head else self.journal.checkpoint(held, new_head, self._now())
                self.journal.end(advanced, self._now())
            except Exception as exc:
                raise PendingCheckpoint("LOCAL_COMMIT_UNCONFIRMED_PUBLICATION_SUPPRESSED") from exc
            return outcome, advanced[1]["head"]

    def append_fixture(self, scope, label):
        def check(store, now):
            radar, _, _ = self.bundle.load()
            rows = store.restored_observations(now=now)[0]
            if label.as_of_close in {obs["as_of_close"] for obs in rows}:
                raise GateError("PAST_OBSERVATION_CAN_ONLY_BE_RESTORED")
            snapshot = radar.label_payload(scope, label)
            _, entries, _ = radar._require_projection(scope, label.cache)
            radar.verify_label_issue_time(scope, snapshot["as_of_close"], snapshot["planned_entry"],
                                          snapshot["issued_at"], entries, admitted_at=now)

        result, head = self._with_fixture_mutation(check, lambda store, now: store.append_observation(scope, label, now=now))
        return {"snapshot_committed": True, "head": head, "membership": result}

    def restore_observations(self):
        """Restore original immutable observations. There is no rescoring callback."""
        self._no_market_intake()
        self.bundle.verify()
        with self._local_fence():
            store, _ = self._normal()
            return store.restored_observations(now=self._now())

    def settle_fixture(self, scope, cache, settlement_id):
        def check(store, now):
            _, membership = store.restored_observations(now=now)
            if membership is None or membership.settlement_id != settlement_id:
                raise GateError("EXACT_FROZEN_SETTLEMENT_ID_REQUIRED")

        outcome, head = self._with_fixture_mutation(
            check, lambda store, now: store.settle_once(scope, cache, settlement_id, now=now),
        )
        terminal = outcome.payload["status"] != "FROZEN_WAITING_FOR_MATURITY"
        return {"publish": terminal and not outcome.reused_terminal, "head": head,
                "terminal_reused": outcome.reused_terminal,
                "receipt": outcome.payload if terminal and not outcome.reused_terminal else None}

    def _readonly_extension(self, state, now):
        _, _, atomic = self.bundle.load()
        if self.path.is_symlink() or not self.path.is_file():
            raise GateError("EXISTING_LEDGER_REQUIRED_FOR_RECOVERY")
        wal = self.path.with_name(self.path.name + "-wal")
        source_files = [self.path] + ([wal] if os.path.lexists(wal) else [])
        if any(p.is_symlink() or not p.is_file() for p in source_files):
            raise GateError("RECOVERY_LINK_OR_SPECIAL_FILE")
        before = {p: _fingerprint_file(p) for p in source_files}
        # The SQLite reader can create read marks in an SHM file. It may
        # operate only on a task-private copy of the database and its WAL.
        # The original is accessed only by O_RDONLY file reads under both fences.
        with TemporaryDirectory(prefix=".act124-ro-", dir=self.path.parent) as dirname:
            isolated = Path(dirname) / self.path.name
            for path in source_files:
                dest = Path(dirname) / path.name
                with path.open("rb") as src, dest.open("xb") as target:
                    shutil.copyfileobj(src, target)
            if (before != {p: _fingerprint_file(p) for p in source_files}
                    or os.path.lexists(wal) != (wal in source_files)):
                raise GateError("LIVE_LEDGER_CHANGED_DURING_READONLY_COPY")
            reader = atomic.AtomicStore(isolated, self.journal.binding.release_sha256, **self._store_keys)
            reader._trusted_head = _head(state) if state["head"] is not None else None
            conn = sqlite3.connect(isolated.as_uri() + "?mode=ro", uri=True, isolation_level=None)
            try:
                conn.execute("PRAGMA query_only=ON")
                conn.execute("BEGIN")
                restored = reader._recover(conn, now)
            finally:
                conn.close()
        if restored.scope.authorization_id != self.journal.binding.release_authorization_id:
            raise GateError("RECOVERY_RELEASE_IDENTITY_MISMATCH")
        old = reader._trusted_head
        if old is None:
            if restored.head[0] != 1:
                raise GateError("RECOVERY_UNANCHORED_GENESIS_NOT_EXACT")
            action = "ANCHOR_EXISTING_GENESIS"
        elif restored.head == old:
            action = "CLEAR_ALREADY_CONFIRMED_FENCE"
        elif restored.head[0] > old[0]:
            action = "ADVANCE_AUTHENTICATED_EXTENSION"
        else:
            raise GateError("RECOVERY_NOT_AN_AUTHENTICATED_EXTENSION")
        return {"old_head": list(old) if old else None, "target_head": list(restored.head), "scope": action}

    def _proof(self):
        latest = self.journal.read(self._now())
        actual, state = latest
        if state is None or state["fence"] is None:
            raise GateError("EXPLICIT_RECOVERY_REQUIRES_RETAINED_EXTERNAL_FENCE")
        binding = self.journal.binding
        proof = {"project": binding.project, "release_sha256": binding.release_sha256,
                 "source_bundle_sha256": FROZEN_SOURCE_BUNDLE_SHA256, "ledger_id": binding.ledger_id,
                 "expected_ref_revision": actual.revision, "fence_id": state["fence"]["fence_id"]}
        return latest, proof | self._readonly_extension(state, self._now())

    def inspect_fixture_recovery(self):
        """Verify a retained fenced suffix without any remote or original DB write."""
        self._no_market_intake()
        self.bundle.verify()
        with self._local_fence():
            _, proof = self._proof()
            return proof

    def recover_fixture(self, authorization_raw, signature):
        self._no_market_intake()
        self.bundle.verify()
        with self._local_fence():
            grant = _canonical_object(authorization_raw)
            if set(grant) != self._RECOVERY_FIELDS or not _is_id(grant["authority_id"]):
                raise GateError("EXPLICIT_RECOVERY_AUTHORIZATION_REQUIRED")
            public = self._recovery.get(grant["authority_id"])
            if public is not None and public in self.journal._keys.values():
                raise GateError("RECOVERY_SIGNATURE_MUST_USE_SEPARATE_AUTHORITY")
            _verify_signature(public, signature, self._RECOVERY_DOMAIN + authorization_raw)
            signed, expiry, now = _timestamp(grant["authorized_at"]), _timestamp(grant["expires_at"]), self._now()
            if not signed <= now <= expiry or (expiry - signed).total_seconds() > 900:
                raise GateError("RECOVERY_AUTHORIZATION_EXPIRED_OR_FUTURE")
            latest, proof = self._proof()
            if any(grant[key] != value for key, value in proof.items()):
                raise GateError("RECOVERY_AUTHORIZATION_NOT_BOUND_TO_EXACT_HEAD")
            if proof["scope"] != "CLEAR_ALREADY_CONFIRMED_FENCE":
                latest = self.journal.checkpoint(latest, tuple(proof["target_head"]), self._now())
            confirmed = self.journal.end(latest, self._now())
            reopened, _ = self._normal()
            if list(reopened.authenticated_head(now=self._now())) != proof["target_head"]:
                raise GateError("RECOVERY_POST_CAS_EXACT_TRUSTED_REOPEN_FAILED")
            return {"status": "AUTHORIZED_RECOVERY_CONFIRMED", "head": confirmed[1]["head"],
                    "output_republished": False, "labels_regenerated": False}


def main():
    # The downloadable runner has no credential or market data inputs.
    # Repository tests use only fixed, fabricated fixture credentials and rows.
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-source-bundle", type=Path, required=True)
    args = parser.parse_args()
    manifest = verify_bundle(args.verify_source_bundle)
    print(canonical({"source_bundle_sha256": FROZEN_SOURCE_BUNDLE_SHA256,
                     "files": manifest, **GOVERNANCE}).decode("utf-8"))


if __name__ == "__main__":
    main()
