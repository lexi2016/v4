"""Read the exact-date perfect-pattern group from the shared panel producer."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import date
from hashlib import sha256
from html import escape
import json
import math
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlencode

from v4_core.runner.state import json_bytes

ROOT_ENV = "V4_SHARED_PERFECT_PATTERN_ROOT"
ROOT_SUFFIX = ("daily_products", "a_share", "perfect_pattern")
MAX_BYTES = 9_000_000
MANIFEST_MAX_BYTES = 64_000
SCHEMA = "v4.workbench.perfect_pattern.v1"
ATTESTATION_SCHEMA = "v4.native_workbench_perfect_pattern_attestation.v1"
ATTESTATION_SLOT = "perfect-pattern"
SCRIPT_SHA = "f904fcb0860757bc529fcebbde5c7308c31ca6ede0c229a1d2b06d59e60eb6ff"
FROZEN_DAY = "20261130"
FROZEN_SHAS = {
    "report": "1ed6b5c96dd8c6560543a561b7cf78f6330a83d11f8ed5ae0dcc8608071a0184",
    "result": "4b5c5784c09b9db747d9a379b6ab07892d28fac08baeef876b1a74120492ab68",
    "script": SCRIPT_SHA,
}
ARTIFACT_LABELS = {"report": "日报 MD", "result": "结果 JSON", "script": "扫描脚本 PY"}
SAFETY = {
    "RESEARCH_ONLY": True, "NO_GO": True, "FIT": 0, "orders": 0,
    "orders_sent": False, "production_allowed": False, "buy_gate_updated": False,
}
TIER_LABELS = {"CORE_LE35": "核心", "RESERVE_GT35_LE45": "备选"}
RISK_GROUPS = {"matches": "CLEAR", "unknown": "UNKNOWN", "excluded": "EXCLUDE"}
NUMBERS = ("close", "close_rank_500", "amplitude_60", "cap_k_low", "volume_ratio", "kdj_j")


class Unavailable(ValueError):
    """No authenticated, exact-date shared result can be used."""


def _require(condition: bool) -> None:
    if not condition:
        raise Unavailable("PERFECT_PATTERN_BINDING_UNAVAILABLE")


def root_path(value: str | None) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    root = Path(value)
    if root.anchor != "/" or root.parts[-3:] != ROOT_SUFFIX or value != os.path.normpath(value):
        return None
    return root


def valid_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _date(value: str) -> str:
    _require(isinstance(value, str) and date.fromisoformat(value).isoformat() == value)
    return value.replace("-", "")


def _bounded_bytes(root: Path, parts: tuple[str, ...], limit: int) -> bytes:
    # Descriptor-relative opens pin every ancestor and reject links before a read.
    with ExitStack() as scope:
        directory = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        scope.callback(os.close, directory)
        for name in (*root.parts[1:], *parts[:-1]):
            directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            scope.callback(os.close, directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        scope.callback(os.close, fd)
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit)
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(limit + 1)
        _require(len(data) == info.st_size)
        return data


def _artifact_names(day: str) -> dict[str, str]:
    stem = "DAILY_RADAR_20261130_FOR_20261201" if day == FROZEN_DAY else f"DAILY_RADAR_{day}"
    return {"report": f"{stem}.md", "result": f"{stem}.json", "script": "daily_perfect_radar.py"}


def _validate_manifest(manifest: dict, day: str) -> None:
    files, version = manifest["files"], manifest["version"]
    names = _artifact_names(day)
    _require(set(files) == set(names) and valid_sha(version) and sha256(json_bytes(files)).hexdigest() == version)
    for kind, name in names.items():
        ref = files[kind]
        _require(ref["name"] == name and type(ref["bytes"]) is int and 0 < ref["bytes"] <= MAX_BYTES
                 and valid_sha(ref["sha256"]))
    origin = manifest["origin"]
    if origin == "FROZEN_ORIGINALS":
        _require(day == FROZEN_DAY and all(files[k]["sha256"] == sha for k, sha in FROZEN_SHAS.items()))
    else:
        _require(origin == "A_DAILY_POST_CLOSE" and valid_sha(manifest["input_key"]))
    _require(files["script"]["sha256"] == SCRIPT_SHA)


def _original(root: Path, day: str, manifest: dict, kind: str) -> bytes:
    ref = manifest["files"][kind]
    data = _bounded_bytes(root, (day, manifest["version"], ref["name"]), ref["bytes"])
    _require(len(data) == ref["bytes"] and sha256(data).hexdigest() == ref["sha256"])
    return data


def _validated_groups(result: dict) -> tuple[dict[str, list], dict[str, int]]:
    groups = result["groups"]
    _require(set(groups) == set(RISK_GROUPS))
    codes = set()
    tables = {"CORE_LE35": [], "RESERVE_GT35_LE45": [], "unknown": []}
    for kind, risk in RISK_GROUPS.items():
        _require(isinstance(groups[kind], list))
        for row in groups[kind]:
            code = row["code"]
            _require(isinstance(code, str) and re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", code) is not None
                     and code not in codes and row["risk_status"] == risk)
            codes.add(code)
            if kind == "excluded":
                continue
            tier = row["tier"]
            _require(tier in TIER_LABELS and row["white_vs_yellow"] in ("W>Y", "W<Y", "W=Y")
                     and all(type(row[key]) in (float, int) and math.isfinite(row[key]) for key in NUMBERS)
                     and all(row.get(key) is None or isinstance(row[key], str) for key in ("name", "historical_name")))
            tables[tier if kind == "matches" else "unknown"].append(row)
    coverage = result["coverage"]
    scanned = coverage["exact_date_sh_sz_stocks"]
    counts = {
        "core": len(tables["CORE_LE35"]), "reserve": len(tables["RESERVE_GT35_LE45"]),
        "risk_unknown": len(tables["unknown"]), "risk_excluded": len(groups["excluded"]),
        "trend_up": sum(row["white_vs_yellow"] == "W>Y" for row in groups["matches"]), "scanned": scanned,
    }
    _require(type(scanned) is int and scanned >= len(codes)
             and coverage["risk_cleared"] == len(groups["matches"])
             and all(coverage[k] == counts[v] for k, v in (("matches_core", "core"), ("matches_reserve", "reserve"),
                                                           ("risk_unknown", "risk_unknown"), ("risk_excluded", "risk_excluded"))))
    return tables, counts


def _read(root: Path, close_date: str, observation_date: str | None, *, fixed=False, manifest=None) -> dict:
    try:
        day = _date(close_date)
        if not fixed:
            manifest = json.loads(_bounded_bytes(root, (day, "latest.json"), MANIFEST_MAX_BYTES))
        _validate_manifest(manifest, day)
        originals = {kind: _original(root, day, manifest, kind) for kind in ARTIFACT_LABELS}
        view = manifest["view"]
        result = json.loads(originals["result"])
        source = result["source"]
        observation = view["observation_date"]
        next_day = _date(observation)
        _require(view["schema"] == SCHEMA and view["close_date"] == close_date and next_day > day
                 and (observation_date is None or observation_date == observation)
                 and result["task"] == "ACT084-05" and result["used_date"] == day == result["requested_date"] == source["date"]
                 and result["date_fallback"] is False and source["next_trading_session"] == next_day
                 and result["status"] in {"READY", "PARTIAL"} and result["status"] == view["status"]
                 and result["script_sha256"] == SCRIPT_SHA
                 and all(type(record.get(k)) is type(v) and record[k] == v for k, v in SAFETY.items()
                         for record in (result, view)))
        for view_key, source_key in (("source_generation", "generation_id"), ("input_sha256", "input_sha256")):
            _require(valid_sha(source[source_key]) and source[source_key] == view[view_key])
        tables, counts = _validated_groups(result)
        _require(counts == view["counts"])
        risk = result["risk_evidence"]
        _require(risk["close_date"] == day and risk["status"] == view["risk_status"])
        if risk["status"] == "BOUND":
            _require((risk["basis"], risk["status_date"]) in {("EXACT_CLOSE_RISK", day), ("NEXT_SESSION_RISK", next_day)}
                     and risk["basis"] == view["risk_basis"] and risk["status_date"] == _date(view["risk_date"]))
        else:
            _require(risk["status"] == "NOT_AVAILABLE" and counts["core"] == counts["reserve"] == counts["risk_excluded"] == 0)
        return {"manifest": manifest, "tables": tables, "originals": originals}
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError) as problem:
        raise Unavailable("PERFECT_PATTERN_BINDING_UNAVAILABLE") from problem


def read(root: Path, close_date: str, observation_date: str | None = None) -> dict:
    """Read the latest producer release for a deliberately unpinned legacy view."""
    return _read(root, close_date, observation_date)


def attest(publication: dict, ref: dict) -> dict:
    """Retain only the verified metadata needed to reopen the existing originals."""
    manifest = publication["manifest"]
    _require(isinstance(ref, dict) and manifest["version"] == ref.get("publication_version")
             and manifest["files"]["result"]["sha256"] == ref.get("sha256"))
    view = manifest["view"]
    view_keys = ("schema", "close_date", "observation_date", "status", "source_generation", "input_sha256",
                 "risk_status", "risk_basis", "risk_date", "counts", *SAFETY)
    result = {key: manifest[key] for key in ("files", "version", "origin", "input_key") if key in manifest}
    result["view"] = {key: view[key] for key in view_keys if key in view}
    _require(len(json_bytes(result)) <= 8192)
    return result


def read_bound(root: Path, close_date: str, observation_date: str, manifest: dict, ref: dict) -> dict:
    """Open the owner-pinned originals without consulting the producer's latest pointer."""
    try:
        _require(isinstance(manifest, dict) and attest({"manifest": manifest}, ref) == manifest)
    except (KeyError, TypeError, ValueError, RecursionError) as problem:
        raise Unavailable("PERFECT_PATTERN_BINDING_UNAVAILABLE") from problem
    return _read(root, close_date, observation_date, fixed=True, manifest=manifest)


