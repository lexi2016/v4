"""Read data from a V4 closed-book release authenticated by an out-of-band SHA."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import date
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat


START = date(2015, 1, 5)
END = date(2024, 12, 31)
ROLES = {"raw_prices", "calendar", "daily_eligibility", "price_adjustments"}
MANIFEST_LIMIT = 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")
FILE = re.compile(r"[A-Za-z0-9_-]+\.parquet")
SECURITY_CODE = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")


class ClosedBookError(ValueError):
    """The requested slice or package failed the closed-book contract."""


def _day(value) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            result = date.fromisoformat(value)
        except ValueError as exc:
            raise ClosedBookError("Invalid ISO date") from exc
        if result.isoformat() == value:
            return result
    raise ClosedBookError("Expected a calendar date or YYYY-MM-DD")


@contextmanager
def _root_fd(package_root):
    path = Path(package_root)
    if not path.is_absolute() or path == Path("/") or ".." in path.parts:
        raise ClosedBookError("Expected an absolute package path without parent components")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(path.anchor, flags)
        stack.callback(os.close, fd)
        for name in path.parts[1:]:
            fd = os.open(name, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def _open_regular(fd, name):
    handle = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    try:
        identity = os.fstat(handle)
        if not stat.S_ISREG(identity.st_mode) or identity.st_nlink != 1:
            raise ClosedBookError(f"Package member is not a single-link regular file: {name}")
        return os.fdopen(handle, "rb")
    except BaseException:
        os.close(handle)
        raise


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ClosedBookError(f"Duplicate manifest field: {key}")
        value[key] = item
    return value


def _manifest(fd, pin: str) -> dict:
    with _open_regular(fd, "manifest.json") as stream:
        data = stream.read(MANIFEST_LIMIT + 1)
    if len(data) > MANIFEST_LIMIT or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), pin):
        raise ClosedBookError("Manifest SHA-256 mismatch")
    try:
        manifest = json.loads(data, object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ClosedBookError("Invalid manifest JSON") from exc
    if (not isinstance(manifest, dict) or manifest.get("schema") != "v4.closed_book_release.v1" or
            manifest.get("status") != "ISSUED" or manifest.get("market") != "A" or
            manifest.get("request") != {"start": START.isoformat(), "end": END.isoformat()} or
            manifest.get("adjustment_pit_certified") is not True or
            manifest.get("eligibility_pit_certified") is not True or
            not isinstance(manifest.get("run_id"), str) or not manifest["run_id"]):
        raise ClosedBookError("Manifest is not a certified A-share release for this window")
    safety = manifest.get("safety")
    if (not isinstance(safety, dict) or safety.get("RESEARCH_ONLY") is not True or
            safety.get("production_allowed") is not False or safety.get("orders_sent") is not False or
            type(safety.get("FIT")) is not int or safety["FIT"] != 0):
        raise ClosedBookError("Release safety flags differ from the contract")
    rows = manifest.get("files")
    if not isinstance(rows, dict) or rows.keys() != ROLES:
        raise ClosedBookError("Release payload roles differ from the contract")
    names = set()
    for desc in rows.values():
        if not isinstance(desc, dict):
            raise ClosedBookError("Invalid payload descriptor")
        path, digest, size, count = (desc.get(key) for key in ("path", "sha256", "bytes", "rows"))
        if (not isinstance(path, str) or not FILE.fullmatch(path) or path in names or
                not isinstance(digest, str) or not SHA256.fullmatch(digest) or
                type(size) is not int or size <= 0 or type(count) is not int or count < 0):
            raise ClosedBookError("Invalid or repeated payload file")
        names.add(path)
    return manifest


def _file_identity(stream):
    entry = os.fstat(stream.fileno())
    return entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns


def _verify_payloads(fd, manifest, role, stack):
    selected = None
    for key, desc in manifest["files"].items():
        with _open_regular(fd, desc["path"]) as stream:
            identity = _file_identity(stream)
            if (identity[2] != desc["bytes"] or
                    not hmac.compare_digest(hashlib.file_digest(stream, "sha256").hexdigest(), desc["sha256"]) or
                    _file_identity(stream) != identity):
                raise ClosedBookError(f"Payload SHA-256 or size mismatch: {key}")
            if key == role:
                selected = stack.enter_context(os.fdopen(os.dup(stream.fileno()), "rb")), identity
    return selected


def _decode(stream, identity, count, first, last, codes, columns):
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    stream.seek(0)
    with pq.ParquetFile(stream) as source:
        schema = source.schema_arrow
        if source.metadata.num_rows != count or schema.field("trade_date").type != pa.date32():
            raise ClosedBookError("Payload row count or date type differs from the contract")
        required = ["trade_date", "security_code"] if codes is not None else ["trade_date"]
        projected = None if columns is None else list(dict.fromkeys([*required, *columns]))
        if not set(projected or required).issubset(schema.names):
            raise ClosedBookError("Unknown or missing payload column")
        table = source.read(columns=projected)
    if _file_identity(stream) != identity:
        raise ClosedBookError("Payload changed while decoding")
    days = table["trade_date"]
    if (days.null_count or pc.any(pc.or_(pc.less(days, START), pc.greater(days, END))).as_py()):
        raise ClosedBookError("Payload dates escape the release window")
    keep = pc.and_(pc.greater_equal(days, first), pc.less_equal(days, last))
    if codes is not None:
        keep = pc.and_(keep, pc.is_in(pc.cast(table["security_code"], pa.string()),
                                     value_set=pa.array(codes, type=pa.string())))
    result = table.filter(keep)
    return result if columns is None else result.select(columns)


def read_release(package_root, expected_manifest_sha256, *, role, start, end,
                 market="A", security_codes=None, columns=None):
    """Authenticate a signed package and return one Arrow table within scope.

    The controller supplies the expected hash independently of package_root.
    Run this entrypoint under the caller's offline filesystem isolation when
    running a closed-book research process.
    """
    first, last = _day(start), _day(end)
    if market != "A" or not isinstance(role, str) or role not in ROLES or not START <= first <= last <= END:
        raise ClosedBookError("Request outside the V4 closed book")
    if not isinstance(expected_manifest_sha256, str) or not SHA256.fullmatch(expected_manifest_sha256):
        raise ClosedBookError("Expected independently pinned manifest SHA-256")
    if security_codes is not None:
        if (role == "calendar" or not isinstance(security_codes, (list, tuple)) or
                not all(isinstance(code, str) and SECURITY_CODE.fullmatch(code) for code in security_codes)):
            raise ClosedBookError("Invalid requested A-share code scope")
    if columns is not None and (
            not isinstance(columns, (list, tuple)) or not columns or
            not all(isinstance(name, str) and name for name in columns) or len(set(columns)) != len(columns)):
        raise ClosedBookError("Invalid column projection")
    try:
        with _root_fd(package_root) as fd, ExitStack() as payloads:
            manifest = _manifest(fd, expected_manifest_sha256)
            stream, identity = _verify_payloads(fd, manifest, role, payloads)
            return _decode(stream, identity, manifest["files"][role]["rows"],
                           first, last, security_codes, columns)
    except (OSError, KeyError) as exc:
        raise ClosedBookError("Package member unavailable or unsafe") from exc
