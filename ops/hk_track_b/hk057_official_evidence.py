"""Materialize dated HK-only eligibility, suspension and SFC evidence for Track B."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
import re
import time
from random import uniform
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from hk_premarket_independent_merger import hk_code, read_radar, read_catalysts
import json

HKT = ZoneInfo("Asia/Hong_Kong")
SFC = "https://www.sfc.hk/en/News-and-announcements/High-shareholding-concentration-announcements"
SSE = "https://query.sse.com.cn/commonQuery.do"
SZSE = "https://www.szse.cn/api/report/ShowReport/data"
SZSE_REF = "https://www.szse.cn/szhk/hkbussiness/underly/index.html"
SZSE_NOTICES = "https://www.szse.cn/szhk/hkbussiness/news/index.html"


def body(url, referrer):
    for attempt in range(3):
        time.sleep(uniform(0.3, 0.5) + (0.7 * attempt if attempt else 0))
        try:
            request = Request(url, headers={"User-Agent": "Mozilla/5.0 Track B HK research", "Referer": referrer})
            with urlopen(request, timeout=8) as response:
                if response.status != 200:
                    raise OSError(f"HTTP {response.status}")
                payload = response.read(2_500_001)
            if not 0 < len(payload) <= 2_500_000:
                raise ValueError("empty or oversized official response")
            return payload, {"url": url, "sha256": sha256(payload).hexdigest(), "bytes": len(payload)}
        except (OSError, ValueError) as exc:
            if attempt == 2:
                raise RuntimeError(f"official source unavailable: {referrer}: {type(exc).__name__}") from exc
    raise AssertionError("unreachable")


def sse_api(sql, page_size):
    args = {
        "sqlId": sql, "isPagination": "true", "pageHelp.pageSize": page_size,
        "pageHelp.pageNo": 1, "pageHelp.beginPage": 1, "pageHelp.cacheSize": 1, "pageHelp.endPage": 1,
    }
    data, seal = body(SSE + "?" + urlencode(args), "https://www.sse.com.cn/")
    return json.loads(data), seal


def szse_page(page):
    url = SZSE + "?" + urlencode({"SHOWTYPE": "JSON", "CATALOGID": "SGT_GGTBDQD", "TABKEY": "tab1", "PAGENO": page})
    data, seal = body(url, SZSE_REF)
    result, = json.loads(data)
    return result, seal


def official_sse(prior, session):
    message, seal = sse_api("COMMON_SSE_JYFW_HGT_XXPL_BDZQQD_L", 1500)
    rows = message["result"]
    if len(rows) != int(message["pageHelp"]["total"]) or not rows:
        raise ValueError("SSE buy roster incomplete")
    updated, = {date.fromisoformat(row["UPDATE_DATE"]) for row in rows}
    if not prior <= updated <= session:
        raise ValueError("SSE roster outside the current session evidence window")
    flags = {hk_code(row["SECURITY_CODE"]): str(row["TRADE_FLAG"]) for row in rows}
    if len(flags) != len(rows) or not set(flags.values()) <= {"1", "2"}:
        raise ValueError("SSE roster contains duplicate codes or unknown trade flags")
    notices, notice_seal = sse_api("COMMON_SSE_JYFW_HGT_XXPL_BDZQTZXX_L", 50)
    if not notices["result"]:
        raise ValueError("missing SSE eligibility amendment coverage")
    excluded_ambiguous = set()
    for row in notices["result"]:
        published = date.fromisoformat(row["FILE_DATE"])
        effective = date.fromisoformat(row["VALID_DATE"])
        if published > session:
            raise ValueError("SSE notice unexpectedly dated after target session")
        if updated < effective <= session:
            excluded_ambiguous.add(hk_code(row["SECURITY_CODE"]))
    return (updated, {c for c, f in flags.items() if f == "1"} - excluded_ambiguous,
            {c for c, f in flags.items() if f == "2"} - excluded_ambiguous,
            excluded_ambiguous, [seal, notice_seal])


def official_szse(prior, session):
    first, seal = szse_page(1)
    meta = first["metadata"]
    count, total = int(meta["pagecount"]), int(meta["recordcount"])
    updated = date.fromisoformat(meta["subname"])
    if not prior <= updated <= session or not 1 <= count <= 100 or not total:
        raise ValueError("SZSE roster date, pagination or count is invalid")
    seals, rows = [seal], []
    with ThreadPoolExecutor(max_workers=3) as pool:
        remainder = iter(pool.map(szse_page, range(2, count + 1)))
        for page in range(1, count + 1):
            result, this_seal = (first, seal) if page == 1 else next(remainder)
            m = result["metadata"]
            if (m["tabkey"], m["subname"], int(m["pageno"]), int(m["pagecount"]), int(m["recordcount"])) != (
                    "tab1", meta["subname"], page, count, total):
                raise ValueError("SZSE roster changed during pagination")
            rows.extend(result["data"])
            if page > 1:
                seals.append(this_seal)
    codes = {hk_code(row["zqdm"]) for row in rows}
    if len(rows) != len(codes) or len(codes) != total:
        raise ValueError("SZSE buy roster incomplete or duplicate")
    news, news_seal = body(SZSE_NOTICES, SZSE_REF)
    dates = [datetime.strptime(raw.decode(), "%Y%m%d").date()
             for raw in re.findall(rb"var curHref\s*=\s*'\./t(\d{8})_\d+\.html'", news)]
    if not dates or max(dates) > session:
        raise ValueError("SZSE notice chronology unverified")
    if max(dates) > updated:
        raise ValueError("SZSE has an amendment newer than its roster; effective buy scope ambiguous")
    return updated, codes, seals + [news_seal]


def official_sfc(session):
    from bs4 import BeautifulSoup

    data, seal = body(SFC, "https://www.sfc.hk/")
    page = BeautifulSoup(data, "html.parser")
    records = set()
    published = []
    for row in page.select("tr"):
        cells = [cell.get_text(" ", strip=True) for cell in row.select("td")]
        if len(cells) != 4 or not re.fullmatch(r"[0-9]{5}", cells[2]):
            continue
        day, month, year = cells[0].split()
        announced = datetime.strptime(f"{day} {month[:3]} {year}", "%d %b %Y").date()
        published.append(announced)
        if announced > session:
            raise ValueError("SFC source contains announcements after the target date")
        if 0 <= (session - announced).days < 365:
            records.add((announced.isoformat(), cells[2]))
    if not published or min(published) > session - timedelta(days=365) or not records:
        raise ValueError("SFC official coverage insufficient")
    return {
        "as_of_date": session.isoformat(), "coverage_through": session.isoformat(),
        "source_ref": seal["url"], "source_sha256": seal["sha256"],
        "latest_announcement_date": max(published).isoformat(),
        "notices": [{"announcement_date": day, "code": code} for day, code in sorted(records)],
    }


def current_suspension(codes, cutoff):
    from futu import OpenQuoteContext, RET_OK

    if not codes:
        return {}
    ctx = OpenQuoteContext(host="127.0.0.1", port=11111)
    result = {}
    try:
        for index in range(0, len(codes), 20):
            chunk = codes[index:index + 20]
            ret, frame = ctx.get_market_snapshot([f"HK.{code}" for code in chunk])
            if ret != RET_OK:
                raise RuntimeError("OpenD HK suspension status unavailable")
            if not {"code", "suspension", "update_time"} <= set(frame.columns):
                raise RuntimeError("OpenD HK suspension fields missing")
            fetched_at = datetime.now(HKT)
            if fetched_at.date() != cutoff.date() or fetched_at.hour >= 9:
                raise RuntimeError("OpenD suspension observation after the premarket evidence window")
            for row in frame[["code", "suspension", "update_time"]].itertuples(index=False):
                code = hk_code(row.code)
                if code not in chunk or code in result:
                    raise ValueError("OpenD returned an unexpected HK symbol")
                if not isinstance(row.suspension, bool):
                    raise ValueError("OpenD suspension is not a Boolean")
                result[code] = {
                    "tradable": not row.suspension, "state_observed_at": fetched_at.isoformat(),
                    "quote_updated_at": str(row.update_time),
                }
    finally:
        ctx.close()
    return result


def write_json(path, payload):
    with path.open("x", encoding="utf-8") as output:
        json.dump(payload, output, sort_keys=True, ensure_ascii=False, indent=2)
        output.write("\n")


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--trade-date", required=True, type=date.fromisoformat)
    cli.add_argument("--prior-session", required=True, type=date.fromisoformat)
    cli.add_argument("--cutoff", required=True, type=datetime.fromisoformat)
    cli.add_argument("--out-dir", required=True, type=Path)
    cli.add_argument("--input-dir", required=True, type=Path)
    args = cli.parse_args()
    session, prior = args.trade_date, args.prior_session
    cutoff = args.cutoff.astimezone(HKT)
    now = datetime.now(HKT)
    if (args.cutoff.utcoffset() != timedelta(hours=8) or session != cutoff.date()
            or (cutoff.hour, cutoff.minute) != (8, 39) or not prior < session
            or now.date() != session or not cutoff <= now or now.hour >= 9):
        raise ValueError("only the current HK session's 08:39 premarket job can obtain live evidence")
    compact = session.strftime("%Y%m%d")
    radar = read_radar((args.input_dir / f"LINE_HK_PREMARKET_{compact}.csv").read_bytes(), cutoff)
    catalyst_file = args.input_dir / f"LINE_HK_CATALYST_PREMARKET_{compact}.csv"
    catalysts = read_catalysts(catalyst_file.read_bytes(), cutoff) if catalyst_file.is_file() else {}
    candidates = set(radar) | set(catalysts)
    sh_date, sh_buy, sh_sell, sh_ambiguous, sh_seals = official_sse(prior, session)
    sz_date, sz_buy, sz_seals = official_szse(prior, session)
    sfc = official_sfc(session)
    marketability = current_suspension(sorted(candidates & (sh_buy | sz_buy)), cutoff)
    items = {}
    for code in sorted(candidates):
        sh, sz = code in sh_buy, code in sz_buy
        status = "VERIFIED_BUY" if sh or sz else ("UNKNOWN" if code in sh_ambiguous
                 else ("SELL_ONLY" if code in sh_sell else "NOT_IN_LIST"))
        evidence = marketability.get(code, {})
        items[code] = {"buy_status": status, "sh_buy": sh, "sz_buy": sz,
                       "tradable": evidence.get("tradable"), **evidence}
    args.out_dir.mkdir(parents=True, exist_ok=True)
    write_json(args.out_dir / "official.json", {
        "as_of_date": session.isoformat(), "source_as_of_date": min(sh_date, sz_date).isoformat(),
        "source_ref": "SSE/SZSE official scope (buy-side) and local OpenD suspension state",
        "tradability_basis": "OPEND_CURRENT_PREMARKET_SUSPENSION_FLAG_ONLY",
        "sh": sh_seals, "sz": sz_seals, "items": items,
    })
    write_json(args.out_dir / "sfc.json", sfc)


if __name__ == "__main__":
    main()
