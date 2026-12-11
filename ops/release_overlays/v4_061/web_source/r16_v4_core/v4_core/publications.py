"""Immutable native owner products committed through a shared manifest."""
from collections import OrderedDict
from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock

from v4_core.composite_manifest import (
    PUBLICATION_KEY, CompositeManifests, CompositeSnapshot, PublicationUnavailable, read_json_file, sealed_file_identity,
)
from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import (
    EXECUTION_MODES, HOURLY_RESEARCH_SLOTS, NATIVE_OWNER, PRODUCTS, SAFE, SHA256, ZONE, aware_timestamp, timestamp,
)
from v4_core.read_cache import ReadCache
from v4_core.runner.a_daily_verified_backfill import (
    BACKFILL_ROLE, require_trusted_backfill_pin, verify_managed_backfill_reference,
)
from v4_core.runner.native_d1 import PREPARED_MODE, STAGE7_CARRY_SCHEMA
from v4_core.runner.state import json_bytes, publish_json


class _FrozenDict(dict):
    __slots__ = ()

    def _deny(self, *_args, **_kwargs):
        raise TypeError("Verified publication is immutable")

    __setitem__ = __delitem__ = __ior__ = clear = pop = popitem = setdefault = update = _deny

    def __deepcopy__(self, memo):
        from copy import deepcopy

        return deepcopy(dict(self), memo)


class _FrozenList(list):
    __slots__ = ()

    def _deny(self, *_args, **_kwargs):
        raise TypeError("Verified publication is immutable")

    __setitem__ = __delitem__ = __iadd__ = __imul__ = append = clear = extend = insert = pop = remove = reverse = sort = _deny

    def __deepcopy__(self, memo):
        from copy import deepcopy

        return deepcopy(list(self), memo)


def freeze_json(value):
    """Keep established JSON dict/list contracts while sharing read-only values."""
    if isinstance(value, (_FrozenDict, _FrozenList)):
        return value
    if isinstance(value, dict):
        return _freeze_json_object(value)
    if isinstance(value, list):
        return _FrozenList(freeze_json(item) for item in value)
    if isinstance(value, tuple):
        return tuple(freeze_json(item) for item in value)
    return value


def _freeze_json_object(value):
    return _FrozenDict((key, freeze_json(item)) for key, item in value.items())


class _SealedRecord(_FrozenDict):
    __slots__ = ("file_sha256",)

    def __init__(self, value, file_sha256):
        super().__init__((key, freeze_json(item)) for key, item in value.items())
        object.__setattr__(self, "file_sha256", file_sha256)

    __setattr__ = _FrozenDict._deny


def verified_record_file_sha256(record) -> str | None:
    return record.file_sha256 if isinstance(record, _SealedRecord) else None


@dataclass
class PublicationCommit:
    publication_id: str | None


@dataclass
class _Transaction:
    root: Path
    base: CompositeSnapshot | None
    initial: dict[str, str]
    references: dict[str, str]


_TRANSACTION = ContextVar("native_publication_transaction", default=None)
_VERIFIED_RECORD_HASH_LIMIT = 128


def _canonical_record_hashes(record: dict) -> tuple[str, str]:
    """Hash both original JSON encodings without materializing the owner payload."""
    field = "publication_id"
    if field not in record:
        raise KeyError(field)
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, allow_nan=False)
    body, file = sha256(b"{"), sha256(b"{")
    body_separator = file_separator = b""
    for key in sorted(record):
        file.update(file_separator)
        file_separator = b", "
        if key == field:
            digests = (file,)
        else:
            body.update(body_separator)
            body_separator = b", "
            digests = (body, file)
        member = (encoder.encode(key) + ": ").encode("utf-8")
        for digest in digests:
            digest.update(member)
        for chunk in encoder.iterencode(record[key]):
            encoded = chunk.encode("utf-8")
            for digest in digests:
                digest.update(encoded)
    body.update(b"}\n")
    file.update(b"}\n")
    return body.hexdigest(), file.hexdigest()

def _a_backfill_reference(payload):
    refs = payload.get("source_refs")
    return refs.get(BACKFILL_ROLE) if isinstance(refs, dict) else None


