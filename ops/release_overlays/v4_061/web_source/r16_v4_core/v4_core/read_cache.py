"""Byte-accounted LRU for verified read-only publication data."""

from collections import OrderedDict
import os
from pathlib import PurePath
from sys import getsizeof
from threading import Lock


def resident_bytes(value, ceiling: int) -> int:
    """Estimate owned storage up to the ceiling, charging shared values per reference."""
    total = getsizeof(value)
    if isinstance(value, dict):
        children = (item for pair in value.items() for item in pair)
    elif isinstance(value, (tuple, list)):
        children = iter(value)
    elif isinstance(value, PurePath):
        # Scope keys own parsed parts and a path string, which PurePath does not size.
        children = iter((str(value), value.parts))
    else:
        return total
    for child in children:
        if total > ceiling:
            break
        total += resident_bytes(child, ceiling - total)
    return total


class ReadCache:
    def __init__(self, *, budget_bytes: int, entry_bytes: int, max_entries: int):
        if min(budget_bytes, entry_bytes) < 0 or max_entries < 1:
            raise ValueError("V4_READ_CACHE_LIMIT_INVALID")
        self._budget = budget_bytes
        self._entry_limit = min(budget_bytes, entry_bytes)
        self._max_entries = max_entries
        self._entries = OrderedDict()
        self._lock = Lock()
        self._bytes = self._hits = self._misses = self._evictions = 0
        self._oversized = self._invalidations = self._disabled = 0

    @classmethod
    def configured(cls, name: str, *, budget_bytes: int, entry_bytes: int, max_entries: int):
        prefix = f"V4_READ_CACHE_{name}"
        return cls(
            budget_bytes=int(os.environ.get(f"{prefix}_BUDGET_BYTES", budget_bytes)),
            entry_bytes=int(os.environ.get(f"{prefix}_ENTRY_BYTES", entry_bytes)),
            max_entries=max_entries,
        )

    def get(self, key, identity=None):
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None and cached[0] == identity:
                self._hits += 1
                self._entries.move_to_end(key)
                return cached[1]
            if cached is not None:
                self._discard(key)
                self._invalidations += 1
            self._misses += 1
            return None

    def put(self, key, value, *, identity=None, backing=None):
        if not self._entry_limit:
            with self._lock:
                self._disabled += 1
            return
        # Charge cache node overhead as well as the key, identity and retained JSON.
        size = 192 + resident_bytes((key, identity, value, backing), self._entry_limit)
        with self._lock:
            self._discard(key)
            if size > self._entry_limit:
                self._oversized += 1
                return
            while self._entries and (self._bytes + size > self._budget or len(self._entries) >= self._max_entries):
                _, (_, _, last_size) = self._entries.popitem(last=False)
                self._bytes -= last_size
                self._evictions += 1
            self._entries[key] = (identity, value, size)
            self._bytes += size

    def _discard(self, key):
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._bytes -= entry[2]

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "bytes": self._bytes,
                "budget_bytes": self._budget,
                "entry_limit_bytes": self._entry_limit,
                "entries": len(self._entries),
                "max_entries": self._max_entries,
                "hits": self._hits,
                "misses": self._misses,
                "evictions": self._evictions,
                "oversized": self._oversized,
                "invalidations": self._invalidations,
                "disabled_admissions": self._disabled,
            }
