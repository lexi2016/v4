"""Lease-protected metadata for exact reuse of existing managed chart checkpoints."""

from hashlib import sha256
from pathlib import Path
from sys import version as python_version

import pandas

from v4_core.contracts.workflows import SHA256
from v4_core.publications import read_json_file
from v4_core.runner.state import ConcurrentHistoryChange, file_identity, json_bytes, publish_json
from v4_core.runner.workbench_original_chart import ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256

_SCHEMA = "v4.managed_chart_derived_cache.v1"
_SCORE_MODULES = (
    "workbench_score", "kb_n_structure", "kb_hold_score", "kb_action_authority", "kb_signal_authority",
)


def value_sha(value):
    return sha256(json_bytes(value)).hexdigest()


def chart_recipe_sha():
    root = Path(__file__).resolve().parents[1]
    paths = [
        "runner/native_workbench.py", "runner/workbench_authority.py", "runner/workbench_original_chart.py",
        "runner/workbench_chart_cache.py", "workbench_chart_parallel.py",
    ]
    paths.extend(f"strategies/{name}.py" for name in _SCORE_MODULES)
    paths.extend(f"contracts/a_share_kb_{name}_v1.json" for name in ("fields", "hold_score", "n_structure", "action"))
    return value_sha({
        "files": {name: sha256((root / name).read_bytes()).hexdigest() for name in paths},
        "engine": ORIGINAL_ENGINE_SHA256,
        "formula": ORIGINAL_FORMULA_SHA256,
        "python": python_version,
        "pandas": pandas.__version__,
    })


def _relative(day, symbol):
    return Path("workbench_history") / symbol / f"{day}-managed-derived-cache.json"


def read_chart_cache(root, day, symbol, recipe):
    try:
        envelope, _ = read_json_file(root, _relative(day, symbol))
        value = envelope["value"]
        if (envelope.get("value_sha256") != value_sha(value)
                or (value.get("schema"), value.get("day"), value.get("symbol"), value.get("recipe"))
                != (_SCHEMA, day, symbol, recipe)
                or not all(isinstance(value.get(key), str) and SHA256.fullmatch(value[key])
                           for key in ("view_sha256", "checkpoint_sha256", "checkpoint_source_sha256"))):
            return None
        score = value["score"]
        if score is not None and (score["symbol"] != symbol or score["trade_date"] != day.replace("-", "")
                                  or score["cache_identity"]["history_sha256"] != value["checkpoint_sha256"]):
            return None
        return value
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return None


def save_chart_cache(root, day, symbol, recipe, payload, lease):
    value = {"schema": _SCHEMA, "day": day, "symbol": symbol, "recipe": recipe, **payload}
    path = root / _relative(day, symbol)
    # Keep optimization failures independent of the already verified chart result.
    try:
        if path.resolve() == path:
            publish_json(path, {"value_sha256": value_sha(value), "value": value},
                         lease=lease, expected=file_identity(path))
    except (OSError, ConcurrentHistoryChange):
        pass
