"""V5-119 public filing clock binding and event rules.

Derived from independently reviewed V5-119 source SHA-256
8d91a96274a464a8a771df0e3912e28eae930fbae7e354b751794b700d9e09a0.
The standalone research entry owns the run window and output boundary.
V5-121 scopes out explicit interim analysis sample-event-count progress.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time as local_time, timedelta
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
import subprocess
from threading import Lock
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

MARKET_CALENDAR = Path(__file__).resolve().parents[3] / "contracts" / "market_calendar_2026.json"
FROZEN_TARGET = date(2026, 12, 7)
BJT = ZoneInfo("Asia/Shanghai")
TRADE_DATE = FROZEN_TARGET
QUERY_START = TRADE_DATE - timedelta(days=5)
CUTOFF = datetime.combine(TRADE_DATE, local_time(9, 15), BJT)
OBSERVED_BEFORE = min(CUTOFF, datetime.now(BJT))
DATE_RANGE = f"{QUERY_START}~{TRADE_DATE}"
CLOCK_CONTRACT = "V5_119_TRUSTED_INDEPENDENT_CLOCK_V3"
SEALED_START, SEALED_END = date(2026, 11, 23), date(2026, 11, 27)
BASE = "https://www.cninfo.com.cn"
INDEX = BASE + "/new/commonUrl?url=disclosure%2Flist%2Fsearch"
QUERY = BASE + "/new/hisAnnouncement/query"
DIRECTORY = BASE + "/new/data/szse_stock.json"
STATIC = "https://static.cninfo.com.cn/"
EM_CATALOG = "https://np-anotice-stock.eastmoney.com/api/security/ann"
EM_REFERER = "https://data.eastmoney.com/notices/hsa/"
EM_CODE = re.compile(r"AN\d{12,23}")
HKEX_ISSUER_ALIASES = {"688062.SH": "02493"}
ISSUER_CLOCK_HOSTS = {"688062.SH": ("www.mabwell.com", "mabwell.com")}
RULES = {
    "RESEARCH_ONLY": True,
    "FIT": 0,
    "orders_sent": False,
    "production_allowed": False,
    "buy_gate_updated": False,
}
POSITIVE = {
    "MAJOR_CONTRACT": r"签(?:署|订).{0,26}(?:重大|日常经营).{0,10}(?:合同|订单)|(?:签署|签订)(?:的)?重大合同",
    "AWARDED_TENDER": r"(?:中标|中选)(?:通知书|结果|的公告)|(?:收到|确定为).{0,30}(?:中标|中选)|关于.{0,25}(?:项目|合同)中标",
    "REORG_APPROVED": r"(?:同意|获得|取得|收到).{0,40}(?:重大资产重组|发行股份购买资产).{0,25}(?:注册|批复)|(?:重大资产重组|发行股份购买资产).{0,45}(?:获|已获|获得|收到).{0,30}(?:批复|注册)",
    "RESUMPTION": r"(?:公司股票|股票).{0,12}(?:将于.{0,20})?复牌|复牌(?:的公告|公告)",
    "DELIVERY": r"(?:首批|正式|如期|已经|已|完成).{0,15}交付|交付(?:完成|验收)",
    "DRUG_APPROVAL": r"(?:获得|收到|取得).{0,26}(?:药品注册证书|药品注册批准|上市许可|医疗器械注册证)|药品注册(?:获批|批准)",
    "CLINICAL_MILESTONE": r"(?:III\s*期|Ⅲ\s*期|3\s*期|三期|期中分析|主要终点|揭盲|突破性(?:疗法|治疗))",
    "LICENSE_OUT": r"(?:对外授权|出海授权|授权许可|许可协议|对外许可|许可输出|授权输出|授予|授权予|许可给|license[ -]?out)",
}
PHASE_THREE = re.compile(r"(?<![A-Za-z0-9])(?:III|3|三)\s*期(?!间)", re.I)
CLINICAL_RESULT = re.compile(
    r"(?:达到|达成|实现|满足).{0,8}(?:预设)?主要终点|主要终点.{0,8}(?:达到|达成)|"
    r"(?:已完成|完成|正式).{0,8}揭盲|揭盲.{0,8}(?:已完成|完成)"
)
CLINICAL_DESIGNATION = re.compile(
    r"(?:获(?:得|授予)?|取得|被.{0,12}纳入|正式纳入).{0,14}突破性(?:疗法|治疗)(?:认定|资格|品种|程序)?"
)
CLINICAL_PENDING = re.compile(
    r"尚未|未能|未达|未满足|失败|阴性|终止|搁置|拟(?:进行|开展|完成|揭盲|于)|"
    r"预计|计划|待(?:开展|进行|公布|完成|揭盲)|申请.{0,10}突破性"
)
CLINICAL_NEGATIVE = re.compile(
    r"未达到|未达成|未满足|未实现.{0,10}(?:主要终点|临床获益|治疗获益)|"
    r"未.{0,4}(?:达到|显示|观察到|证实|见).{0,12}(?:统计(?:学)?(?:显著|意义)|临床获益|治疗获益|疗效)|"
    r"无.{0,5}(?:统计(?:学)?(?:显著性|意义)|显著差异|有效性|临床获益|治疗获益|疗效)|"
    r"(?:不具有|不具备|未获得|未取得|未显示|缺乏).{0,8}统计(?:学)?(?:显著性|意义)|"
    r"(?:疗效|临床获益|治疗获益).{0,8}(?:不显著|未见显著改善|未经证实|不足)|"
    r"疗效失败|试验失败|结果阴性|差异不显著"
)
CLINICAL_EVENT_COUNT_PROGRESS = re.compile(
    r"(?:方案)?预设(?:的)?(?:期中|中期)分析(?:所需|的)?事件(?:数量|数)(?:尚|目前|暂)?未达到"
)
LICENSE_OUT_DIRECTION = re.compile(
    r"对外(?:授权|许可)|出海授权|许可输出|授权输出|license[ -]?out|"
    r"(?:^|[。；;，,:：]|由)(?:本公司|公司|发行人|我司)(?:作为许可方|作为授权方)?"
    r"(?:已|将|正式|根据协议|依据协议|向[^。；;，,]{1,18}|(?:相关|指定地区|独家商业化|独家开发)?(?:权利|权益)){0,3}"
    r"(?:授予|许可给|许可予|授权予|授权给)|"
    r"(?:^|[。；;，,:：])(?:本公司|公司|发行人|我司)作为(?:许可方|授权方)[，,]"
    r"(?:向[^。；;，,]{1,18})?(?:授予|许可给|许可予|授权予|授权给)",
    re.I,
)
LICENSE_IN_DIRECTION = re.compile(
    r"许可引进|授权引进|引进授权|license[ -]?in|(?:本公司|发行人|我司)作为(?:被许可方|受许可方)|"
    r"(?:授予|授权予|授权给|许可予|许可给)(?:了|给)?(?:本公司|发行人|我司)|"
    r"(?:公司|本公司).{0,12}(?:获授|取得|获得).{0,12}(?:独家|独占|许可)(?:授权|商业化|开发|权益|权利)",
    re.I,
)
LICENSE_EXECUTED = re.compile(r"签(?:署|订)|生效|达成.{0,12}协议|完成.{0,10}(?:授权|许可)")
LICENSE_PENDING = re.compile(r"尚未|未签|未生效|待生效|拟生效|拟于|拟与|预计|计划|磋商|谈判中|正在.{0,6}(?:商议|谈判)|备忘录|不具.{0,4}约束")
LICENSE_EFFECTIVENESS_PENDING = re.compile(
    r"生效.{0,6}(?:尚待|有待|仍待|须待|尚需|需经|须经).{0,8}(?:登记|备案|审批|批准|核准)|"
    r"(?:尚待|有待|仍待|须待|尚需|需经|须经).{0,8}(?:登记|备案|审批|批准|核准).{0,10}(?:方可|后才|后方可)生效"
)
RISK = {
    "UNLOCK": r"(?:解除限售|限售股.{0,15}上市流通|解禁|限售股份.{0,15}上市流通)",
    "ST": r"(?:被实施|继续实施|叠加实施|实施).{0,12}(?:其他风险警示|退市风险警示)",
    "DELIST": r"(?:强制退市|终止上市|摘牌|退市整理期)",
    "INVESTIGATION": r"(?:收到.{0,40}(?:立案|行政处罚(?:事先)?告知)|涉嫌.{0,20}立案|立案调查|被立案)",
    "INQUIRY": r"(?:问询函|关注函|监管工作函)",
    "OVERDUE": r"(?:债务|借款|贷款|债券|应付款项|担保).{0,12}(?:已)?逾期|逾期.{0,12}(?:债务|借款|贷款)",
    "LARGE_REDUCTION": r"(?:股份减持|减持股份|减持计划|拟减持|减持不超过|减持公司股份)",
}
NON_HARD_POSITIVE = re.compile(
    r"公示|候选|框架|意向|拟签|尚未签|终止|取消|延期|撤销|未获|未能|未收到|"
    r"暂未|继续停牌|失败|筹划|停复牌.{0,5}(?:安排|进展)|申请.{0,8}复牌"
)
NON_CURRENT_RISK = re.compile(
    r"(?:不|未|不存在|不会)(?:再)?(?:被)?(?:构成|触及|发生|面临|实施)?(?:逾期|强制退市|终止上市)|"
    r"(?:撤[销回]|解除)(?:.{0,8})(?:风险警示|立案|退市)|"
    r"(?:立案|调查)(?:.{0,8})(?:结案|终结)|已全部偿还|已妥善化解"
)
ST_NAME = re.compile(r"^(?:[＊*]ST|ST)(?=[\u3400-\u9fffA-Z0-9])", re.I)
ST_TITLE_PREFIX = re.compile(r"^(?:[＊*]ST|ST)[^:：]{1,14}[:：]", re.I)
UNLOCK_BODY = re.compile(
    r"(?:本次.{0,22}(?:解除限售|上市流通|解禁)|(?:解除限售|上市流通|解禁)数量)"
    r".{0,90}?占(?:公司)?(?:目前|现有|最新)?(?:总股本|股份总数)(?:的|比例为|比例)?\s*"
    r"([0-9]+(?:\.[0-9]+)?)\s*[%％]"
)
REDUCTION_BODY = re.compile(
    r"(?:本次|拟|拟合计|合计)?减持.{0,70}?占(?:公司)?(?:目前|现有|最新)?"
    r"(?:总股本|股份总数)(?:的|比例为|比例)?\s*(?:不超过|不高于|为|约)?\s*"
    r"([0-9]+(?:\.[0-9]+)?)\s*[%％]"
)
DATE_CN = re.compile(r"(20\d\d)\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
PUBLIC_QUERY_INTERVAL = 0.32
ORG_PATTERN = re.compile(r"^[a-z0-9]{1,24}$", re.I)
RAW_PATH = re.compile(r"^finalpage/(20\d{2}-\d{2}-\d{2})/(\d{6,20})\.[pP][dD][fF]$")
SWIFT_PDF = """
import Foundation
import PDFKit
import Vision
let bytes = FileHandle.standardInput.readDataToEndOfFile()
guard let document = PDFDocument(data: bytes) else { exit(4) }
var parts: [String] = []
var images = 0
var native = 0
for index in 0..<min(document.pageCount, 20) {
    guard let page = document.page(at: index) else { continue }
    let text = page.string ?? ""
    if text.trimmingCharacters(in: .whitespacesAndNewlines).count > 25 {
        parts.append(text)
        native += 1
        continue
    }
    guard images < 2 else { continue }
    let box = page.bounds(for: .mediaBox)
    let target = CGSize(width: 1300, height: 1300 * box.height / max(1, box.width))
    let thumb = page.thumbnail(of: target, for: .mediaBox)
    var area = CGRect(origin: .zero, size: thumb.size)
    guard let image = thumb.cgImage(forProposedRect: &area, context: nil, hints: nil) else { continue }
    let recognize = VNRecognizeTextRequest()
    recognize.recognitionLevel = .accurate
    recognize.recognitionLanguages = ["zh-Hans", "en-US"]
    if (try? VNImageRequestHandler(cgImage: image).perform([recognize])) != nil {
        let result = recognize.results?.compactMap { $0.topCandidates(1).first?.string } ?? []
        if !result.isEmpty {
            parts.append(result.joined(separator: "\\n"))
            images += 1
        }
    }
}
let result: [String: Any] = [
    "text": parts.joined(separator: "\\n"), "native_pages": native,
    "ocr_pages": images, "total_pages": document.pageCount
]
let output = try JSONSerialization.data(withJSONObject: result)
FileHandle.standardOutput.write(output)
"""

def hash_bytes(data):
    return sha256(data).hexdigest()

def configure_preopen(trade_date, *, query_start=None, cutoff_time=None):
    global TRADE_DATE, QUERY_START, CUTOFF, OBSERVED_BEFORE, DATE_RANGE
    start = query_start or trade_date - timedelta(days=5)
    if start > trade_date or (trade_date - start).days > 5:
        raise ValueError("CNINFO research query must be bounded to T and the preceding five calendar days")
    if start <= SEALED_END and trade_date >= SEALED_START:
        raise ValueError("CNINFO research query intersects sealed dates")
    calendar = json.loads(MARKET_CALENDAR.read_text(encoding="utf-8"))
    market = calendar["markets"]["a_share"]
    ymd = trade_date.strftime("%Y%m%d")
    if calendar["year"] != trade_date.year or trade_date.weekday() >= 5 or any(
        holiday["start"] <= ymd <= holiday["end"] for holiday in market["holiday_periods"]
    ):
        raise ValueError("T is not an admitted A-share trading session")
    auction_open = datetime.strptime(market["full_day_sessions"][0]["start"], "%H%M").time()
    regular_open = datetime.strptime(market["full_day_sessions"][1]["start"], "%H%M").time()
    chosen = cutoff_time or auction_open
    if chosen.tzinfo is not None or chosen > regular_open:
        raise ValueError("pre-open cutoff must be a local time no later than the regular market open")
    TRADE_DATE, QUERY_START = trade_date, start
    CUTOFF = datetime.combine(trade_date, chosen, BJT)
    OBSERVED_BEFORE = min(CUTOFF, datetime.now(BJT))
    DATE_RANGE = f"{start}~{trade_date}"

def publication_upper_bound(when, precision):
    if precision.endswith("_MINUTE"):
        return when.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return when

def before_open(when, precision=""):
    if not isinstance(when, datetime) or when.tzinfo is None:
        return False
    day = when.astimezone(BJT).date()
    if SEALED_START <= day <= SEALED_END or day < QUERY_START:
        return False
    if precision.endswith("_MINUTE"):
        return publication_upper_bound(when, precision) <= OBSERVED_BEFORE
    return when < OBSERVED_BEFORE

def stamp(value):
    if not value:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, BJT)
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone(BJT)
    except (ValueError, OSError, OverflowError):
        pass
    return None

def code_of(value):
    v = str(value).strip().upper()
    if re.fullmatch(r"(?:SH|SZ|BJ)\d{6}", v):
        v = f"{v[2:]}.{v[:2]}"
    raw = v.split(".")[0]
    if not re.fullmatch(r"\d{6}", raw):
        raise ValueError(f"invalid stock code {v!r}")
    if raw.startswith(("60", "68")):
        market = "SH"
    elif raw.startswith(("00", "30")):
        market = "SZ"
    elif raw.startswith(("4", "8", "92")):
        market = "BJ"
    else:
        raise ValueError(f"outside A-share code namespace: {v}")
    expected = f"{raw}.{market}"
    if "." in v and v != expected:
        raise ValueError(f"market mismatch {v} vs {expected}")
    return expected

def title_clean(value):
    return unescape(re.sub(r"</?(?:em|span|b)(?: [^<>]*?)?>", "", str(value or ""), flags=re.I)).strip()

def title_key(value):
    text = re.sub(r"^[^:：]{1,22}[:：](?=.{5})", "", title_clean(value))
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[^\w\u3400-\u9fff]", "", text).casefold().replace("股份有限公司", "").replace("集团有限公司", "")

def vetted_clock_url(url, precision, *, issuer_hosts=()):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.path or parts.username or parts.password:
        return False
    host = parts.hostname
    if precision in {"EASTMONEY_CATALOG_MILLISECOND", "EASTMONEY_CATALOG_SECOND", "秒／东方财富目录可见时钟"}:
        return host == "data.eastmoney.com" and parts.path.startswith("/notices/detail/")
    if precision == "HKEX_RELEASE_MINUTE":
        return host in {"www.hkexnews.hk", "www1.hkexnews.hk"} and (
            parts.path.startswith("/listedco/listconews/") or parts.path == "/search/titleSearchServlet.do"
        )
    if precision in {"ISSUER_PUBLICATION_SECOND", "ISSUER_PUBLICATION_MINUTE"}:
        return host in issuer_hosts
    return False

def independent_clock(notice, matrix_by_code, *, catalog_match=None):
    code, title, notice_id = (notice[k] for k in ("code", "title", "id"))
    queue_date = notice["queue_at"][:10]
    key = title_key(title)
    if len(key) < 12:
        return None
    matched = []
    candidates = [row for row in matrix_by_code.get(code, ()) if row.get("cninfo_id") == notice_id]
    if catalog_match is not None:
        candidates.append(catalog_match)
    for row in candidates:
        if title_key(row["title"]) != key:
            continue
        if row.get("queue_date") and row["queue_date"] != queue_date:
            continue
        if row.get("cninfo_url") and row["cninfo_url"] != notice["url"]:
            continue
        url = row.get("clock_url") or row.get("source_url") or ""
        precision = row.get("time_precision", "")
        when = row.get("when")
        if not isinstance(when, datetime) or when.tzinfo is None or (
            not vetted_clock_url(url, precision, issuer_hosts=row.get("issuer_hosts", ()))
        ):
            continue
        day = when.astimezone(BJT).date()
        if SEALED_START <= day <= SEALED_END or day < QUERY_START or day > TRADE_DATE:
            continue
        if when.astimezone(BJT).time() == local_time(0):
            continue
        matched.append((when, precision, url, row.get("doc_id", "")))
    return min(matched, key=lambda item: (publication_upper_bound(item[0], item[1]), item)) if matched else None

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "redirect disallowed", headers, fp)

class PublicPacer:
    """Reserve spaced starts on the same public endpoint across its eight workers."""

    def __init__(self):
        self.lock = Lock()
        self.next_start = 0.0

    def wait(self, stop):
        with self.lock:
            if stop.is_set():
                return False
            delay = self.next_start - time.monotonic()
            if delay > 0 and stop.wait(delay):
                return False
            self.next_start = time.monotonic() + PUBLIC_QUERY_INTERVAL
            return True

def get_bytes(url, limit, data=None, *, referer=INDEX):
    parts = urlsplit(url)
    catalog = parts.hostname == "np-anotice-stock.eastmoney.com" and parts.path == "/api/security/ann"
    if parts.scheme != "https" or not (catalog or parts.hostname in {"www.cninfo.com.cn", "static.cninfo.com.cn"}):
        raise ValueError("disallowed source")
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": referer,
        "X-Requested-With": "XMLHttpRequest",
    }
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    request = Request(url, data=data, headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("public response exceeds bound")
        return raw

def read_directory():
    raw = get_bytes(DIRECTORY, 3_000_000)
    directory = {}
    for row in json.loads(raw)["stockList"]:
        if row.get("category") != "A股":
            continue
        code = code_of(row["code"])
        if not ORG_PATTERN.fullmatch(row["orgId"]):
            raise ValueError(f"invalid organization ID for {code}")
        folder = directory.setdefault(code, set())
        folder.add((row["orgId"], row["zwjc"]))
    return directory, hash_bytes(raw)

def bind_publication(notice, clocks_by_code, *, catalog_match=None):
    clock = independent_clock(notice, clocks_by_code, catalog_match=catalog_match)
    if clock is None:
        return notice
    when, precision, url, source_id = clock
    return notice | {
        "public_at": when.isoformat(), "precision": precision, "clock_url": url,
        "state": "IN_CUTOFF" if before_open(when, precision) else "AFTER_CUTOFF",
        "matched_matrix_id": source_id,
    }

def eastmoney_clock_rows(code, stop, pacer=None):
    clocks = {}
    expected_total = None
    receipt = {"status": "PARTIAL", "pages": []}
    for page in range(1, 4):
        if stop.is_set() or (pacer is not None and not pacer.wait(stop)):
            receipt["status"] = "NOT_RUN_PROVIDER_ACCESS_STOP"
            break
        params = dict(ann_type="A", client_source="web", f_node=0, begin_time=str(QUERY_START),
                      end_time=str(TRADE_DATE), page_size=50, page_index=page, sort=1, stock_list=code[:6])
        try:
            raw = get_bytes(f"{EM_CATALOG}?{urlencode(params)}", 1_500_000, referer=EM_REFERER)
            payload = json.loads(raw)
            data = payload.get("data") or {}
            entries = data.get("list")
            total = data.get("total_hits")
            if str(payload.get("success")) != "1" or not isinstance(entries, list) or type(total) is not int or total < 0:
                raise ValueError("Eastmoney publication catalog schema")
        except (OSError, ValueError) as error:
            receipt["status"] = f"ERROR_{getattr(error, 'code', type(error).__name__)}"
            break
        receipt["pages"].append({"page": page, "count": len(entries), "sha256": hash_bytes(raw)})
        if expected_total is None:
            expected_total = total
        if total != expected_total:
            receipt["status"] = "TOTAL_CHANGED"
            break
        for entry in entries:
            art_code = str(entry.get("art_code", ""))
            notice_date = str(entry.get("notice_date", ""))[:10]
            title = entry.get("title", "")
            if (not any(x.get("stock_code") == code[:6] for x in entry.get("codes", ()))
                    or not EM_CODE.fullmatch(art_code) or not title_key(title)
                    or not str(QUERY_START) <= notice_date <= str(TRADE_DATE)):
                receipt["status"] = "INVALID_CATALOG_IDENTITY"
                return [], receipt
            display = str(entry.get("display_time", ""))
            display = re.sub(r":(\d{3})$", r".\1", display)
            when = None
            try:
                if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d\d:\d\d:\d\d(?:\.\d{3})?", display):
                    when = datetime.fromisoformat(display).replace(tzinfo=BJT)
            except ValueError:
                pass
            clock = {
                "title": title, "when": when, "doc_id": art_code,
                "queue_date": notice_date,
                "time_precision": "EASTMONEY_CATALOG_MILLISECOND" if "." in display else "EASTMONEY_CATALOG_SECOND",
                "source_url": f"https://data.eastmoney.com/notices/detail/{code[:6]}/{art_code}.html",
            }
            if clocks.setdefault(art_code, clock) != clock:
                receipt["status"] = "CONFLICTING_CATALOG_ID"
                return [], receipt
        if len(clocks) == total:
            receipt["status"] = "COMPLETE"
            break
        if len(clocks) > total or not entries or page * 50 >= total:
            receipt["status"] = "INCOMPLETE_CATALOG"
            break
    return list(clocks.values()), receipt

def enrich_publication(code, rows, clock_inputs, stop, pacer=None):
    if not any(row["state"] != "IN_CUTOFF" for row in rows):
        return rows, {"status": "NOT_NEEDED", "pages": []}
    clocks, receipt = eastmoney_clock_rows(code, stop, pacer)
    if receipt["status"] != "COMPLETE":
        return rows, receipt
    cninfo = Counter((row["queue_at"][:10], title_key(row["title"])) for row in rows)
    eastmoney = defaultdict(list)
    for clock in clocks:
        eastmoney[(clock["queue_date"], title_key(clock["title"]))].append(clock)
    resolved = []
    for row in rows:
        key = (row["queue_at"][:10], title_key(row["title"]))
        matches = eastmoney[key]
        unique = matches[0] if cninfo[key] == 1 and len(matches) == 1 else None
        resolved.append(bind_publication(row, clock_inputs, catalog_match=unique))
    receipt["ambiguous_cninfo_groups"] = sum(count > 1 for count in cninfo.values())
    receipt["ambiguous_eastmoney_groups"] = sum(len(group) > 1 for group in eastmoney.values())
    return resolved, receipt

def announcement(code, item, matrix_by_code):
    aid = str(item.get("announcementId", ""))
    title = title_clean(item.get("announcementTitle"))
    at = stamp(item.get("announcementTime"))
    raw_path = str(item.get("adjunctUrl") or "")
    path = RAW_PATH.fullmatch(raw_path)
    if not aid.isdigit() or not title or at is None:
        raise ValueError("invalid title record")
    return bind_publication({
        "id": aid, "code": code, "title": title, "sec_name": title_clean(item.get("secName")),
        "queue_at": at.isoformat(), "public_at": "", "precision": "UNKNOWN",
        "state": "CUTOFF_TIME_UNRESOLVED", "url": urljoin(STATIC, raw_path) if path else "",
        "matched_matrix_id": "", "clock_url": "",
    }, matrix_by_code)

def fetch_stock(code, directory, matrix_by_code, stop, pacer=None):
    options = directory.get(code, ())
    if len(options) != 1:
        return [], {"status": "ORG_ID_UNRESOLVED", "page_evidence": []}
    org, issuer = next(iter(options))
    receipt = {"org_id": org, "current_issuer": issuer, "page_evidence": []}
    rows = []
    ids = set()
    target = None
    for page in range(1, 13):
        if stop.is_set():
            receipt["status"] = "NOT_RUN_PROVIDER_ACCESS_STOP"
            return rows, receipt
        form = dict(
            pageNum=page, pageSize=30, column="szse", tabName="fulltext", plate="",
            stock=f"{code[:6]},{org}", searchkey="", secid="", category="", trade="",
            seDate=DATE_RANGE, sortName="time", sortType="desc", isHLtitle="false",
        )
        for attempt in (1, 2):
            try:
                if pacer is not None and not pacer.wait(stop):
                    receipt["status"] = "NOT_RUN_PROVIDER_ACCESS_STOP"
                    return rows, receipt
                raw = get_bytes(QUERY, 1_500_000, urlencode(form).encode("ascii"))
                data = json.loads(raw)
                break
            except HTTPError as exc:
                evidence = {"page": page, "attempt": attempt, "error": f"HTTP_{exc.code}"}
                if exc.headers and exc.headers.get("Retry-After"):
                    evidence["retry_after"] = exc.headers["Retry-After"]
                receipt["page_evidence"].append(evidence)
                if exc.code in {401, 403, 429}:
                    stop.set()
                    receipt["status"] = "PROVIDER_ACCESS_STOP"
                    return rows, receipt
                if exc.code not in {500, 502, 503, 504} or attempt == 2:
                    receipt["status"] = "QUERY_HTTP_ERROR"
                    return rows, receipt
                time.sleep(0.5)
            except (OSError, ValueError, URLError) as exc:
                receipt["page_evidence"].append({"page": page, "attempt": attempt, "error": type(exc).__name__})
                if attempt == 2:
                    receipt["status"] = "QUERY_ERROR"
                    return rows, receipt
                time.sleep(0.5)
        listed = data.get("announcements") or []
        total = data.get("totalRecordNum")
        more = data.get("hasMore")
        receipt["page_evidence"].append({
            "page": page, "http": 200, "count": len(listed), "reported_count": total,
            "has_more": more, "sha256": hash_bytes(raw), "bytes": len(raw),
        })
        if not isinstance(listed, list) or type(total) is not int or type(more) is not bool:
            receipt["status"] = "RESPONSE_SCHEMA_MISMATCH"
            return rows, receipt
        if not listed and (more or total != 0):
            receipt["status"] = "RESPONSE_PAGINATION_MISMATCH"
            return rows, receipt
        if target is None:
            target = total
        if target != total:
            receipt["status"] = "RESPONSE_TOTAL_CHANGED"
            return rows, receipt
        for item in listed:
            if item.get("secCode") != code[:6]:
                receipt["status"] = "EXACT_CODE_MISMATCH"
                return rows, receipt
            try:
                parsed = announcement(code, item, matrix_by_code)
            except ValueError:
                receipt["status"] = "INVALID_ANNOUNCEMENT"
                return rows, receipt
            if parsed["id"] in ids:
                receipt["status"] = "DUPLICATE_PAGE_ID"
                return rows, receipt
            if not str(QUERY_START) <= parsed["queue_at"][:10] <= str(TRADE_DATE):
                receipt["status"] = "OUTSIDE_REQUESTED_PROVIDER_DATE"
                return rows, receipt
            ids.add(parsed["id"])
            rows.append(parsed)
        if not more:
            receipt["status"] = "COMPLETE" if len(rows) == target else "INCOMPLETE_TOTAL"
            if receipt["status"] == "COMPLETE":
                rows, receipt["publication_catalog"] = enrich_publication(code, rows, matrix_by_code, stop, pacer)
            return rows, receipt
        time.sleep(0.15)
    receipt["status"] = "PAGINATION_CAP"
    return rows, receipt

@dataclass
class Signal:
    hard_risk: set = field(default_factory=set)
    soft_risk: set = field(default_factory=set)
    hard_catalyst: set = field(default_factory=set)
    soft_catalyst: set = field(default_factory=set)
    ratio: dict = field(default_factory=dict)

    def as_dict(self):
        return {
            "hard_risk": sorted(self.hard_risk), "soft_risk": sorted(self.soft_risk),
            "hard_catalyst": sorted(self.hard_catalyst), "soft_catalyst": sorted(self.soft_catalyst),
            "ratio_percent_total_equity": self.ratio,
        }

def active_unlock_date(body):
    for match in DATE_CN.finditer(body):
        nearby = body[max(0, match.start() - 26):match.end() + 22]
        after_with_signal = re.search(r"上市流通日[期程]?(?:为|是)|上市流通.{0,4}(?:日期|为|将于)", nearby)
        before_with_signal = re.search(r"日(?:起|将)?(?:可)?上市流通", nearby)
        if after_with_signal or before_with_signal:
            year, month, day = (int(value) for value in match.groups())
            try:
                day_value = datetime(year, month, day, tzinfo=BJT)
            except ValueError:
                continue
            return day_value.date().isoformat()
    return ""

def clinical_milestone(title, body=""):
    title = unicodedata.normalize("NFKC", title)
    # An ongoing interim cohort can be short of its event-count trigger while
    # the filing reports positive endpoints in other trials. Keep any separate
    # endpoint or efficacy negation available to the general guard.
    outcome_text = CLINICAL_EVENT_COUNT_PROGRESS.sub("。", body)
    if CLINICAL_NEGATIVE.search(title) or CLINICAL_NEGATIVE.search(outcome_text):
        return False
    for clause in re.split(r"[。；;！!？?]", title):
        if CLINICAL_PENDING.search(clause):
            continue
        if CLINICAL_DESIGNATION.search(clause) or (
            PHASE_THREE.search(clause) and CLINICAL_RESULT.search(clause)
        ):
            return True
    return False

def license_out(title, body):
    if not LICENSE_EXECUTED.search(title) or LICENSE_PENDING.search(title):
        return False
    corpus = unicodedata.normalize("NFKC", title + "。" + body[:1500])
    if LICENSE_EFFECTIVENESS_PENDING.search(corpus):
        return False
    return bool(LICENSE_OUT_DIRECTION.search(corpus) and not LICENSE_IN_DIRECTION.search(corpus))

def classify(title, body="", *, in_cutoff=True):
    result = Signal()
    title = title_clean(title)
    tight_body = re.sub(r"\s+", "", body)
    # Special status proof is taken from the provider issuer name separately.
    if ST_TITLE_PREFIX.search(title):
        result.hard_risk.add("ST")
    for kind, pattern in RISK.items():
        if not re.search(pattern, title):
            continue
        if kind == "UNLOCK":
            ratio = UNLOCK_BODY.search(tight_body)
            if ratio:
                value = float(ratio[1])
                if 0 <= value <= 100:
                    result.ratio[kind] = value
            if result.ratio.get(kind, -1) >= 5:
                result.hard_risk.add(kind)
            else:
                result.soft_risk.add(kind)
        elif kind == "LARGE_REDUCTION":
            ratio = REDUCTION_BODY.search(tight_body)
            if ratio and 0 <= float(ratio[1]) <= 100:
                result.ratio[kind] = float(ratio[1])
            if result.ratio.get(kind, -1) >= 1 and not re.search(r"终止|取消|未减持", title):
                result.hard_risk.add(kind)
            else:
                result.soft_risk.add(kind)
        elif re.search(r"回复|回函|整改报告|申请撤销", title) or NON_CURRENT_RISK.search(title):
            result.soft_risk.add(kind)
        elif kind == "INQUIRY" and re.search(r"关注函|监管工作函", title) and not re.search(r"问询函", title):
            result.soft_risk.add(kind)
        elif kind == "DELIST" and re.search(r"子公司|境外|债券|可转债|终止挂牌", title) and not re.search(r"公司股票|本公司股票", title):
            result.soft_risk.add(kind)
        elif kind == "DELIST" and re.search(r"可能|风险提示|存在.{0,14}风险", title) and not re.search(r"收到.{0,15}(?:终止上市|退市)决定", title):
            result.soft_risk.update({"DELIST", "DELIST_WARNING"})
        elif kind == "INVESTIGATION" and re.search(r"收到.{0,15}立案销案|立案.*终止|结案", title):
            result.soft_risk.add(kind)
        else:
            result.hard_risk.add(kind)
    if re.search(r"行政监管措施|警示函|行政处罚|自律监管措施", title) and not re.search(r"整改报告", title):
        result.soft_risk.add("REGULATORY_MEASURE")
    for kind, pattern in POSITIVE.items():
        if not re.search(pattern, title, flags=re.I):
            continue
        if NON_HARD_POSITIVE.search(title) or not in_cutoff:
            result.soft_catalyst.add(kind)
        elif kind == "CLINICAL_MILESTONE" and not clinical_milestone(title, tight_body):
            result.soft_catalyst.add(kind)
        elif kind == "LICENSE_OUT" and not license_out(title, tight_body):
            result.soft_catalyst.add(kind)
        elif kind == "DRUG_APPROVAL" and re.search(r"受理|申报|临床试验|一致性评价", title):
            result.soft_catalyst.add(kind)
        elif kind == "RESUMPTION" and not re.search(r"(?:公司股票|股票).{0,12}(?:将于.{0,20})?复牌", title):
            result.soft_catalyst.add(kind)
        else:
            result.hard_catalyst.add(kind)
    if not in_cutoff:
        result.soft_risk.update(result.hard_risk)
        result.hard_risk.clear()
    return result

def body_extract(event):
    if not event["url"]:
        return None, {"status": "PDF_LINK_UNAVAILABLE"}
    try:
        raw = get_bytes(event["url"], 15_000_000)
        if not raw.startswith(b"%PDF-"):
            return None, {"status": "NOT_PDF"}
        process = subprocess.run(
            ["/usr/bin/swift", "-e", SWIFT_PDF], input=raw, capture_output=True, timeout=28,
            check=False,
        )
        evidence = {"pdf_bytes": len(raw), "pdf_sha256": hash_bytes(raw)}
        if process.returncode:
            return None, evidence | {"status": "PDFKIT_EXIT", "exit": process.returncode}
        detail = json.loads(process.stdout)
        clean = detail.pop("text").strip()
        evidence.update(detail)
        if not clean:
            return None, evidence | {"status": "NO_TEXT"}
        return clean, evidence | {"status": "BODY_CHECKED"}
    except (OSError, URLError, subprocess.TimeoutExpired, ValueError) as exc:
        return None, {"status": "PDF_ERROR", "error": type(exc).__name__}
