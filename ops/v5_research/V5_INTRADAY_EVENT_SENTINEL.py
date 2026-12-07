"""V5 two-minute official flash sentinel and 08:30 exchange-observation check."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import re
import sqlite3
import time as runtime_time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .v5_event_calendar import BJT, FIXED_FLAGS, is_sealed, source_link

POLL_SECONDS = 120
MAX_EVENT_AGE = timedelta(minutes=8)
MAX_RESPONSE_BYTES = 2_000_000
MAINLAND_SESSIONS = ((time(9, 30), time(11, 30)), (time(13), time(15)))
ENDPOINTS = {
    "CLS": "https://m.cls.cn/telegraph",
    "EASTMONEY": "https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_1_.html",
    "WALLSTREETCN": "https://api.wallstreetcn.com/apiv1/content/lives?channel=global-channel&limit=30",
}
SOURCE_DOMAINS = {"CLS": "cls.cn", "EASTMONEY": "eastmoney.com", "WALLSTREETCN": "wallstreetcn.com"}
COMMODITIES = {
    "COMEX_GC": ("黄金", r"COMEX黄金期货|纽约黄金期货", "USD"),
    "COMEX_SI": ("白银", r"COMEX白银期货|纽约白银期货", "USD"),
    "NYMEX_CL": ("原油", r"NYMEX(?:WTI)?原油期货|WTI原油期货", "USD"),
    "COMEX_HG": ("铜", r"COMEX期铜|COMEX铜期货|纽约铜期货", "USD"),
    "GFEX_LC": ("碳酸锂", r"广期所碳酸锂期货|碳酸锂主力合约", "CNY"),
}
QUOTE_DOMAINS = {
    "COMEX_GC": "cmegroup.com", "COMEX_SI": "cmegroup.com", "NYMEX_CL": "cmegroup.com",
    "COMEX_HG": "cmegroup.com", "GFEX_LC": "gfex.com.cn",
}
REGULATOR = re.compile(r"(?:中共中央政治局|中央政治局|政治局会议|国务院常务会议|国常会|中国人民银行|央行|中国证监会|证监会|国家发改委|国家发展改革委|工信部|工业和信息化部|财政部|商务部|国家能源局|国家金融监督管理总局)")
POLICY_ACTION = re.compile(r"(?:召开(?:了)?会议|(?:会议|国常会).{0,8}(?:召开|指出|审议|通过|部署)|(?:发布|印发|审议通过|宣布|决定|获批|实施|启动|正式施行).{0,28}(?:办法|政策|通知|规则|规定|方案|意见|标准|措施|条例|指引|降准|降息|国债|监管)|(?:决定|宣布).{0,12}(?:下调|上调|开展|买入|降准|降息))")
POLITICAL_MEETING_HELD = re.compile(r"(?:中共中央政治局会议|中央政治局会议|政治局会议|国务院常务会议|国常会)(?:今日|当日|已经|正式)?(?:召开|举行)")
CONFERENCE = re.compile(r"(?:大会|展会|发布会|峰会|论坛|CES|MWC|COMPUTEX|GTC)", re.I)
CONFERENCE_RELEASE = re.compile(r"(?:现场|会上|正式|全球首次|全球首发|首次|重磅).{0,10}(?:发布|推出|亮相)|超预期.{0,10}(?:发布|推出)")
CONFERENCE_SUBSTANCE = re.compile(r"(?:架构|芯片|产品|模型|量产|工艺|标准|技术路线|设备|系统|处理器|药物|关键结果|临床|平台|解决方案|生产线|生态计划)")
ROUTINE_CONFERENCE = re.compile(r"(?:会议日程|议程|会议通知|报名|参会|名单|邀请函|日程安排|筹备|召开预告)")
CLAUSE_END = re.compile(r"[。；！？;!?\n，,]+")
GIANTS = re.compile(r"(?:英伟达|NVIDIA|微软|Microsoft|苹果公司|Apple|特斯拉|Tesla|OpenAI|谷歌|Google|亚马逊|Amazon|LG新能源|LG\s*Energy\s*Solution|三星电子|台积电|TSMC|ASML|华为|比亚迪|宁德时代|中国电信|中国移动)", re.I)
GIANT_ACTION = re.compile(r"(?:(?:提交|披露|递交|发布|申报).{0,14}NT[ -]*10[ -]*Q|NT[ -]*10[ -]*Q.{0,12}(?:提交|披露|递交|公告|申报)|(?:宣布|公告|确认|披露|决定|正式).{0,8}(?:全球停产|全面停产|重大收购|战略合作|终止生产|停止生产|全球首发|破产重整|(?:暂停|停止|终止)(?:其|旗下)?(?:全球|全部|所有).{0,12}(?:生产|运营)))", re.I)
FORWARD_OR_HEDGED = re.compile(r"(?:网传|谣言|传闻|传称|传出|据悉可能|市场猜测|未(?:提交|决定|宣布|发布|停产)|并未|不会|不实|将于.{0,18}(?:召开|发布)|(?:提议|拟于|拟召开|有望|预计|可能|计划).{0,12}(?:发布|召开|停产|降准|降息)|(?:否认|辟谣|澄清).{0,26}(?:停产|降准|降息|收购|公告))")
MOVE = re.compile(r"(?:日内|盘中|较前结算)(?:涨幅|跌幅|上涨|下跌|上升|下降|涨|跌)(?:扩大)?(?:至|超|超过|触及|达|报)?\s*([+-]?\d+(?:\.\d+)?)\s*%")
DOWN = re.compile(r"日内跌|盘中跌|日内下|盘中下|较前结算跌|较前结算下")


@dataclass(frozen=True)
class Flash:
    provider: str
    item_id: str
    url: str
    published_at_bjt: datetime
    title: str
    summary: str = ""


@dataclass(frozen=True)
class Trigger:
    kind: str
    group_key: str
    instrument: str = ""
    percent: float | None = None


def clean_text(value):
    value = html.unescape(str(value or ""))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", value)).strip()


def local_time(value):
    if not isinstance(value, str) or len(value) <= 10:
        raise ValueError("source observation has no clock")
    local = datetime.fromisoformat(value)
    if local.tzinfo is None or local.utcoffset() is None:
        raise ValueError("source observation lacks timezone")
    return local.astimezone(BJT)


def is_source_domain(url, domain):
    if not source_link(url):
        return False
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    return (not parsed.port or parsed.port == 443) and (host == domain or host.endswith("." + domain))


def fetch_text(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json,text/html;q=0.9"})
    with urlopen(request, timeout=8) as response:
        if urlsplit(response.geturl()).hostname != urlsplit(url).hostname:
            raise ValueError("unexpected provider redirect")
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if not body or len(body) > MAX_RESPONSE_BYTES:
            raise ValueError("empty or oversized provider response")
        return body.decode("utf-8")


def parse_feed(provider, body):
    if provider == "CLS":
        match = re.search(r"__NEXT_DATA__\s*=\s*", body)
        if not match:
            raise ValueError("CLS SSR dataset missing")
        root, _ = json.JSONDecoder().raw_decode(body[match.end():])
        rows = root["props"]["initialState"]["roll_data"]
        if not isinstance(rows, list):
            raise ValueError("CLS response roll_data must be a list")
        return [Flash(provider, str(r["id"]), f"https://www.cls.cn/detail/{r['id']}",
                      datetime.fromtimestamp(r["ctime"], BJT), clean_text(r.get("title")), clean_text(r.get("brief") or r.get("content")))
                for r in rows if not r.get("is_ad")]
    if provider == "EASTMONEY":
        match = re.match(r"\s*(?:var\s+ajaxResult\s*=\s*)?", body)
        root, _ = json.JSONDecoder().raw_decode(body[match.end():])
        rows = root["LivesList"]
        if root.get("rc") != 1 or not isinstance(rows, list):
            raise ValueError("Eastmoney response rejected")
        return [Flash(provider, str(r["id"]), r.get("url_w") or r.get("url_unique") or r["url_m"],
                      datetime.strptime(r["showtime"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJT),
                      clean_text(r.get("title") or r.get("simtitle")), clean_text(r.get("digest") or r.get("simdigest"))) for r in rows]
    if provider == "WALLSTREETCN":
        root = json.loads(body)
        rows = root["data"]["items"]
        if root.get("code") != 20000 or not isinstance(rows, list):
            raise ValueError("WallstreetCN response rejected")
        return [Flash(provider, str(r["id"]), r.get("uri") or f"https://wallstreetcn.com/livenews/{r['id']}",
                      datetime.fromtimestamp(r["display_time"], BJT), clean_text(r.get("title")), clean_text(r.get("content_text") or r.get("content"))) for r in rows]
    raise ValueError("unsupported provider")


def canonical_subject(title, summary):
    sample = title or summary[:100]
    sample = re.sub(r"^(?:财联社|华尔街见闻|东财快讯|东方财富|新华社)?\s*(?:\d{1,2}月\d{1,2}日)?电[：:，,\s]*", "", sample)
    return re.sub(r"[\W_]+", "", sample.casefold())


def commodity_trigger(content, publish_day):
    for instrument, (_, aliases, _) in COMMODITIES.items():
        match = re.search(rf"(?:{aliases})[^。；;]{{0,16}}?({MOVE.pattern})", content, re.I)
        if not match:
            continue
        value = float(match.group(2))
        if not math.isfinite(value) or abs(value) < 2:
            continue
        pct = -abs(value) if DOWN.search(match.group(1)) else abs(value)
        direction = "DOWN" if pct < 0 else "UP"
        return Trigger("COMMODITY_MOVE", f"{publish_day}:{instrument}:{direction}", instrument, pct)
    return None


def evidence_clauses(text):
    parts = [part.strip() for part in CLAUSE_END.split(text) if part.strip()]
    for index, part in enumerate(parts):
        if FORWARD_OR_HEDGED.search(part):
            continue
        yield part
        if index + 1 < len(parts) and re.search(r"(?:公告|发布|宣布|披露|决定)$", part):
            next_part = parts[index + 1]
            if re.match(r"^(?:决定|中止|终止|暂停|启动|实施|审议|通过|降低|下调|上调|将暂停)", next_part) and not FORWARD_OR_HEDGED.search(next_part):
                yield part + next_part


def subject_action(clause, subject, action, distance=24):
    for match in subject.finditer(clause):
        candidate = action.search(clause, match.end())
        if candidate and candidate.start() - match.end() <= distance:
            intervening = clause[match.end():candidate.start()]
            if not re.search(r"(?:券商|分析师|市场人士|媒体|研判|观点|访谈|回顾|预计|据传|合作方|合作伙伴|供应商|分销商|客户|承包商|代工厂)", intervening):
                return True
    return False


def classify_flash(flash):
    clauses = (*evidence_clauses(flash.title), *evidence_clauses(flash.summary[:1200]))
    kind = None
    for clause in clauses:
        commodity = commodity_trigger(clause, flash.published_at_bjt.date())
        if commodity is not None:
            return commodity
        if POLITICAL_MEETING_HELD.search(clause) or subject_action(clause, REGULATOR, POLICY_ACTION):
            kind = "POLICY"
            break
        official_release = (not ROUTINE_CONFERENCE.search(clause) and bool(CONFERENCE_SUBSTANCE.search(clause))
                            and subject_action(clause, CONFERENCE, CONFERENCE_RELEASE))
        if official_release or subject_action(clause, GIANTS, GIANT_ACTION, 18):
            kind = "INDUSTRY_OR_ISSUER"
            break
    if kind is None:
        return None
    canonical = canonical_subject(flash.title, flash.summary)
    if len(canonical) < 6:
        return None
    fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
    return Trigger(kind, f"{flash.published_at_bjt.date()}:{kind}:{fingerprint}")


def market_is_open(observed, trading_days):
    clock = observed.astimezone(BJT)
    return (not is_sealed(clock.date()) and clock.date() in trading_days
            and any(start <= clock.time().replace(tzinfo=None) <= end for start, end in MAINLAND_SESSIONS))


def read_provider(provider, fetcher, observed):
    try:
        all_rows = parse_feed(provider, fetcher(ENDPOINTS[provider]))
        domain = SOURCE_DOMAINS[provider]
        rows = [row for row in all_rows if row.item_id and is_source_domain(row.url, domain) and
                not is_sealed(row.published_at_bjt.date()) and row.published_at_bjt <= observed]
        skipped = len(all_rows) - len(rows)
        newest = max((row.published_at_bjt for row in rows), default=None)
        status = "FRESH" if newest and observed - newest <= MAX_EVENT_AGE else "STALE_OR_QUIET"
        if skipped:
            status += "_HAS_REJECTED"
        return rows, {"status": status, "rows": len(rows), "rejected": skipped, "newest_bjt": newest.isoformat() if newest else None}
    except HTTPError as err:
        err.close()
        return [], {"status": "SOURCE_HTTP_ERROR", "http_status": err.code}
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as err:
        return [], {"status": "SOURCE_UNAVAILABLE", "error_type": type(err).__name__}


def persist_alerts(path, flash_triggers, observed):
    alerts = []
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS research_alerts (
            event_key TEXT PRIMARY KEY, source_identity TEXT NOT NULL UNIQUE,
            observed_at_bjt TEXT NOT NULL, payload TEXT NOT NULL)""")
        for flash, trigger in flash_triggers:
            row = {**asdict(trigger), "source": flash.provider, "source_id": flash.item_id,
                   "title": flash.title or flash.summary[:160], "url": flash.url,
                   "published_at_bjt": flash.published_at_bjt.isoformat(), "observed_at_bjt": observed.isoformat(),
                   **FIXED_FLAGS}
            cursor = db.execute("INSERT OR IGNORE INTO research_alerts VALUES (?, ?, ?, ?)",
                                (trigger.group_key, f"{flash.provider}:{flash.item_id}", observed.isoformat(),
                                 json.dumps(row, ensure_ascii=False, sort_keys=True)))
            if cursor.rowcount == 1:
                alerts.append(row)
    return alerts


