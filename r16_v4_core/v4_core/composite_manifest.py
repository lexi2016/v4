"""Durable, immutable commit roots for native owner publications."""
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from threading import RLock
from types import MappingProxyType
from typing import Callable, Mapping

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import PRODUCTS, SHA256
from v4_core.runner.state import file_identity, json_bytes, publish_json, writer_lease

PUBLICATION_KEY = re.compile(r"[a-zA-Z0-9_-]{1,80}")
_LIMIT = 64 * 1024 * 1024
_SCHEMA = "v4.native_composite_publication.v1"


class PublicationUnavailable(ValueError):
    pass


class PublicationConflict(PublicationUnavailable):
    pass


def sealed_file_identity(root: Path, path: Path) -> tuple[int, ...]:
    """Detect replacement, retargeting, or modification of a validated file."""
    if path.resolve() != path or not path.is_relative_to(root) or not path.is_file():
        raise PublicationUnavailable("NATIVE_EVIDENCE_PATH_UNAVAILABLE")
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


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


@dataclass(frozen=True)
class CompositeSnapshot:
    publication_id: str
    sequence: int
    parent: str | None
    references: Mapping[str, str]


def _digest(value) -> bool:
    return isinstance(value, str) and bool(SHA256.fullmatch(value))


def _valid_reference(key: str, digest: str) -> bool:
    parts = key.split("/")
    if len(parts) != 3 or not _digest(digest):
        return False
    day, kind, slot = parts
    return trade_date(day) == day and kind in PRODUCTS and bool(PUBLICATION_KEY.fullmatch(slot))


class CompositeManifests:
    def __init__(self, root: Path, logs: Path):
        self.root = root
        self.logs = logs
        self.directory = root / "publications" / "composite"
        self.pointer = self.directory / "active.json"
        self._snapshots = OrderedDict()
        self._snapshot_lock = RLock()

    def claimed(self) -> bool:
        return self.pointer.exists() or self.pointer.is_symlink()

    def _load(self, digest: str) -> CompositeSnapshot:
        if not _digest(digest):
            raise PublicationUnavailable("NATIVE_COMPOSITE_PIN_INVALID")
        path = self.directory / f"{digest}.json"
        try:
            identity = sealed_file_identity(self.root, path)
            with self._snapshot_lock:
                cached = self._snapshots.get(digest)
                if cached and cached[0] == identity:
                    self._snapshots.move_to_end(digest)
                    return cached[1]
            body, actual = read_json_file(self.root, path)
            sequence, parent, refs = body["sequence"], body["parent"], body["references"]
            if (actual != digest or body["schema"] != _SCHEMA
                    or type(sequence) is not int or sequence < 1
                    or (sequence == 1) != (parent is None)
                    or (parent is not None and not _digest(parent))
                    or not isinstance(refs, dict)
                    or not all(_valid_reference(key, value) for key, value in refs.items())):
                raise PublicationUnavailable("NATIVE_COMPOSITE_MANIFEST_INVALID")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise PublicationUnavailable("NATIVE_COMPOSITE_MANIFEST_UNAVAILABLE") from exc
        snapshot = CompositeSnapshot(digest, sequence, parent, MappingProxyType(refs))
        try:
            if identity != sealed_file_identity(self.root, path):
                raise PublicationUnavailable("NATIVE_COMPOSITE_MANIFEST_CHANGED_DURING_READ")
        except OSError as exc:
            raise PublicationUnavailable("NATIVE_COMPOSITE_MANIFEST_UNAVAILABLE") from exc
        with self._snapshot_lock:
            self._snapshots[digest] = (identity, snapshot)
            self._snapshots.move_to_end(digest)
            if len(self._snapshots) > 16:
                self._snapshots.popitem(last=False)
        return snapshot

    def active(self) -> CompositeSnapshot | None:
        if not self.claimed():
            return None
        try:
            body, _ = read_json_file(self.root, self.pointer)
            if set(body) != {"publication_id"}:
                raise PublicationUnavailable("NATIVE_COMPOSITE_POINTER_INVALID")
            return self._load(body["publication_id"])
        except (OSError, ValueError, TypeError) as exc:
            raise PublicationUnavailable("ACTIVE_NATIVE_COMPOSITE_BINDING_INVALID") from exc

    def history(self, head: CompositeSnapshot):
        """Walk only the history reachable from one already captured pointer."""
        current = head
        while True:
            yield current
            if current.parent is None:
                return
            parent = self._load(current.parent)
            if parent.sequence != current.sequence - 1:
                raise PublicationUnavailable("NATIVE_COMPOSITE_HISTORY_INVALID")
            current = parent

    def resolve(self, digest: str, *, head: CompositeSnapshot | None = None) -> CompositeSnapshot:
        if not _digest(digest):
            raise PublicationUnavailable("NATIVE_COMPOSITE_PIN_INVALID")
        head = head if head is not None else self.active()
        if head is None:
            raise PublicationUnavailable("NATIVE_COMPOSITE_PIN_UNAVAILABLE")
        if head.publication_id == digest:
            return head
        wanted = self._load(digest)
        for version in self.history(head):
            if version.sequence <= wanted.sequence:
                if version.publication_id == digest:
                    return version
                break
        raise PublicationUnavailable("NATIVE_COMPOSITE_PIN_UNAVAILABLE")

    def commit(self, base: CompositeSnapshot | None, refs: Mapping[str, str], *,
               verify_bootstrap: Callable[[], bool]) -> CompositeSnapshot:
        if self.directory.resolve() != self.directory or self.pointer.resolve() != self.pointer:
            raise PublicationUnavailable("NATIVE_COMPOSITE_WRITE_ESCAPES_ROOT")
        with writer_lease(self.directory, self.logs, "native-composite-publication") as lease:
            identity = file_identity(self.pointer)
            active = self.active()
            if ((active and active.publication_id) != (base and base.publication_id)
                    or (base is None and not verify_bootstrap())):
                raise PublicationConflict("NATIVE_COMPOSITE_CONCURRENT_COMMIT")
            body = {"schema": _SCHEMA, "sequence": 1 if base is None else base.sequence + 1,
                    "parent": base.publication_id if base else None, "references": dict(refs)}
            encoded = json_bytes(body)
            if len(encoded) > _LIMIT:
                raise PublicationUnavailable("NATIVE_COMPOSITE_MANIFEST_TOO_LARGE")
            digest = sha256(encoded).hexdigest()
            target = self.directory / f"{digest}.json"
            if target.resolve() != target:
                raise PublicationUnavailable("NATIVE_COMPOSITE_WRITE_ESCAPES_ROOT")
            if not target.exists():
                publish_json(target, body)
            snapshot = self._load(digest)
            # This is the sole visibility change. Immutable files left by a
            # failed commit are unreachable from every public snapshot.
            publish_json(self.pointer, {"publication_id": digest}, lease=lease, expected=identity)
            return snapshot
