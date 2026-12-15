"""Immutable inputs to a two-date, offline signal reconstruction."""
import ast
import hashlib
import io
import json
import os
import struct
import zipfile
from pathlib import Path

import pandas as pd

ROOT = {k: Path(os.environ[k]).resolve() for k in "X A F O P ST PK T".split()}
DATES = ("20261211", "20261214")
S = ROOT["P"]
CASES = ["600828.SH", "300278.SZ", "603169.SH", "300963.SZ", "600505.SH"]


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def checked(path, signature):
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != signature:
        raise ValueError(f"signature mismatch {Path(path).name}")
    return data


def read(path):
    return json.loads(Path(path).read_bytes())


def save(path, data):
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)


def frozen(name):
    return checked(ROOT["F"] / name, RECEIPT["files"][name][1])


def definitions(src, keys, namespace):
    """Compile only approved definitions from a pinned archive, never its driver."""
    nodes = [d for d in ast.parse(src).body if isinstance(d, ast.FunctionDef) and d.name in keys]
    assert {d.name for d in nodes} == set(keys)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "pinned_archive", "exec"), namespace)


if not __debug__:
    raise RuntimeError("checks required")
RECEIPT = json.loads(checked(ROOT["F"] / "closeout.json",
    "17c007e713b2c18c356e255ef858731ce38971d80d7d465aaf2880c5d0545480"))
PACK = json.loads(frozen("source_hashes.json"))


def quotes(day, universe=None):
    pkg = read(S / "receipts/a_sync_authority/official_daily" / day / "input.json")["package"]
    assert pkg["sha256"] == PACK[day]
    rows = []
    with zipfile.ZipFile(io.BytesIO(checked(pkg["path"], PACK[day]))) as z:
        for ex, prefixes in (("sh", ("600","601","603","605","688","689")),
                             ("sz", ("000","001","002","003","300","301","302"))):
            u = z.read(ex + day[2:] + ".cod")
            h = z.read(ex + day[2:] + ".md1")
            assert len(u) % 150 == len(h) % 512 == 0 and len(u)//150 == len(h)//512
            for j in range(0, len(u), 150):
                code = u[j:j+6].decode("ascii", "ignore") + "." + ex.upper()
                if not code.startswith(prefixes) or (universe is not None and code not in universe):
                    continue
                off = 512 * struct.unpack_from("<H", u, j+32)[0]
                p, o, hi, lo, c = struct.unpack_from("<5d", h, off+4)
                vol = struct.unpack_from("<Q", h, off+56)[0]
                amt = struct.unpack_from("<d", h, off+72)[0]
                if min(p, o, lo, c, vol, amt) <= 0 or hi < max(o, c) or lo > min(o,c):
                    continue
                name = u[j+40:j+80].split(b"\0")[0].decode("gbk","replace").strip()
                rows.append((code, day, p, o, hi, lo, c, vol, amt, name))
    frame = pd.DataFrame(rows, columns="code day prev o h l c v m name".split())
    assert len(frame) and frame.code.is_unique
    return frame