def _publication_instant(value, day, kind, slot, mode, payload, executed_at=None):
    if (reference := _a_backfill_reference(payload)) is not None:
        observed = aware_timestamp(value)
        execution = aware_timestamp(executed_at)
        if ((kind, slot, mode) != ("workbench", "daily", "BACKFILL")
                or payload.get("schema") != "v4.native_workbench_day.v1"
                or reference.get("source_date") != day or reference.get("execution_mode") != mode
                or not SHA256.fullmatch(str(payload.get("calendar_sha256", "")))
                or observed.date().isoformat() < day or observed > execution or execution > datetime.now(ZONE)
                or aware_timestamp(reference.get("observed_at")) > observed):
            raise ValueError("WORKBENCH_VERIFIED_BACKFILL_PUBLICATION_CLOCK_INVALID")
        require_trusted_backfill_pin(day, reference.get("sha256"))
        return observed
    if mode == PREPARED_MODE:
        observed = aware_timestamp(value)
        prior_day = observed.date().isoformat() < day
        d1 = (kind, slot) == ("pool", "d1") and (prior_day or (
            observed < timestamp(f"{day}T09:25:00+08:00", day)
            and observed.date().isoformat() == day
            and type(payload.get("owner_source_generation")) is int
            and payload["owner_source_generation"] > 0
            and all(SHA256.fullmatch(str(payload.get(key, ""))) for key in (
                "owner_source_sha256", "owner_drop_sha256", "calendar_sha256"))
            and aware_timestamp(payload.get("owner_source_observed_at")) <=
                aware_timestamp(payload.get("owner_source_admitted_at")) <= observed
        ))
        stage7 = prior_day and (
            (kind, slot) == ("pool", "d1_stage7") and payload.get("schema") == STAGE7_CARRY_SCHEMA
            and payload.get("signal_date") == observed.date().isoformat()
        )
        if (not (d1 or stage7)
                or payload.get("target_date") != day
                or aware_timestamp(payload.get("prepared_evidence_asof")) != observed):
            raise ValueError("NATIVE_D1_PREPARED_PUBLICATION_SCOPE_INVALID")
        return observed
    if mode not in EXECUTION_MODES:
        raise ValueError("NATIVE_PUBLICATION_PROVENANCE_INVALID")
    return timestamp(value, day)


