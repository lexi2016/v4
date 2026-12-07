"""Identify explicit securities in verified Xiaoniu texts without inferring sector members."""
from __future__ import annotations

from collections import defaultdict
import re
from unicodedata import normalize
from urllib.parse import urlsplit

from .v5_event_calendar import receipt_bound, source_link, visible_time

GROUP = "15555851111822"
SECURITY_CODE = re.compile(r"\d{6}\.(?:SH|SZ|BJ)|\d{5}\.HK")
TEXT_CODE = re.compile(
    r"(?<![0-9A-Z.])(?:(SH|SZ|BJ|HK)\s*(\d{5,6})|(\d{5,6})\s*\.\s*(SH|SZ|BJ|HK)"
    r"|(\d{5,6})(?![\s]*[万亿元股人吨]))(?![0-9A-Z.])"
)
WORD = re.compile(r"[0-9A-Z\u3400-\u9fff]")
TOPIC_ID = re.compile(r"\d{6,25}")


def normalized(value):
    return normalize("NFKC", value).upper() if isinstance(value, str) else ""


def _mentions(value, names, bare_codes):
    value = normalized(value)
    result = set()
    for match in TEXT_CODE.finditer(value):
        prefix, prefix_code, suffix_code, suffix, bare = match.groups()
        if bare:
            canonical = bare_codes.get(bare)
        else:
            canonical = f"{prefix_code or suffix_code}.{prefix or suffix}"
        if canonical:
            result.add(canonical)
    offset = 0
    while offset < len(value):
        for name, codes in names.get(value[offset], ()):
            if not value.startswith(name, offset):
                continue
            end = offset + len(name)
            if len(name) <= 3 and (
                offset and WORD.fullmatch(value[offset - 1])
                or end < len(value) and WORD.fullmatch(value[end])
            ):
                continue
            if len(codes) == 1:
                result.update(codes)
            offset = end - 1
            break
        offset += 1
    return result


def _topic_evidence(row, limit):
    if not isinstance(row, dict) or not receipt_bound(row) or not source_link(row.get("url")):
        return None
    key = row.get("topic_id")
    timestamp = row.get("visible_at_bjt")
    if not isinstance(key, str) or not TOPIC_ID.fullmatch(key):
        return None
    # Edition visible time, rather than the creation date of an unverified revision.
    clock = visible_time(timestamp, limit)
    if not isinstance(timestamp, str) or len(timestamp) <= 10 or clock is None:
        return None
    url = urlsplit(row["url"])
    if (url.scheme, url.netloc, url.path) != ("https", "wx.zsxq.com", f"/group/{GROUP}/topic/{key}"):
        return None
    return key, (row.get("title"), row.get("body"), clock)


def direct_observations(topics, security_master, limit):
    """Return distinct, time-bound topic mentions by canonical stock code."""
    security_names = {}
    names, numeric = defaultdict(set), defaultdict(set)
    for row in security_master:
        code, name = row["ts_code"], row["name"]
        normalized_name = normalized(name).strip()
        if not SECURITY_CODE.fullmatch(code) or code in security_names or not normalized_name:
            raise ValueError("invalid or duplicate Xiaoniu security master entry")
        security_names[code] = name
        names[normalized_name].add(code)
        numeric[code.split(".")[0]].add(code)
    by_initial = defaultdict(list)
    for name in sorted(names, key=lambda name: (-len(name), name)):
        by_initial[name[0]].append((name, names[name]))
    bare_codes = {number: next(iter(codes)) for number, codes in numeric.items() if len(codes) == 1}
    topics_by_id = {}
    conflict = set()
    for row in topics:
        evidence = _topic_evidence(row, limit)
        if evidence is None:
            continue
        key, identity = evidence
        previous = topics_by_id.setdefault(key, (identity, row))
        if previous[0] != identity:
            conflict.add(key)
    grouped = defaultdict(list)
    for key, (_, row) in topics_by_id.items():
        if key in conflict:
            continue
        codes = _mentions(row.get("title"), by_initial, bare_codes) | _mentions(row.get("body"), by_initial, bare_codes)
        for code in codes & security_names.keys():
            grouped[code].append(row)
    return [(code, security_names[code], rows) for code, rows in sorted(grouped.items())]
