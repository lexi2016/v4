"""Immutable native owner products indexed by date, kind and logical slot."""
from hashlib import sha256
import json
from pathlib import Path
import re

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import EXECUTION_MODES, NATIVE_OWNER, PRODUCTS, SAFE, SHA256, aware_timestamp, timestamp
from v4_core.runner.native_d1 import PREPARED_MODE, STAGE7_CARRY_SCHEMA
from v4_core.runner.state import json_bytes, publish_json, writer_lease

_KEY = re.compile(r"[a-zA-Z0-9_-]{1,80}")
_LIMIT = 64 * 1024 * 1024


class PublicationUnavailable(ValueError):
    pass


def _publication_instant(value, day, kind, slot, mode, payload):
    if mode == PREPARED_MODE:
        observed = aware_timestamp(value)
        targets = (kind, slot) == ("pool", "d1") or (
            (kind, slot) == ("pool", "d1_stage7") and payload.get("schema") == STAGE7_CARRY_SCHEMA
            and payload.get("signal_date") == observed.date().isoformat()
        )
        if (not targets or observed.date().isoformat() >= day
                or payload.get("target_date") != day
                or aware_timestamp(payload.get("prepared_evidence_asof")) != observed):
            raise ValueError("NATIVE_D1_PREPARED_PUBLICATION_SCOPE_INVALID")
        return observed
    if mode not in EXECUTION_MODES:
        raise ValueError("NATIVE_PUBLICATION_PROVENANCE_INVALID")
    return timestamp(value, day)


def read_json_file(root: Path, relative: Path) -> tuple[dict, str]:
    path = root / relative
    if path.resolve() != path or not path.is_relative_to(root) or not path.is_file():
        raise PublicationUnavailable("NATIVE_EVIDENCE_PATH_UNAVAILABLE")
    with path.open("rb") as handle:
        raw = handle.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise PublicationUnavailable("NATIVE_EVIDENCE_TOO_LARGE")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise PublicationUnavailable("NATIVE_EVIDENCE_NOT_OBJECT")
    return payload, sha256(raw).hexdigest()


class NativePublications:
    def __init__(self, data_dir: Path, logs_dir: Path):
        self.root = data_dir.resolve()
        self.logs = logs_dir.resolve()

    @staticmethod
    def _scope(day: str, kind: str, slot: str) -> Path:
        if kind not in PRODUCTS or not _KEY.fullmatch(slot):
            raise ValueError("NATIVE_PUBLICATION_SCOPE_INVALID")
        return Path("publications") / trade_date(day) / kind / slot

    def publish(self, day: str, kind: str, slot: str, payload: dict, *, input_sha256: str,
                observed_at: str, mode: str, run_id: str, executed_at: str | None = None) -> dict:
        day = trade_date(day)
        scope = self._scope(day, kind, slot)
        if not SHA256.fullmatch(input_sha256) or not _KEY.fullmatch(run_id):
            raise ValueError("NATIVE_PUBLICATION_PROVENANCE_INVALID")
        moment = _publication_instant(observed_at, day, kind, slot, mode, payload)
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
        pointer = self.root / scope / "active.json"
        if pointer.resolve() != pointer:
            raise PublicationUnavailable("NATIVE_PUBLICATION_WRITE_ESCAPES_ROOT")
        with writer_lease(pointer.parent, self.logs, f"publication-{day}-{kind}-{slot}"):
            current = self.read(day, kind, slot)
            if current is None and pointer.exists():
                raise PublicationUnavailable("ACTIVE_NATIVE_PUBLICATION_BINDING_INVALID")
            if current:
                old_time = _publication_instant(current["observed_at"], day, kind, slot,
                                                current["execution_mode"], current["payload"])
                if (current["input_sha256"] == input_sha256 and current["payload"] == payload
                        and current["execution_mode"] == mode):
                    return current
                if old_time > moment or (mode != "NATURAL" and current["execution_mode"] == "NATURAL"):
                    return current
            immutable = self.root / scope / f"{digest}.json"
            if immutable.resolve() != immutable or pointer.resolve() != pointer:
                raise PublicationUnavailable("NATIVE_PUBLICATION_WRITE_ESCAPES_ROOT")
            if immutable.exists():
                existing = self.read(day, kind, slot, publication_id=digest)
                if existing != record:
                    raise PublicationUnavailable("NATIVE_PUBLICATION_COLLISION")
            else:
                publish_json(immutable, record)
            publish_json(pointer, {"publication_id": digest})
        return record

    def read(self, day: str, kind: str, slot: str, *, publication_id: str | None = None) -> dict | None:
        scope = self._scope(day, kind, slot)
        try:
            if publication_id is None:
                pointer, _ = read_json_file(self.root, scope / "active.json")
                publication_id = pointer.get("publication_id")
            if not isinstance(publication_id, str) or not SHA256.fullmatch(publication_id):
                return None
            record, _ = read_json_file(self.root, scope / f"{publication_id}.json")
            fields = {key: value for key, value in record.items() if key != "publication_id"}
            if (record.get("publication_id") != publication_id
                    or sha256(json_bytes(fields)).hexdigest() != publication_id
                    or record.get("schema") != "v4.native_publication.v1"
                    or record.get("producer") != NATIVE_OWNER
                    or record.get("trade_date") != trade_date(day)
                    or record.get("kind") != kind or record.get("slot") != slot
                    or any(record.get(key) != value for key, value in SAFE.items())):
                return None
            _publication_instant(record.get("observed_at"), trade_date(day), kind, slot,
                                 record.get("execution_mode"), record.get("payload"))
            return record
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def dates_for(self, kind: str, slot: str) -> list[str]:
        root = self.root / "publications"
        if root.resolve() != root or not root.is_dir():
            return []
        days = []
        for partition in root.iterdir():
            try:
                day = trade_date(partition.name)
            except ValueError:
                continue
            pointer = self.root / self._scope(day, kind, slot) / "active.json"
            if partition.name == day and pointer.resolve() == pointer and pointer.is_file():
                days.append(day)
        return sorted(days, reverse=True)

    def slots(self, day: str, kind: str) -> list[str]:
        path = self.root / self._scope(day, kind, "_").parent
        if path.resolve() != path or not path.is_dir():
            return []
        return sorted(item.name for item in path.iterdir() if _KEY.fullmatch(item.name) and item.is_dir())