def poll_once(path, observed, trading_days, fetcher=fetch_text):
    if observed.tzinfo is None or observed.utcoffset() is None:
        raise ValueError("poll observation requires timezone")
    observed = observed.astimezone(BJT)
    if not market_is_open(observed, trading_days):
        return {"status": "OUTSIDE_TRADING_SESSION", "alerts": [], "sources": {}, **FIXED_FLAGS}
    with ThreadPoolExecutor(max_workers=len(ENDPOINTS)) as pool:
        provider_tasks = {name: pool.submit(read_provider, name, fetcher, observed) for name in ENDPOINTS}
        results = {name: task.result() for name, task in provider_tasks.items()}
    comparisons = []
    for rows, _ in results.values():
        for flash in rows:
            if flash.published_at_bjt.date() == observed.date() and observed - flash.published_at_bjt <= MAX_EVENT_AGE:
                trigger = classify_flash(flash)
                if trigger is not None:
                    comparisons.append((flash, trigger))
    comparisons.sort(key=lambda item: (item[0].published_at_bjt, item[0].provider, item[0].item_id))
    alerts = persist_alerts(path, comparisons, observed)
    sources = {name: status for name, (_, status) in results.items()}
    status = "POLL_OK" if all(v["status"] == "FRESH" for v in sources.values()) else "POLL_SOURCE_GAP"
    return {"status": status, "observed_at_bjt": observed.isoformat(), "alerts": alerts, "sources": sources, **FIXED_FLAGS}


