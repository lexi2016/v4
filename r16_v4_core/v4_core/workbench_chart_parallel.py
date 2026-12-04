"""Run only the sealed D35C math in bounded in-process interpreters."""

from contextlib import nullcontext
from concurrent.futures import BrokenExecutor
from hashlib import sha256
from marshal import dumps as marshal_code
import os
import sys
from types import ModuleType

try:
    from concurrent.futures import InterpreterPoolExecutor
    from concurrent.interpreters import NotShareableError
except ImportError:
    InterpreterPoolExecutor = None
    NotShareableError = BrokenExecutor

FORMULA_WORKER_FAILURES = (BrokenExecutor, PermissionError, NotShareableError)


def checked_formula_tail(engine, rows, formula_sha):
    result = engine.compute(rows, mode="prefix")
    if (result.get("formula_sha256") != formula_sha or result.get("mode") != "prefix"
            or result.get("field_count") != 51 or result.get("drawing_count") != 22
            or len(result["rows"]) != len(rows)):
        raise ValueError("WORKBENCH_CURRENT_AUTHORITY_FORMULA_IDENTITY_MISMATCH")
    return engine.json_ready(result["rows"][-120:])


class _FormulaBytes:
    def __init__(self, raw):
        self.raw = raw

    def read_bytes(self):
        return self.raw


def _initialize(engine_raw, engine_sha, formula_raw, formula_sha):
    # Python audit hooks are interpreter-local. This worker needs no filesystem,
    # network, SQLite, process creation or third-party imports after bootstrap.
    import datetime
    import decimal
    import pathlib
    import re

    datetime.datetime.strptime("20000101", "%Y%m%d")
    probe = object()
    installed = []

    def fence(event, args):
        if event == "v4.workbench.chart_compute_fence_probe" and args == (probe,):
            installed.append(True)
        elif (event == "open" or event.startswith(("os.", "socket.", "subprocess.", "sqlite3.", "ctypes."))
              or event == "import" and args[0] not in ("v4_core", __name__)
              and args[0].split(".", 1)[0] not in sys.stdlib_module_names):
            raise PermissionError("WORKBENCH_CHART_COMPUTE_IO_DENIED")

    sys.addaudithook(fence)
    sys.audit("v4.workbench.chart_compute_fence_probe", probe)
    if installed != [True] or sha256(engine_raw).hexdigest() != engine_sha or sha256(formula_raw).hexdigest() != formula_sha:
        raise ValueError("WORKBENCH_CHART_COMPUTE_WORKER_UNBOUND")
    global _worker_engine, _worker_formula_sha
    engine = ModuleType("workbench_exact_d35c_compute")
    engine.__file__ = "formula_engine.py"
    exec(compile(engine_raw, engine.__file__, "exec"), engine.__dict__)
    engine.SOURCE = _FormulaBytes(formula_raw)
    _worker_engine, _worker_formula_sha = engine, formula_sha


def exact_formula_tail(rows):
    return checked_formula_tail(_worker_engine, rows, _worker_formula_sha)


def formula_worker_capacity(symbol_count):
    if InterpreterPoolExecutor is None or symbol_count < 8:
        return 1
    return max(1, min(4, (getattr(os, "process_cpu_count", os.cpu_count)() or 1) // 4))


def formula_workers(capacity, engine_raw, engine_sha, formula_raw, formula_sha):
    if capacity == 1:
        return nullcontext(None)
    # An admitted launch resolves this module through _PinnedLoader, which
    # verifies code bytes. Subinterpreters do not inherit that finder or its
    # audit hook, so transfer only this already pinned helper and the two
    # pinned formula assets as data. Do not add any application import paths.
    code = marshal_code(__loader__.get_code(__name__))
    inputs = (engine_raw, engine_sha, formula_raw, formula_sha)
    bootstrap = (
        "import sys, marshal, types\n"
        "sys.dont_write_bytecode = True\n"
        "package = types.ModuleType('v4_core')\n"
        "package.__path__ = []\n"
        "sys.modules['v4_core'] = package\n"
        f"module = types.ModuleType({__name__!r})\n"
        "package.workbench_chart_parallel = module\n"
        "sys.modules[module.__name__] = module\n"
        f"exec(marshal.loads({code!r}), module.__dict__)\n"
        f"module._initialize(*{inputs!r})\n"
    )
    return InterpreterPoolExecutor(max_workers=capacity, initializer=exec, initargs=(bootstrap,))