def detail_url(close_date: str, observation_date: str, revision=None) -> str:
    query = urlencode({"observation_date": observation_date})
    if revision is not None:
        query += "&" + urlencode({"revision": revision})
    return f"/api/v4/research/workbench/days/{close_date}/perfect-pattern?{query}"


def publication_material(close: str, observation: str, publication: dict | None, revision=None) -> dict:
    label = "完美图形选股 · CANNOT_CONFIRM"
    if publication is not None:
        counts = publication["manifest"]["view"]["counts"]
        label = (f"完美图形选股 · {counts['core']}核心 / {counts['reserve']}备选 / "
                 f"{counts['risk_unknown']}待核")
    return {"label": label, "url": detail_url(close, observation, revision)}


def material(root: Path, close: str, observation: str) -> dict:
    try:
        return publication_material(close, observation, read(root, close, observation))
    except Unavailable:
        return publication_material(close, observation, None)


def add_material(day: dict, root: Path) -> dict:
    close, observation = day.get("source_date"), day.get("observation_date")
    if not close or not observation:
        return day
    return {**day, "materials": [*day["materials"], material(root, close, observation)]}


def _html_table(title: str, rows: list) -> str:
    if not rows:
        return f"<h2>{title} · 0</h2>"
    fields = ("代码", "名称", "技术档位", "收盘", "500 日分位", "60 日振幅", "防守位", "缩量比", "白黄线", "KDJ J")
    entries = []
    for row in rows:
        name = row.get("name") or (f"{row['historical_name']}（历史）" if row.get("historical_name") else "待核")
        values = (row["code"], name, TIER_LABELS[row["tier"]], f"{row['close']:.2f}", f"{row['close_rank_500']:.2%}",
                  f"{row['amplitude_60']:.2%}", f"{row['cap_k_low']:.2f}", f"{row['volume_ratio']:.2%}",
                  row["white_vs_yellow"], f"{row['kdj_j']:.2f}")
        entries.append("<tr>" + "".join(f"<td>{escape(value)}</td>" for value in values) + "</tr>")
    headings = "".join(f"<th scope='col'>{name}</th>" for name in fields)
    return f"<h2>{title} · {len(rows)}</h2><section><table><thead><tr>{headings}</tr></thead><tbody>{''.join(entries)}</tbody></table></section>"