def overnight_commodity_report(target, observed, rows):
    """Compare one exact futures contract to its prior official settlement, if available."""
    if observed.tzinfo is None or observed.utcoffset() is None or is_sealed(target):
        raise ValueError("invalid overnight observation scope")
    cutoff = datetime.combine(target, time(8, 30), BJT)
    overnight_start = datetime.combine(target - timedelta(days=1), time(16), BJT)
    source_rows = {}
    for row in rows:
        instrument = row.get("instrument")
        if instrument not in COMMODITIES or instrument in source_rows:
            raise ValueError(f"unsupported or duplicate overnight instrument {instrument!r}")
        source_rows[instrument] = row
    results = []
    for instrument, (name, _, currency) in COMMODITIES.items():
        current = {"name": name, "instrument": instrument, "label": "CANNOT_CONFIRM", "status": "AWAITING_0830",
                   "reason": ["08:30 隔夜读数待形成"], **FIXED_FLAGS}
        candidate = source_rows.get(instrument)
        if observed >= cutoff:
            current.update(status="SOURCE_OR_SESSION_MISSING", reason=["缺对应交易所同一合约的隔夜价与前结算"])
            if instrument == "GFEX_LC" and candidate is None:
                current.update(status="REGULAR_SESSION_NOT_STARTED", reason=["广期所碳酸锂常规日盘 09:00 开始，08:30 未取得同合约隔夜观测"])
        if observed >= cutoff and candidate:
            try:
                last, base = candidate["latest_price"], candidate["reference_price"]
                published = local_time(candidate["published_at_bjt"])
                latest = local_time(candidate["observed_at_bjt"])
                reference = local_time(candidate["reference_asof_bjt"])
                contract = candidate.get("contract", "")
                if (not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (last, base))
                        or last <= 0 or base <= 0 or candidate.get("reference_kind") != "PRIOR_OFFICIAL_SETTLEMENT"
                        or not contract or contract != candidate.get("reference_contract") or candidate.get("currency") != currency
                        or candidate.get("session_date") != target.isoformat() or not (reference < latest <= published <= cutoff)
                        or latest < overnight_start or latest - reference > timedelta(days=5)
                        or any(is_sealed(v.date()) for v in (reference, latest, published))
                        or not is_source_domain(candidate.get("url"), QUOTE_DOMAINS[instrument])):
                    raise ValueError("unbound contract/session")
                pct = 100 * (last - base) / base
                label = "OVERNIGHT_MOVE" if abs(pct) >= 2 else "BELOW_2PCT"
                current.update(label=label, status="SOURCE_BOUND", pct=pct, url=candidate["url"],
                               visible_at_bjt=published.isoformat(), reason=[f"{contract} {currency} 同合约对前结算 {pct:+.2f}%"])
            except (KeyError, TypeError, ValueError):
                current.update(status="SOURCE_OR_SESSION_MISMATCH", reason=["交易所来源、时钟、合约或结算基准未通过"])
        results.append(current)
    return results


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--overnight", action="store_true")
    cli.add_argument("--state", type=Path)
    cli.add_argument("--trading-days", type=Path)
    cli.add_argument("--target-date", type=date.fromisoformat)
    cli.add_argument("--commodity-input", type=Path)
    arg = cli.parse_args(argv)
    if arg.overnight:
        if arg.target_date is None:
            cli.error("--overnight requires --target-date")
        observations = json.loads(arg.commodity_input.read_text(encoding="utf-8")) if arg.commodity_input else []
        print(json.dumps(overnight_commodity_report(arg.target_date, datetime.now(BJT), observations), ensure_ascii=False), flush=True)
        return 0
    if not arg.state or not arg.trading_days:
        cli.error("real-time runs require --state and --trading-days")
    trading_days = {date.fromisoformat(x) for x in json.loads(arg.trading_days.read_text(encoding="utf-8"))}
    if not trading_days or any(is_sealed(day) for day in trading_days):
        cli.error("a nonempty trading-day projection outside the sealed range is required")
    while True:
        now = datetime.now(BJT)
        started = runtime_time.monotonic()
        result = poll_once(arg.state, now, trading_days)
        if not arg.serve or result["status"] != "OUTSIDE_TRADING_SESSION":
            print(json.dumps(result, ensure_ascii=False), flush=True)
        if not arg.serve or now.date() > max(trading_days):
            break
        runtime_time.sleep(max(0.1, POLL_SECONDS - (runtime_time.monotonic() - started)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
