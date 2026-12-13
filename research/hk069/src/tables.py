import csv
import hashlib
import json
import re
import unicodedata
from bisect import bisect_right
from datetime import date as civil_date, timedelta
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

import os
RAW=Path(os.environ["Y"])/"evidence/raw/official_notices"
CAP="2021-12-31"
CONNECT = {"SH": "2014-11-17", "SZ": "2016-12-05"}
DATE = r"(?P<year>20\d{2})\s*[年./-]\s*(?P<month>\d{1,2})\s*[月./-]\s*(?P<day>\d{1,2})\s*日?"
CODE = re.compile(r"^0?\d{1,5}$")
ACTIONS = {"调入": "BUY", "纳入": "BUY", "调出": "SELL", "剔除": "SELL",
           "移除": "REMOVE", "调出（仅可卖出）": "SELL"}


def clean(text):
    return unicodedata.normalize("NFKC", text).replace("\xa0", " ").strip()


def exact_date(match):
    return "-".join((match["year"], match["month"].zfill(2), match["day"].zfill(2)))


def effective_date(text, published, venue, calendars):
    lead = re.sub(r"(?<=\d)\s+(?=\d)", "", " ".join(text.split()))
    rules = (
        r"(?:自|于|从)\s*" + DATE + r"\s*(?:起|开始|开市起|开市时|开盘起|正式)?\s*(?:生效|实施)",
        r"(?:自|于|从)\s*" + DATE + r"\s*(?:起|开始)\s*(?:调入|调出|终止|执行|不再|纳入)",
        DATE + r"\s*(?:起|开始|开市起|开盘起)\s*生效",
    )
    for rule in rules:
        possible = [exact_date(m) for m in re.finditer(rule, lead)]
        if possible:
            unique = set(possible)
            return (possible[0], "explicit") if len(unique) == 1 else (None, "multiple_dates")
    month_day = re.search(r"自\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(?:起|开始)?生效", lead)
    if month_day:
        effective = civil_date(int(published[:4]), int(month_day[1]), int(month_day[2])).isoformat()
        return effective, "explicit_month_day"
    if re.search(r"(?:自|于)?(?:今日|当日|本日)(?:开市)?起?生效", lead):
        return published, "today"
    if re.search(r"(?:下[一1个]?个?|次一|下一个)港股通交易日(?:起|开始)?生效", lead):
        days = calendars[venue]
        i = bisect_right(days, published)
        if days[0] <= published and i < len(days):
            return days[i], "next_service_day" if published >= "2018-01-01" else "next_service_day_pre2018_proxy"
        return None, "older_service_calendar_or_after_cap"
    return None, "no_unambiguous_effective_date"


def parse_table(body):
    result = {}
    conflict = set()
    for row in body.find_all("tr"):
        cells = [clean(cell.get_text(strip=True)) for cell in row.find_all(["td", "th"], recursive=False)]
        codes = [x.zfill(5) for x in cells if CODE.fullmatch(x) and len(x) >= 4]
        actions = [ACTIONS[x.replace(" ", "")] for x in cells if x.replace(" ", "") in ACTIONS]
        if len(codes) != 1 or len(actions) != 1:
            continue
        code, action = codes[0], actions[0]
        if code in result and result[code] != action:
            conflict.add(code)
        result[code] = action
    return result, conflict


def parse_one(venue, published, title, url, calendars):
    path = RAW / (venue + "_" + url.rsplit("/", 1)[-1])
    if not path.is_file():
        return [], {"issue":"no_body", "codes":[]}
    content = path.read_bytes()
    doc = BeautifulSoup(content, "lxml")
    body = doc.select_one(".allZoom") if venue == "SH" else doc.select_one("#desContent")
    if body is None:
        return [], {"issue":"missing_article_container", "codes":[]}
    text = clean(body.get_text(" ", strip=True))
    events, conflicts = parse_table(body)
    date, mode = effective_date(text, published, venue, calendars)
    references = [{"text": clean(a.get_text(" ",strip=True)), "url":urljoin(url,a["href"])}
                  for a in body.find_all("a", href=True)]
    preview = text[:320]
    metadata = {"codes":sorted(events), "preview":preview, "links":references, "effective":date,
                "mode":mode, "raw_sha256":hashlib.sha256(content).hexdigest()}
    if not events:
        return [], {"issue":"no_code_action_rows", **metadata}
    if not date or date < published or date > CAP or conflicts:
        return [], {"issue":"unresolved_date_or_conflict", **metadata, "conflict":sorted(conflicts)}
    assert max(date, published) <= CAP
    delisting = re.compile(r"撤销.{0,10}上市|撤回.{0,10}上市|取消.{0,10}上市|退市|终止.{0,10}上市|上市地位.{0,8}撤销")
    if len(events) == 1 and delisting.search(text) and next(iter(events.values())) == "SELL":
        # The removal of Stock Connect eligibility is explicit. Delisting is recorded
        # separately only when the exchange identifies a specific delisting date.
        metadata["possible_delisting"] = True
    return [
        {"channel":venue, "published":published, "effective":date, "code":f"HK.{code}",
         "action":action, "date_basis":mode, "source_ref":url, "raw_sha256":metadata["raw_sha256"]}
        for code, action in events.items()
    ], {"issue":None, **metadata}


