"""Print a read-only pin for the existing Python scoring dependency closure."""
from __future__ import annotations

from hashlib import file_digest
from importlib import metadata
import json
from pathlib import Path
import sys


SCHEMA = "v4.plan_runtime_dependencies.v1"
DISTRIBUTIONS = {"numpy": "numpy", "pandas": "pandas", "python-dateutil": "dateutil", "six": "six"}
MAX_BYTES = 192 * 1024 * 1024


def sha(path: Path) -> str:
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def runtime_pins() -> dict:
    roots, files, versions = set(), {}, {}
    total = 0
    for name in DISTRIBUTIONS:
        dist = metadata.distribution(name)
        root = Path(dist.locate_file("")).resolve()
        roots.add(root)
        versions[name] = dist.version
        if not dist.files:
            raise ValueError("PLAN_RUNTIME_DISTRIBUTION_RECORD_UNAVAILABLE")
        for entry in dist.files:
            path = root / entry
            if (".." in entry.parts or "__pycache__" in entry.parts or path.suffix in {".pyc", ".pyo"}
                    or entry.is_absolute()):
                continue
            if path.resolve() != path or not path.is_file():
                raise ValueError("PLAN_RUNTIME_DISTRIBUTION_FILE_UNBOUND")
            old = files.get(entry.as_posix())
            content = sha(path)
            if old and old != content:
                raise ValueError("PLAN_RUNTIME_DISTRIBUTION_FILE_COLLISION")
            if not old:
                total += path.stat().st_size
                if total > MAX_BYTES:
                    raise ValueError("PLAN_RUNTIME_DISTRIBUTION_SCOPE_TOO_LARGE")
            files[entry.as_posix()] = content
    if len(roots) != 1:
        raise ValueError("PLAN_RUNTIME_DISTRIBUTIONS_REQUIRE_ONE_PINNED_ROOT")
    executable = Path(sys.executable).resolve()
    return {"schema": SCHEMA, "root": str(roots.pop()), "python_sha256": sha(executable),
            "python_version": list(sys.version_info[:3]), "distributions": versions,
            "packages": sorted(DISTRIBUTIONS.values()), "files": files, "total_bytes": total}


if __name__ == "__main__":
    print(json.dumps(runtime_pins(), sort_keys=True, ensure_ascii=False, separators=(",", ":")))