class NativePublications:
    def __init__(self, data_dir: Path, logs_dir: Path):
        self.root = data_dir.resolve()
        self.logs = logs_dir.resolve()
        self.manifests = CompositeManifests(self.root, self.logs)
        self._verified_record_hashes: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._verified_record_hashes_lock = Lock()
        self._cache_reads = False
        self._record_cache = None
        self._projection_cache = None

    def enable_read_only_cache(self, *, record_budget_bytes: int = 40 * 1024**2,
                               record_cache: ReadCache | None = None, projection_cache: ReadCache | None = None):
        self._record_cache = record_cache or ReadCache(
            budget_bytes=record_budget_bytes, entry_bytes=16 * 1024**2, max_entries=40,
        )
        self._projection_cache = projection_cache or ReadCache(
            budget_bytes=8 * 1024**2, entry_bytes=2 * 1024**2, max_entries=256,
        )
        self._cache_reads = True

    def read_cache_stats(self):
        return {"record": self._record_cache.stats(), "projection": self._projection_cache.stats(),
                "composite": self.manifests.read_cache_stats()}

    @staticmethod
    def _scope(day: str, kind: str, slot: str) -> Path:
        if kind not in PRODUCTS or not PUBLICATION_KEY.fullmatch(slot):
            raise ValueError("NATIVE_PUBLICATION_SCOPE_INVALID")
        return Path("publications") / trade_date(day) / kind / slot

    def _transaction(self) -> _Transaction | None:
        active = _TRANSACTION.get()
        return active if active is not None and active.root == self.root else None

    def _legacy_pin(self, scope: Path) -> str | None:
        pointer = self.root / scope / "active.json"
        if not pointer.exists() and not pointer.is_symlink():
            return None
        payload, _ = read_json_file(self.root, pointer)
        digest = payload.get("publication_id")
        if set(payload) != {"publication_id"} or not self._read_record(scope, digest):
            raise PublicationUnavailable("ACTIVE_NATIVE_PUBLICATION_BINDING_INVALID")
        return digest

    def _legacy_refs(self, day: str | None = None) -> dict[str, str]:
        """Read verified current bindings from a pre-manifest release for migration."""
        root = self.root / "publications"
        if root.resolve() != root:
            raise PublicationUnavailable("NATIVE_PUBLICATION_READ_ESCAPES_ROOT")
        if not root.exists():
            return {}
        partitions = [root / day] if day is not None else sorted(root.iterdir())
        refs = {}
        for partition in partitions:
            try:
                matching = trade_date(partition.name) == partition.name
            except ValueError:
                continue
            if not matching or not partition.is_dir():
                continue
            for kind in sorted(PRODUCTS):
                directory = partition / kind
                if directory.resolve() != directory:
                    raise PublicationUnavailable("NATIVE_PUBLICATION_READ_ESCAPES_ROOT")
                if not directory.is_dir():
                    continue
                for subdir in sorted(directory.iterdir()):
                    if not PUBLICATION_KEY.fullmatch(subdir.name):
                        continue
                    scope = self._scope(partition.name, kind, subdir.name)
                    if digest := self._legacy_pin(scope):
                        refs[scope.relative_to("publications").as_posix()] = digest
        return refs

    @contextmanager
    def transaction(self, *, migrate_legacy: bool = False):
        """Bind a producer batch to one starting commit and one final pointer move."""
        if _TRANSACTION.get() is not None:
            raise PublicationUnavailable("NATIVE_PUBLICATION_NESTED_TRANSACTION")
        head = self.manifests.active()
        initial = dict(head.references) if head else self._legacy_refs()
        state = _Transaction(self.root, head, initial, dict(initial))
        result = PublicationCommit(head.publication_id if head else None)
        token = _TRANSACTION.set(state)
        try:
            yield result
            if state.references != state.initial or (migrate_legacy and head is None and initial):
                committed = self.manifests.commit(head, state.references,
                                                 verify_bootstrap=lambda: self._legacy_refs() == initial)
                result.publication_id = committed.publication_id
        finally:
            _TRANSACTION.reset(token)

    def records(self, day: str, *, publication_id: str | None = None) -> tuple[str | None, list[dict]]:
        head, records = self.snapshot_records(day, publication_id=publication_id)
        return head.publication_id if head else None, records

    def snapshot_records(
        self, day: str, *, publication_id: str | None = None, kinds: frozenset[str] | None = None,
        include_bindings: bool = True, snapshot: CompositeSnapshot | None = None,
        binding_slots: frozenset[tuple[str, str]] = frozenset(),
        project_research_news: bool = False,
    ) -> tuple[CompositeSnapshot | None, list[dict]]:
        """Read every product for a date through one committed manifest pin."""
        day = trade_date(day)
        head = snapshot
        if head is not None and publication_id is not None and head.publication_id != publication_id:
            raise PublicationUnavailable("NATIVE_COMPOSITE_PIN_UNAVAILABLE")
        if head is None:
            head = self.manifests.resolve(publication_id) if publication_id is not None else self.manifests.active()
        refs = head.references if head else self._legacy_refs(day)
        records = []
        date_bound = False
        for key, digest in sorted(refs.items()):
            if not key.startswith(day + "/"):
                continue
            date_bound = True
            scope = Path("publications") / key
            kind, slot = scope.parts[2:]
            if (kind, slot) not in binding_slots and (kinds is None or kind in kinds):
                if project_research_news and kind == "research" and slot in HOURLY_RESEARCH_SLOTS:
                    value = self._read_projection(scope, digest, "stage_research_news")
                else:
                    value = self._read_record(scope, digest)
            elif include_bindings:
                value = self._read_projection(scope, digest, "binding")
            else:
                continue
            if value is None:
                raise PublicationUnavailable("NATIVE_COMPOSITE_PRODUCT_INVALID")
            records.append(value)
        if publication_id is not None and not date_bound:
            raise PublicationUnavailable("NATIVE_COMPOSITE_DATE_UNBOUND")
        return head, records

    def read_pinned(self, snapshot: CompositeSnapshot, day: str, kind: str, slot: str) -> dict | None:
        """Read only the owner currently bound inside an already captured commit."""
        scope = self._scope(day, kind, slot)
        digest = snapshot.references.get(scope.relative_to("publications").as_posix())
        if digest is None:
            return None
        if (record := self._read_record(scope, digest)) is None:
            raise PublicationUnavailable("NATIVE_COMPOSITE_PRODUCT_INVALID")
        return record

    def workbench_names(self, snapshot: CompositeSnapshot, day: str) -> dict | None:
        scope = self._scope(day, "workbench", "daily")
        digest = snapshot.references.get(scope.relative_to("publications").as_posix())
        return self._read_projection(scope, digest, "workbench_names") if digest else None

    def _read_projection(self, scope: Path, digest: str, projection: str) -> dict | None:
        path = self.root / scope / f"{digest}.json"
        key = (scope, digest, projection)
        try:
            identity = sealed_file_identity(self.root, path)
            if self._cache_reads:
                cached = self._projection_cache.get(key, identity)
                if cached is not None:
                    return cached
            record = self._read_record(scope, digest, keep_payload=False)
            if record is None:
                return None
            if projection in {"binding", "stage_research_news"}:
                value = {field: item for field, item in record.items() if field != "payload"}
                if projection == "stage_research_news":
                    payload = record["payload"]
                    value["payload"] = {key: payload[key] for key in ("market_articles",) if key in payload}
            else:
                payload = record["payload"]
                if (payload.get("schema") != "v4.native_workbench_day.v1"
                        or not isinstance(payload.get("security_names"), dict)):
                    return None
                value = {"publication_id": digest, "observation_date": payload.get("observation_date"),
                         "names": payload["security_names"],
                         "master_sha256": payload["source_refs"]["security_master"]["sha256"]}
            if self._cache_reads and identity == sealed_file_identity(self.root, path):
                value = freeze_json(value)
                self._projection_cache.put(key, value, identity=identity)
            return value
        except (OSError, ValueError):
            return None

    def publish(self, day: str, kind: str, slot: str, payload: dict, *, input_sha256: str,
                observed_at: str, mode: str, run_id: str, executed_at: str | None = None) -> dict:
        if isinstance(payload.get("source_refs"), dict) and BACKFILL_ROLE in payload["source_refs"]:
            raise ValueError("WORKBENCH_VERIFIED_BACKFILL_REQUIRES_EXPLICIT_ENTRY")
        return self._publish(day, kind, slot, payload, input_sha256=input_sha256, observed_at=observed_at,
                             mode=mode, run_id=run_id, executed_at=executed_at)

    def _publish_verified_a_workbench_backfill(self, day, payload, *, input_sha256, calendar):
        day = trade_date(day)
        reference = _a_backfill_reference(payload)
        if not isinstance(reference, dict) or calendar is None:
            raise ValueError("WORKBENCH_VERIFIED_A_BACKFILL_SCOPE_INVALID")
        sealed = require_trusted_backfill_pin(day, reference.get("sha256"), calendar=calendar, source_sha=input_sha256)
        if (sealed.session("A", day) is None or payload.get("observation_date") != sealed.next_session("A", day).date
                or payload.get("calendar_sha256") != sealed.sha256):
            raise ValueError("WORKBENCH_VERIFIED_A_BACKFILL_SCOPE_INVALID")
        refs = payload["source_refs"]
        authority = payload.get("authority_panel", {})
        verify_managed_backfill_reference(self.root, day, {
            "generation": authority.get("generation"),
            "input_sha256": authority.get("input_sha256"),
            "selector_sha256": refs.get("selector_close", {}).get("sha256"),
        }, refs)
        now = datetime.now(ZONE).isoformat()
        return self._publish(day, "workbench", "daily", payload, observed_at=now, executed_at=now,
                             input_sha256=input_sha256, mode="BACKFILL", run_id=f"wb-{input_sha256[:16]}")

    def _publish(self, day, kind, slot, payload, *, input_sha256, observed_at, mode, run_id, executed_at=None):
        state = self._transaction()
        if state is None:
            with self.transaction():
                return self._publish(day, kind, slot, payload, input_sha256=input_sha256, observed_at=observed_at,
                                     mode=mode, run_id=run_id, executed_at=executed_at)
        day = trade_date(day)
        scope = self._scope(day, kind, slot)
        key = scope.relative_to("publications").as_posix()
        if not SHA256.fullmatch(input_sha256) or not PUBLICATION_KEY.fullmatch(run_id):
            raise ValueError("NATIVE_PUBLICATION_PROVENANCE_INVALID")
        moment = _publication_instant(observed_at, day, kind, slot, mode, payload, executed_at)
        base = {
            "schema": "v4.native_publication.v1", "producer": NATIVE_OWNER, "trade_date": day,
            "kind": kind, "slot": slot, "observed_at": moment.isoformat(), "execution_mode": mode,
            "input_sha256": input_sha256, "run_id": run_id, "payload": payload, **SAFE,
        }
        if executed_at is not None:
            execution = aware_timestamp(executed_at)
            if mode != "BACKFILL" or execution < moment:
                raise ValueError("NATIVE_PUBLICATION_BACKFILL_EXECUTION_CLOCK_INVALID")
            base["executed_at"] = execution.isoformat()
        digest = sha256(json_bytes(base)).hexdigest()
        record = {**base, "publication_id": digest}
        if current_id := state.references.get(key):
            current = self._read_record(scope, current_id)
            if current is None:
                raise PublicationUnavailable("ACTIVE_NATIVE_PUBLICATION_BINDING_INVALID")
            old_time = _publication_instant(current["observed_at"], day, kind, slot,
                                            current["execution_mode"], current["payload"], current.get("executed_at"))
            if (current["input_sha256"] == input_sha256 and current["payload"] == payload
                    and current["execution_mode"] == mode):
                return current
            if old_time > moment or (mode != "NATURAL" and current["execution_mode"] == "NATURAL"):
                return current
            if state.initial.get(key) != current_id:
                raise PublicationUnavailable("NATIVE_COMPOSITE_DUPLICATE_SCOPE")
        immutable = self.root / scope / f"{digest}.json"
        if immutable.resolve() != immutable:
            raise PublicationUnavailable("NATIVE_PUBLICATION_WRITE_ESCAPES_ROOT")
        if immutable.exists():
            if self._read_record(scope, digest) != record:
                raise PublicationUnavailable("NATIVE_PUBLICATION_COLLISION")
        else:
            publish_json(immutable, record)
        state.references[key] = digest
        return record

    def _record_hashes_match(self, record: dict, publication_id: str, file_sha: str) -> bool:
        # Each read computes file_sha from the actual bytes. Only an exact
        # previously checked byte identity can skip canonical re-encoding.
        identity = (publication_id, file_sha)
        with self._verified_record_hashes_lock:
            if identity in self._verified_record_hashes:
                self._verified_record_hashes.move_to_end(identity)
                return True
        if _canonical_record_hashes(record) != identity:
            return False
        with self._verified_record_hashes_lock:
            self._verified_record_hashes[identity] = None
            self._verified_record_hashes.move_to_end(identity)
            if len(self._verified_record_hashes) > _VERIFIED_RECORD_HASH_LIMIT:
                self._verified_record_hashes.popitem(last=False)
        return True

    def _read_record(self, scope: Path, publication_id: str | None, *, keep_payload: bool = True) -> dict | None:
        _, day, kind, slot = scope.parts
        try:
            if not isinstance(publication_id, str) or not SHA256.fullmatch(publication_id):
                return None
            key = (scope, publication_id)
            path = self.root / scope / f"{publication_id}.json"
            identity = sealed_file_identity(self.root, path) if self._cache_reads else None
            if identity:
                cached = self._record_cache.get(key, identity)
                if cached is not None:
                    return cached
            sealable = identity is not None and keep_payload and identity[2] <= 16 * 1024**2
            # Decode private owner records bottom-up so the request does not
            # hold both complete mutable and frozen object graphs.
            record, file_sha = read_json_file(
                self.root, path, object_hook=_freeze_json_object if sealable else None,
            )
            if (record.get("publication_id") != publication_id
                    or record.get("schema") != "v4.native_publication.v1"
                    or record.get("producer") != NATIVE_OWNER
                    or record.get("trade_date") != trade_date(day)
                    or record.get("kind") != kind or record.get("slot") != slot
                    or any(record.get(key) is not value for key, value in SAFE.items())):
                return None
            _publication_instant(record.get("observed_at"), trade_date(day), kind, slot,
                                 record.get("execution_mode"), record.get("payload"), record.get("executed_at"))
            if not self._record_hashes_match(record, publication_id, file_sha):
                return None
            if not sealable:
                return record
            if identity != sealed_file_identity(self.root, path):
                return deepcopy(record)
            frozen = _SealedRecord(record, file_sha)
            self._record_cache.put(key, frozen, identity=identity, backing=file_sha)
            return frozen
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def read(self, day: str, kind: str, slot: str, *, publication_id: str | None = None) -> dict | None:
        scope = self._scope(day, kind, slot)
        key = scope.relative_to("publications").as_posix()
        state = self._transaction()
        try:
            head = state.base if state else self.manifests.active()
            if state:
                current = state.references.get(key)
            elif head:
                current = head.references.get(key)
            else:
                current = self._legacy_pin(scope)
            if publication_id is None or publication_id == current:
                return self._read_record(scope, current)
            if head and any(item.references.get(key) == publication_id for item in self.manifests.history(head)):
                return self._read_record(scope, publication_id)
        except (OSError, ValueError, TypeError, KeyError):
            return None
        return None

    def dates_for(self, kind: str, slot: str) -> list[str]:
        _, _, kind, slot = self._scope("2000-01-01", kind, slot).parts
        suffix = f"/{kind}/{slot}"
        return sorted((key.split("/", 1)[0] for key in self._refs() if key.endswith(suffix)), reverse=True)

    def slots(self, day: str, kind: str) -> list[str]:
        day = trade_date(day)
        prefix = self._scope(day, kind, "_").parent.relative_to("publications").as_posix() + "/"
        return sorted(key[len(prefix):] for key in self._refs(day) if key.startswith(prefix))

    def _refs(self, day: str | None = None):
        state = self._transaction()
        if state:
            return state.references
        try:
            head = self.manifests.active()
            return head.references if head else self._legacy_refs(day)
        except (OSError, ValueError, TypeError):
            return {}
