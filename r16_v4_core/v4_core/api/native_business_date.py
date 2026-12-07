"""Scope read-only native producer lookups to a Shanghai business date."""

from datetime import date
from pathlib import Path
from typing import Iterator

from v4_core.contracts.workflows import ZONE


def owner_now(index):
    return index.clock().astimezone(ZONE)


def dated_directories(root: Path, through: str, *, compact: bool = False) -> Iterator[str]:
    """List dates claimed by a producer's own catalog, without traversing links."""
    eligible = []
    for child in root.iterdir():
        try:
            if not child.is_dir() or child.resolve() != child:
                continue
            day = child.name
            canonical = date.fromisoformat(day).isoformat()
        except ValueError:
            continue
        if (canonical.replace("-", "") if compact else canonical) == day and day <= through:
            eligible.append(day)
    yield from sorted(eligible, reverse=True)
