"""Ephemeral read-only view of V4. No arbitrary proxy, file serving or persistence."""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
import math
from pathlib import Path
import re
import time
import unicodedata
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

PAGE = Path(__file__).resolve().parents[1] / "apps/web/preview/ipad.html"
CN = timezone(timedelta(hours=8))
LIMIT = 8
STAGE = "STAGE_1445_1500"
HOST = "http://127.0.0.1:8873"
MARKETS = {"A": r"(?:SH|SZ|BJ)\.[0-9]{6}", "HK": r"HK\.[0-9]{5}"}
NETWORKS = [IPv4Network(c) for c in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read_api(path, limit):
    with build_opener(ProxyHandler({}), NoRedirect()).open(HOST + path, timeout=4) as r:
        raw = r.read(limit + 1)
        if r.status != 200 or len(raw) > limit:
            raise ValueError("response size/status")
    data = json.loads(raw)
    print("read", path, len(raw), sha256(raw).hexdigest(), flush=True)
    if not isinstance(data, dict) or not all(data.get(k) is False for k in (
        "production_allowed", "orders_sent", "buy_gate_updated"
    )):
        raise ValueError("research boundary")
    return data


def verified_sha(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def number(value):
    if type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e9:
        return value
    return None


def label(value, length):
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", value)
    compact = "".join(c for c in value if c.isalnum())
    # Reject the whole label before truncation, including split and full-width identifiers.
    if (sum(c.isdigit() for c in compact) >= 7
            or re.search(r"[@<>{}\\]|://|www\.|[a-z0-9-]+\.[a-z]{2,}\b|[a-z0-9_]{14,}", value, re.I)
            or re.search(r"微信|手机|邮箱|密码|群号|私信|账户|持仓|电话|联系|转发|账号|开户|邀请码|入群|加群|QQ|https?|telegram|wechat|vx号", compact, re.I)):
        return ""
    return " ".join(value.split())[:length]


def quotes(day):
    data = read_api(f"/api/v4/stage-center/selection?date={day}&stage={STAGE}&limit={LIMIT}", 3000000)
    if not (data.get("trade_date") == day and data.get("stage_id") == STAGE
            and data.get("schema_version") == "stage_center.selection_consumer.v1"
            and data.get("RESEARCH_ONLY") is True and data.get("write_performed") is False
            and data.get("response_source") == "SHARED_STAGE_CENTER"
            and data.get("status") in ("READY", "PARTIAL_WITH_ROWS", "OK")):
        raise ValueError("stage unavailable")
    result = {}
    for market, pattern in MARKETS.items():
        m = data["market_summaries"].get(market) or {}
        if not (m.get("selection_run_id") and verified_sha(m.get("selection_manifest_sha256"))
                and verified_sha(m.get("selection_artifact_sha256"))
                and m.get("status") in ("READY", "PARTIAL_WITH_ROWS", "OK")):
            continue
        rows = []
        for row in data["unified_rows"]:
            if not isinstance(row, dict) or row.get("market") != market:
                continue
            code = str(row.get("code"))
            if not re.fullmatch(pattern, code) or row.get("trade_date") not in (day, None):
                continue
            if row.get("stage_id") not in (STAGE, None):
                continue
            try:
                stamp = datetime.strptime(str(row.get("source_last_bar_time")), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if stamp.strftime("%Y%m%d") != day:
                continue
            rows.append({"code": code, "name": label(row.get("name"), 14),
                         "time": stamp.strftime("%H:%M"), "price": number(row.get("last_price")),
                         "change": number(row.get("current_change_pct"))})
            if len(rows) == LIMIT:
                break
        print("stage", market, m["selection_run_id"], m["selection_manifest_sha256"], len(rows), flush=True)
        result[market] = {"rows": rows, "partial": "PARTIAL" in (data["status"] + m["status"])}
    return result


def bulletins(day):
    data = read_api("/api/v3/research/hourly/latest", 5000000)
    if not (data.get("archive_date") == day and data.get("timezone") == "Asia/Shanghai"
            and data.get("schema_version") == "v3_5.research_hourly_product.v1"
            and data.get("status") == "READY" and data.get("loading_complete") is True
            and data.get("recommendation_status") == "RESEARCH_ONLY"
            and data.get("write_policy") == "read_only" and verified_sha(data.get("source_input_sha256"))):
        raise ValueError("hour unavailable")
    slot = datetime.strptime(day + data["slot"], "%Y%m%d%H%M")
    seen, rows = set(), []
    for row in data["rows"]:
        if not isinstance(row, dict) or row.get("archive_date") != day or row.get("source_type") != "zsxq":
            continue
        if row.get("recommendation_status") != "RESEARCH_ONLY":
            continue
        try:
            stamp = datetime.fromisoformat(str(row.get("published_at")))
        except ValueError:
            continue
        if not stamp.tzinfo or stamp.astimezone(CN).strftime("%Y%m%d") != day:
            continue
        title = label(row.get("source_title"), 52)
        if len(title) < 6 or title in seen:
            continue
        seen.add(title)
        rows.append((stamp.astimezone(CN).strftime("%H:%M"), title))
    print("hour", day, data["slot"], data["source_input_sha256"], len(rows), flush=True)
    return {"slot": slot.strftime("%H:%M"), "rows": sorted(rows, reverse=True)[:12]}


def snapshot():
    now = datetime.now(CN)
    day = now.strftime("%Y%m%d")
    body = {"day": now.strftime("%Y-%m-%d"), "read": now.strftime("%H:%M:%S")}
    for key, loader in (("quotes", quotes), ("news", bulletins)):
        try:
            body[key] = loader(day)
        except (ValueError, KeyError, TypeError, OSError, AttributeError, OverflowError) as exc:
            print("unavailable", key, type(exc).__name__, flush=True)
            body[key] = None
    return json.dumps(body, ensure_ascii=False, allow_nan=False).encode()


class Preview(HTTPServer):
    def verify_request(self, request, client_address):
        request.settimeout(4)
        return client_address[0] == self.peer and time.monotonic() < self.deadline

    def data(self):
        if time.monotonic() >= self.refresh_at:
            self.cached = snapshot()
            self.refresh_at = time.monotonic() + 75
        return self.cached


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.headers.get_all("Host") != ["%s:%s" % self.server.server_address]:
            self.send_error(403)
            return
        if self.path == "/":
            payload, typ = self.server.html, "text/html"
        elif self.path == "/snapshot":
            payload, typ = self.server.data(), "application/json"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", typ + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        print("sent", self.path, len(payload), "iOS9" if "OS 9_" in self.headers.get("User-Agent", "") else "other", flush=True)


def serve(bind, peer, port, seconds):
    local, remote = IPv4Address(bind), IPv4Address(peer)
    if not (bind == peer == "127.0.0.1" or (
        local != remote and any(local in n and remote in n for n in NETWORKS)
        and local in IPv4Network(f"{peer}/24", strict=False)
    )):
        raise ValueError("Require loopback or a specific private address and one LAN peer")
    if not 1 <= seconds <= 1800 or not 1024 <= port <= 65535:
        raise ValueError("Invalid duration/port")
    with Preview((bind, port), Handler) as server:
        server.html = PAGE.read_bytes()
        server.peer, server.refresh_at = peer, 0
        server.deadline = time.monotonic() + seconds
        server.timeout = 1
        print("ready", port, seconds, flush=True)
        try:
            while time.monotonic() < server.deadline:
                server.handle_request()
        except KeyboardInterrupt:
            print("preview stopped by operator", flush=True)
    print("closed", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--bind", default="127.0.0.1")
    cli.add_argument("--peer", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=18935)
    cli.add_argument("--seconds", type=int, default=1200)
    serve(**vars(cli.parse_args()))
