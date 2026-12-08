from .indicators import compute_zhixing_lines
from .top200 import build_daily_top200
from .selection_groups import merge_selection_groups, classify_name_change

__all__ = [
    "compute_zhixing_lines",
    "build_daily_top200",
    "RULE_VERSION",
    "score_symbol_from_bars",
    "merge_selection_groups",
    "classify_name_change",
]


def __getattr__(name):
    if name in {"RULE_VERSION", "score_symbol_from_bars"}:
        from . import workbench_score

        return getattr(workbench_score, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | set(__all__))
