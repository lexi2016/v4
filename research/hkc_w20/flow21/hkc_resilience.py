"""HK-only transport and receipt handling. No selection or scheduling."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from v5_freeze_pack_uploader import FreezePackError as Fail

HKT = ZoneInfo("Asia/Hong_Kong")
LIB = Path.home() / "Library/Application Support"
DATA = LIB / "com.lexi.v35.local/state/data"
EVIDENCE = LIB / "com.lexi.v5.hk-catalyst/continuity"
_clients = threading.local()
TRANSIENT = {408, 429, 500, 502, 503, 504}


def sha(body):
    return hashlib.sha256(body).hexdigest()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def require(ok, reason):
    if not ok:
        raise Fail("HK_ROSTER_PROOF_INVALID", reason)


def write_once(path, doc):
    raw = encode(doc)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(tmp, path)
            except FileExistsError:
                require(not path.is_symlink() and path.read_bytes() == raw, "evidence conflict")
        finally:
            tmp.unlink()
    return sha(raw)


def client():
    if not hasattr(_clients, "session"):
        _clients.session = requests.Session()
    return _clients.session


def seconds(deadline):
    left = (deadline - datetime.now(HKT)).total_seconds()
    if left <= 0:
        raise Fail("HK_SOURCE_DEADLINE", "budget exhausted")
    return left


def pause(n, deadline):
    delay = 2 ** n
    if seconds(deadline) <= delay + 0.25:
        raise Fail("HK_SOURCE_DEADLINE", "retry budget")
    time.sleep(delay)


def fetch(url, params, referer, limit, deadline, *, paged):
    # Paged calls retry the complete collection. Never multiply retry loops.
    deadline = deadline or datetime.now(HKT) + timedelta(seconds=45)
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    for n in range(1 if paged else 3):
        left = seconds(deadline)
        try:
            with client().get(url, params=params, headers=headers, stream=True,
                              allow_redirects=False, timeout=(min(6, left), min(16, left))) as response:
                status = response.status_code
                if status == 200:
                    raw = bytearray()
                    for chunk in response.iter_content(chunk_size=65536):
                        seconds(deadline)
                        raw.extend(chunk)
                        if len(raw) > limit:
                            raise Fail("HK_OFFICIAL_SOURCE_TOO_LARGE", "limit")
                    if not raw:
                        raise Fail("HK_OFFICIAL_SOURCE_EMPTY", "empty body")
                    return bytes(raw)
                if status not in TRANSIENT:
                    raise Fail("HK_OFFICIAL_SOURCE_HTTP_STATUS", str(status))
                reason = "HTTP_" + str(status)
        except requests.exceptions.SSLError as exc:
            raise Fail("HK_SOURCE_TLS", type(exc).__name__) from exc
        except (requests.ConnectionError, requests.Timeout,
                requests.exceptions.ChunkedEncodingError) as exc:
            reason = type(exc).__name__
            if "RemoteDisconnected" in str(exc):
                reason = "RemoteDisconnected"
        except requests.RequestException as exc:
            raise Fail("HK_SOURCE_PROTOCOL", type(exc).__name__) from exc
        print(json.dumps(dict(stage="HK_TRANSPORT", host=requests.utils.urlparse(url).hostname,
                              reason=reason, attempt=n+1)), file=sys.stderr, flush=True)
        if paged or n == 2:
            raise Fail("HK_SOURCE_TRANSIENT", reason)
        pause(n, deadline)


@dataclass(frozen=True)
class Gap:
    code: str
    reason: str


def snapshot(previous, target):
    # Verify both independent HK import receipt and the producer's input digest.
    stamp = previous.strftime("%Y%m%d")
    rel = f"hkconnect_close_snapshots/{stamp}.json"
    path, receipt = DATA / rel, DATA / "receipts" / rel
    cutoff = datetime.combine(target, datetime.min.time(), HKT).replace(hour=8, minute=30)
    require(previous.year == target.year == 2026 and previous < target, "session")
    for p in (path, receipt):
        require(p.is_file() and not p.is_symlink() and p.stat().st_mtime < cutoff.timestamp(),
                "missing, linked or late prior evidence")
    raw, signature = path.read_bytes(), receipt.read_bytes()
    data = json.loads(raw)
    digest = sha(encode(data))
    require(json.loads(signature) == dict(payload_path=rel, schema_version="v3_import_receipt.v1",
                                         source_sha256=digest, trade_date=stamp), "receipt digest")
    mode = "FUTU_FULL_HKCONNECT_CLOSE_SNAPSHOT"
    rows = data["rows"]
    require(data["trade_date"] == stamp and data["status"] == "READY"
            and data["schema_version"] == "v3_5.hkconnect_close_snapshot.v1"
            and data["source_mode"] == mode and data["coverage_ratio"] == 1
            and data["universe_count"] == data["same_date_row_count"] == len(rows) >= 600
            and all(data[k] is False for k in ("orders_sent", "production_allowed", "buy_gate_updated")),
            "incomplete close")
    cap = dict(data["source_capture"])
    claimed = cap.pop("source_sha256")
    plates = ["HK.GangGuTong", "HK.LIST1922"]
    require(cap["plate_codes"] == plates and cap["provider"] == "FUTU_OPENAPI"
            and cap["api"] == "get_market_snapshot" and cap["timestamp_field"] == "update_time"
            and cap["timezone"] == "Asia/Shanghai"
            and claimed == data["source_input_sha256"] == sha(encode(dict(
                trade_date=stamp, plate_codes=plates, rows=rows, source_capture=cap))), "input digest")
    queried = datetime.fromisoformat(cap["queried_at"])
    require(queried.tzinfo and queried.astimezone(HKT).date() == previous and
            queried.astimezone(HKT).strftime("%H:%M") >= "16:10" and queried < cutoff, "prior clock")
    names = {}
    for row in rows:
        code = row["code"]
        require(re.fullmatch(r"HK[.]\d{5}", code) and row["trade_date"] == stamp
                and row["source"] == mode and code[3:] not in names and row["name"]
                and row["update_time"].startswith(previous.isoformat()+" ")
                and row["close"] > 0 and row["pre_close"] > 0, "row identity")
        names[code[3:]] = row["name"]
    return names, dict(roster_sha256=sha(raw), roster_receipt_sha256=sha(signature),
                       roster_canonical_sha256=digest, source_input_sha256=claimed)


def tag_classes(day, raw, parsed):
    # A small security-type proof only, not another stock universe.
    return dict(date=day.isoformat(), sse_sha256=sha(raw), codes_sha256=sha(encode(sorted(parsed))),
                etf=sorted(k for k, row in parsed.items() if row[2] == "ETF"))


def save_classes(day, raw, parsed):
    proof = tag_classes(day, raw, parsed)
    root = EVIDENCE / "types" / day.isoformat()
    # Both jobs may observe different raw serializations. Keep each source binding.
    write_once(root / (sha(encode(proof)) + ".json"), proof)
    return proof


def prior_classes(previous, names):
    root = EVIDENCE / "types" / previous.isoformat()
    observed = []
    for p in sorted(root.glob("*.json")):
        require(not p.is_symlink(), "type proof link")
        raw = p.read_bytes()
        item = json.loads(raw)
        require(p.stem == sha(raw) and item["date"] == previous.isoformat()
                and item["codes_sha256"] == sha(encode(sorted(names)))
                and re.fullmatch("[0-9a-f]{64}", item["sse_sha256"]), "type proof binding")
        require(not observed or observed[0]["etf"] == item["etf"], "inconsistent type proof")
        observed.append(item)
    require(observed, "no prior type proof")
    return observed[0]


def fallback(previous, target, cause, current=None):
    names, proof = snapshot(previous, target)
    types = current if current is not None else prior_classes(previous, names)
    require(types["codes_sha256"] == sha(encode(sorted(names))) and
            set(types["etf"]).issubset(names) and 0 < len(types["etf"]) < len(names), "class scope")
    etfs = set(types["etf"])
    # Prior close verifies combined membership, not which lane is open today.
    stocks = {code: dict(name=name, name_source="T1_HKCONNECT_CLOSE", lanes=[])
              for code, name in names.items() if code not in etfs}
    proof.update(roster_mode="T1_FALLBACK", asof_date=previous.isoformat(),
                 target_date=target.isoformat(), current_eligibility_verified=False,
                 reason=cause.code, detail=cause.reason, eligible_stocks=len(stocks),
                 ETF_excluded=len(etfs), type_proof=types, research_only=True)
    write_once(EVIDENCE / "fallback" / target.isoformat() / (sha(encode(proof))+".json"), proof)
    print(json.dumps(proof, ensure_ascii=False), file=sys.stderr, flush=True)
    return stocks, proof


def checkpoint(window, lang, raw, rows):
    # Preserve HKEX titles even when the eligibility source fails. No buy list here.
    records = []
    for row in rows:
        when = datetime.strptime(row["DATE_TIME"], "%d/%m/%Y %H:%M").replace(tzinfo=HKT)
        if not window.start < when <= window.cutoff:
            continue
        codes = sorted(set(re.findall(r"(?<!\d)\d{5}(?!\d)", row["STOCK_CODE"])))
        if codes:
            records.append(dict(news_id=str(row["NEWS_ID"]), codes=codes,
                                published_at=when.isoformat(), title=row["TITLE"],
                                path=row["FILE_LINK"], boundary=when == window.cutoff))
    doc = dict(target=window.target.isoformat(), language=lang, provider_sha256=sha(raw),
               status="HKEX_INDEX_ONLY", eligibility="UNVERIFIED", rows=records)
    path = EVIDENCE / "announcements" / window.stamp / (lang+"-"+sha(raw)+".json")
    digest = write_once(path, doc)
    print(json.dumps(dict(stage="HKEX_INDEX_ONLY", lang=lang, rows=len(records),
                          sha256=digest, file=path.name)), flush=True)
    return digest