def detail_html(publication: dict | None, *, revision=None) -> str:
    content = "<p>该日共享产物尚未通过核验 · CANNOT_CONFIRM。</p>"
    if publication is not None:
        manifest, tables = publication["manifest"], publication["tables"]
        view = manifest["view"]
        url = detail_url(view["close_date"], view["observation_date"]).split("?", 1)[0]
        links = []
        for kind, label in ARTIFACT_LABELS.items():
            query = {"sha256": manifest["files"][kind]["sha256"]}
            if revision is not None:
                query["revision"] = revision
            target = escape(f"{url}/original/{kind}?{urlencode(query)}", quote=True)
            links.append(f"<li><a href='{target}'>{label}</a></li>")
        counts = view["counts"]
        content = (
            f"<p>{view['close_date']} 收盘 · {view['observation_date']} 观察 · {view['status']} · 仅供研究</p>"
            f"<p>扫过 {counts['scanned']} 只 · 通过风险核验 {counts['core'] + counts['reserve']} 只 · "
            f"风险待核 {counts['risk_unknown']} 只 · 风险排除 {counts['risk_excluded']} 只</p>"
            f"<details><summary>共享面板来源</summary><p>代次 <code>{view['source_generation']}</code></p>"
            f"<p>输入 SHA-256 <code>{view['input_sha256']}</code></p></details>"
            f"<ul>{''.join(links)}</ul>"
            + _html_table("核心", tables["CORE_LE35"])
            + _html_table("备选", tables["RESERVE_GT35_LE45"])
            + _html_table("风险待核", tables["unknown"])
        )
    return (
        "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'><title>完美图形选股</title>"
        "<style>body{font:1rem system-ui;margin:2rem auto;padding:0 1rem;max-width:75rem}"
        "section{overflow:auto}table{border-collapse:collapse;white-space:nowrap}"
        "td,th{padding:.5rem;border-bottom:1px solid #aaa;text-align:left}</style>"
        f"<main><h1>完美图形选股</h1>{content}</main></html>"
    )
