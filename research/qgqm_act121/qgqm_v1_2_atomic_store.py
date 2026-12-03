"""V1.2 authenticated append-only SQLite ledger and durable settlement CAS.

The writer key is supplied by the operator and is never stored in SQLite.
The database does not retain market payloads. A separately authorized Reader
can reconstruct quotes from signed source packets, which must match the stored
prefix before settlement. Creation and reopening are deliberately distinct.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import sqlite3

if __package__:
    from . import qgqm_v1_2_d2a_forward_radar as radar
    from . import qgqm_v1_2_forward_settlement as settlement
else:
    import qgqm_v1_2_d2a_forward_radar as radar
    import qgqm_v1_2_forward_settlement as settlement


_ZERO = "0" * 64
_SCHEMA = (
    "CREATE TABLE journal(seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, payload BLOB NOT NULL, "
    "prev TEXT NOT NULL, digest TEXT UNIQUE NOT NULL, auth TEXT NOT NULL)",
    "CREATE TABLE journal_head(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
    "seq INTEGER NOT NULL, digest TEXT NOT NULL, auth TEXT NOT NULL)",
    "CREATE TABLE settlements(settlement_id TEXT PRIMARY KEY, seq INTEGER UNIQUE NOT NULL "
    "REFERENCES journal(seq))",
    "CREATE TRIGGER journal_no_update BEFORE UPDATE ON journal BEGIN SELECT RAISE(ABORT,'append-only journal'); END",
    "CREATE TRIGGER journal_no_delete BEFORE DELETE ON journal BEGIN SELECT RAISE(ABORT,'append-only journal'); END",
    "CREATE TRIGGER settlement_no_update BEFORE UPDATE ON settlements BEGIN SELECT RAISE(ABORT,'immutable settlement'); END",
    "CREATE TRIGGER settlement_no_delete BEFORE DELETE ON settlements BEGIN SELECT RAISE(ABORT,'immutable settlement'); END",
)


@dataclass(slots=True)
class _State:
    scope: object
    head: tuple
    sources: list
    snapshots: list
    event_days: tuple
    membership: object
    terminal: object


@dataclass(frozen=True, slots=True)
class DurableOutcome:
    payload: dict
    reused_terminal: bool


def _enc(value):
    return radar.v1.frozen_json(value)


def _same(left, right):
    return _enc(left) == _enc(right)


def _check_terminal_shape(result, final_id, domain, t0):
    states = (settlement.FALSIFIED, settlement.NOT_FALSIFIED, settlement.PAIR_UNDEFINED, settlement.BOOTSTRAP_PAUSED)
    return (result["membership"][3] == final_id and result["status"] in states
            and result["production_allowed"] is result["buy_gate_updated"] is result["orders_sent"] is False
            and result["runtime_allowed"] is True and result["synthetic_only"] is False
            and result["formally_settled"] is (result["status"] in states[:2])
            and domain == radar.AUTHORIZED_FORWARD and result["T0"] == t0)


class AtomicStore:
    """One release, one append-only observation stream, one terminal settlement.

    The durable formal result exists only after the SQLite transaction commits.
    A process interrupted before commit may recompute the pure calculation, but
    cannot publish a second formal result. To detect full database rollback or
    replacement, a caller may supply a separately trusted journal head on open.
    """

    def __init__(self, path, expected_release_sha256, *, integrity_key, trusted_release_keys, source_public_key):
        if type(integrity_key) is not bytes or len(integrity_key) < 32:
            raise ValueError("OUT_OF_BAND_STORE_INTEGRITY_KEY_REQUIRED")
        radar.v1._digest(expected_release_sha256)
        self._path = Path(path).absolute()
        if self._path.is_symlink():
            raise ValueError("STORE_SYMLINK_FORBIDDEN")
        self._release_sha = expected_release_sha256
        self._key = integrity_key
        self._trust = dict(trusted_release_keys)
        self._source_key = source_public_key
        self._trusted_head = None

    @classmethod
    def create(cls, path, scope, *, integrity_key, trusted_release_keys, source_public_key, now):
        """Create exactly once at a new path; never reset a previously opened ledger."""
        radar._scope_required(scope)
        if scope.domain != radar.AUTHORIZED_FORWARD:
            raise PermissionError("AUTHENTICATED_REAL_DOMAIN_RELEASE_REQUIRED_FOR_STORE")
        obj = cls(path, scope.authenticated_manifest_sha256, integrity_key=integrity_key,
                  trusted_release_keys=trusted_release_keys, source_public_key=source_public_key)
        certified = radar.authorize_real_forward(scope.release, scope.calendar, scope.ids,
                                                 trusted_release_keys=obj._trust,
                                                 source_public_key=obj._source_key, now=now)
        obj._check_scope(scope, certified)
        fd = os.open(obj._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        certificate = scope.release
        # Preserve an interrupted creation as a failed store, never silently recreate it.
        with obj._transaction(create=True) as db:
            for command in _SCHEMA:
                db.execute(command)
            db.execute("INSERT INTO journal_head VALUES(1,0,?,?)", (_ZERO, obj._head_auth(0, _ZERO)))
            obj._append(db, (0, _ZERO), "release",
                        {"raw": certificate.payload.hex(), "sha256": certificate.sha256,
                         "signature": certificate.signature.hex(), "calendar": scope.calendar, "ids": scope.ids})
        return obj

    @classmethod
    def open(cls, path, expected_release_sha256, *, integrity_key, trusted_release_keys,
             source_public_key, now, trusted_head=None):
        """Revalidate an existing ledger and optionally require an out-of-band head."""
        obj = cls(path, expected_release_sha256, integrity_key=integrity_key,
                  trusted_release_keys=trusted_release_keys, source_public_key=source_public_key)
        with obj._transaction() as db:
            state = obj._recover(db, now)
            if trusted_head is not None and tuple(trusted_head) != state.head:
                raise PermissionError("TRUSTED_STORE_HEAD_MISMATCH")
            obj._trusted_head = state.head
        return obj

    @contextmanager
    def _transaction(self, *, create=False):
        if not self._path.is_file() or self._path.is_symlink() or not create and not self._path.stat().st_size:
            raise FileNotFoundError("EXISTING_NONEMPTY_LEDGER_REQUIRED")
        db = sqlite3.connect(self._path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=15)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if create:
                db.execute("PRAGMA journal_mode=WAL")
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise ValueError("WAL_LEDGER_REQUIRED")
            db.execute("PRAGMA synchronous=FULL")
            if db.execute("PRAGMA synchronous").fetchone()[0] != 2:
                raise ValueError("SQLITE_FULL_DURABILITY_REQUIRED")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        finally:
            db.close()

    def _mac(self, *fields):
        return hmac.new(self._key, _enc(("QGQM_V12_SQLITE_LEDGER", self._release_sha, *fields)), sha256).hexdigest()

    def _head_auth(self, seq, digest):
        return self._mac("head", seq, digest)

    def _append(self, db, head, kind, obj):
        old_seq, prev = head
        seq = old_seq + 1
        raw = _enc(obj)
        digest = radar.v1.content_hash((seq, kind, prev, sha256(raw).hexdigest()))
        auth = self._mac("record", seq, digest)
        db.execute("INSERT INTO journal VALUES(?,?,?,?,?,?)", (seq, kind, raw, prev, digest, auth))
        changed = db.execute("UPDATE journal_head SET seq=?,digest=?,auth=? WHERE singleton=1 AND seq=? AND digest=?",
                             (seq, digest, self._head_auth(seq, digest), old_seq, prev))
        if changed.rowcount != 1:
            raise ValueError("APPEND_HEAD_COMPARE_AND_SET_FAILED")
        return seq, digest

    @staticmethod
    def _check_scope(scope, restored):
        radar._scope_required(scope)
        if scope.domain != radar.AUTHORIZED_FORWARD or radar._real_scope_identity(scope) != radar._real_scope_identity(restored):
            raise PermissionError("LEDGER_RELEASE_SCOPE_MISMATCH")

    def _recover(self, db, now):
        head = db.execute("SELECT seq,digest,auth FROM journal_head WHERE singleton=1").fetchone()
        if head is None or not hmac.compare_digest(head[2], self._head_auth(*head[:2])):
            raise PermissionError("LEDGER_HEAD_AUTHENTICATION_FAILED")
        state = _State(None, (0, _ZERO), [], [], (), None, None)
        indices = []
        trusted_prefix_seen = self._trusted_head is None
        for seq, kind, raw, prev, digest, auth in db.execute("SELECT * FROM journal ORDER BY seq"):
            expected = radar.v1.content_hash((seq, kind, prev, sha256(raw).hexdigest()))
            if (seq != state.head[0] + 1 or prev != state.head[1] or digest != expected
                    or not hmac.compare_digest(auth, self._mac("record", seq, digest))):
                raise PermissionError("LEDGER_RECORD_AUTHENTICATION_FAILED")
            state.head = seq, digest
            trusted_prefix_seen = trusted_prefix_seen or state.head == self._trusted_head
            payload = json.loads(raw)
            if _enc(payload) != raw:
                raise ValueError("NONCANONICAL_LEDGER_RECORD")
            if seq == 1:
                if kind != "release" or payload["sha256"] != self._release_sha:
                    raise PermissionError("LEDGER_RELEASE_IDENTITY_MISMATCH")
                cert = radar.ReleaseAuthorization(bytes.fromhex(payload["raw"]), payload["sha256"],
                                                  bytes.fromhex(payload["signature"]))
                state.scope = radar.authorize_real_forward(cert, payload["calendar"], payload["ids"],
                                                          trusted_release_keys=self._trust,
                                                          source_public_key=self._source_key, now=now)
            elif state.terminal is not None:
                raise ValueError("LEDGER_DATA_AFTER_TERMINAL")
            elif kind == "sources":
                for proof in payload:
                    self._check_next_source(state, proof, now)
            elif kind == "observation":
                admitted_at = radar.v1._timestamp(payload["admitted_at"])
                if admitted_at > radar._timepoint(now):
                    raise PermissionError("OBSERVATION_ADMISSION_AFTER_RECOVERY_CLOCK")
                self._observe(state, payload["snapshot"], admitted_at)
                if payload["observation_count"] != len(state.snapshots) or not _same(
                        payload["frozen_membership"], state.membership):
                    raise ValueError("PERSISTED_FREEZE_OR_OBSERVATION_COUNT_MISMATCH")
            elif kind == "settlement":
                if state.membership is None or payload["settlement_id"] != state.membership.settlement_id:
                    raise ValueError("TERMINAL_SETTLEMENT_ID_MISMATCH")
                result = payload["result"]
                if not _check_terminal_shape(result, state.membership.settlement_id, state.scope.domain,
                                             state.scope.calendar[state.scope.t0]):
                    raise ValueError("TERMINAL_SETTLEMENT_GOVERNANCE_MISMATCH")
                if list(payload["sources_through"]) != list(state.sources[-1][:2]):
                    raise ValueError("TERMINAL_SOURCE_PREFIX_MISMATCH")
                state.terminal = result
                indices.append((payload["settlement_id"], seq))
            else:
                raise ValueError("UNKNOWN_OR_MISPLACED_LEDGER_RECORD")
        if not trusted_prefix_seen:
            raise PermissionError("TRUSTED_STORE_HEAD_MISMATCH")
        if state.scope is None or state.head != head[:2]:
            raise PermissionError("LEDGER_TAIL_MISSING_OR_REORDERED")
        if list(db.execute("SELECT settlement_id,seq FROM settlements ORDER BY seq")) != indices:
            raise PermissionError("LEDGER_SETTLEMENT_CAS_INDEX_MISMATCH")
        return state

    @staticmethod
    def _check_next_source(state, entry, now):
        scope = state.scope
        at = scope.first + len(state.sources)
        if at > scope.last or entry[0] != scope.calendar[at]:
            raise ValueError("NONCONTIGUOUS_OR_DUPLICATE_SOURCE_ENTRY")
        state.sources.append(radar.verify_source_entry(scope, entry, now=now))

    @staticmethod
    def _observe(state, snapshot, admitted_at):
        if state.membership is not None:
            raise ValueError("FROZEN_MEMBERSHIP_CANNOT_APPEND")
        scope = state.scope
        at = scope.t0 + len(state.snapshots)
        count = snapshot["source_count"]
        if type(count) is not int or not 0 <= count == len(state.sources):
            raise ValueError("LABEL_SOURCE_PREFIX_MISMATCH")
        as_of = scope.calendar[at]
        last = state.sources[-1][0] if count else None
        if last is not None and last > as_of or snapshot["rows"] and last != as_of:
            raise ValueError("LABEL_PROJECTION_MUST_END_AT_AS_OF_CLOSE")
        projection = radar.v1.content_hash((radar.SOURCE_SHA256, scope.authenticated_manifest_sha256, state.sources))
        if projection != snapshot["projection_sha256"]:
            raise PermissionError("PERSISTED_PROJECTION_SHA_MISMATCH")
        radar.verify_label_issue_time(scope, snapshot["as_of_close"], snapshot["planned_entry"],
                                      snapshot["issued_at"], state.sources, admitted_at=admitted_at)
        identity = radar._label_identity(scope, snapshot["status"], snapshot["as_of_close"],
                                         snapshot["planned_entry"], projection, snapshot["issued_at"])
        provenance = radar.v1.content_hash((radar.SOURCE_SHA256, scope.authenticated_manifest_sha256, identity,
                                            sha256(_enc(snapshot["rows"])).hexdigest(),
                                            sha256(_enc(snapshot["ledger"])).hexdigest()))
        if provenance != snapshot["label_provenance_sha256"]:
            raise PermissionError("PERSISTED_LABEL_SHA_MISMATCH")
        event = settlement.event_from_snapshot(scope, snapshot, at)
        state.snapshots.append(snapshot)
        if event is not None:
            state.event_days = (*state.event_days, event)
        state.membership = settlement.freeze_membership(scope, len(state.snapshots), state.event_days)

    def _append_new_sources(self, db, state, entries, now):
        before = len(state.sources)
        if not _same(entries[:before], state.sources):
            raise PermissionError("SOURCE_PREFIX_DIVERGES_FROM_PERSISTED_DIGESTS")
        new = entries[before:]
        for entry in new:
            self._check_next_source(state, entry, now)
        if new:
            state.head = self._append(db, state.head, "sources", new)

    def reopen_scope(self, *, now):
        """Reissue scope identity from persisted signed bytes after independent verification."""
        with self._transaction() as db:
            return self._recover(db, now).scope

    def authenticated_head(self, *, now):
        with self._transaction() as db:
            return self._recover(db, now).head

    def restored_observations(self, *, now):
        """Read original snapshot values after proof verification; no score rerun or row rewrite."""
        with self._transaction() as db:
            state = self._recover(db, now)
            return tuple(state.snapshots), state.membership

    def append_observation(self, scope, preview, *, now):
        """Append source provenance and label in the same atomic transaction."""
        snapshot = radar.label_payload(scope, preview)
        _, entries, _ = radar._require_projection(scope, preview.cache)
        radar.verify_label_issue_time(scope, snapshot["as_of_close"], snapshot["planned_entry"],
                                      snapshot["issued_at"], entries, admitted_at=now)
        with self._transaction() as db:
            state = self._recover(db, now)
            self._check_scope(scope, state.scope)
            if state.membership is not None or state.terminal is not None:
                raise ValueError("FROZEN_MEMBERSHIP_CANNOT_APPEND")
            self._append_new_sources(db, state, entries, now)
            self._observe(state, snapshot, now)
            payload = {"observation_count": len(state.snapshots), "snapshot": snapshot,
                       "frozen_membership": state.membership, "admitted_at": now.isoformat()}
            # Store the explicit frozen count and membership in the same observation record.
            state.head = self._append(db, state.head, "observation", payload)
            return state.membership

    def settle_once(self, scope, cache, settlement_id, *, now):
        """Only one terminal result per ID, including across separate processes."""
        with self._transaction() as db:
            state = self._recover(db, now)
            self._check_scope(scope, state.scope)
            if state.membership is None or settlement_id != state.membership.settlement_id:
                raise ValueError("EXACT_FROZEN_SETTLEMENT_ID_REQUIRED")
            if state.terminal is not None:
                return DurableOutcome(state.terminal, True)
            _, entries, _ = radar._require_projection(scope, cache)
            self._append_new_sources(db, state, entries, now)
            result = settlement._settle_membership(scope, state.membership, cache)
            payload = json.loads(_enc(asdict(result)))
            if result.status == "FROZEN_WAITING_FOR_MATURITY":
                return DurableOutcome(payload, False)
            if not _check_terminal_shape(payload, settlement_id, scope.domain, scope.calendar[scope.t0]):
                raise ValueError("TERMINAL_SETTLEMENT_GOVERNANCE_MISMATCH")
            seq, _ = self._append(db, state.head, "settlement",
                                  {"settlement_id": settlement_id, "result": payload,
                                   "sources_through": state.sources[-1][:2]})
            db.execute("INSERT INTO settlements VALUES(?,?)", (settlement_id, seq))
            return DurableOutcome(payload, False)


submit_order = update_buy_gate = write_production = radar.submit_order
