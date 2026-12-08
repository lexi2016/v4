"""Capture public close and roster evidence into an explicitly chosen run directory."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from .evidence import HKT, SFC_SOURCE, at, canonical, digest, file_sha, require, session_date
from .postclose import write_once

SSE_REFERER = "https://www.sse.com.cn/services/hkexsc/disclo/eligible/"
SZ_HOST = "https://www.szse.cn"
SZ_REFERER = SZ_HOST + "/szhk/hkbussiness/underlylist/index.html"
SZ_NOTICES = SZ_HOST + "/szhk/hkbussiness/news/index.html"
ALLOWED = {"www.sfc.hk", "www.hkex.com.hk", "query.sse.com.cn", "www.sse.com.cn", "www.szse.cn"}


def sse_url(kind, size):
    query = {"sqlId": f"COMMON_SSE_JYFW_HGT_XXPL_{kind}_L", "isPagination": "true",
             "pageHelp.pageSize": size, "pageHelp.pageNo": 1, "pageHelp.beginPage": 1,
             "pageHelp.cacheSize": 1, "pageHelp.endPage": 1}
    return "https://query.sse.com.cn/commonQuery.do?" + urlencode(query)


def sz_url(page):
    query = {"SHOWTYPE": "JSON", "CATALOGID": "SGT_GGTBDQD", "TABKEY": "tab1", "PAGENO": page}
    return SZ_HOST + "/api/report/ShowReport/data?" + urlencode(query)


def fetch(out, name, url, *, cap=512_000, referer=None, byte_range=False):
    target = out / name
    receipt_path = out / f"{name}.receipt.json"
    if target.is_file() and receipt_path.is_file():
        initial = json.loads(receipt_path.read_text())
        require(initial["url"] == url and file_sha(target) == initial["sha256"], f"cached {name} identity")
        return target.read_bytes(), initial
    require(urlparse(url).netloc in ALLOWED and not target.exists() and not receipt_path.exists(),
            f"unexpected host or incomplete retained capture {name}")
    headers = {"User-Agent": "Mozilla/5.0", "Accept-Encoding": "identity"}
    if referer:
        headers["Referer"] = referer
    if byte_range:
        headers["Range"] = f"bytes=0-{cap - 1}"
    with urlopen(Request(url, headers=headers), timeout=20) as response:
        require(urlparse(response.url).netloc in ALLOWED, "redirect outside permitted public sources")
        body = response.read(cap + 1)
        status = response.status
        require(len(body) <= cap and status == (206 if byte_range else 200), f"unexpected response size/status {name}")
        receipt = {"url": url, "final_url": response.url, "status": status,
                   "content_range": response.headers.get("Content-Range"), "server_date": response.headers.get("Date"),
                   "bytes": len(body), "sha256": digest(body),
                   "received_utc": datetime.now(HKT).isoformat()}
    if byte_range:
        require(receipt["content_range"] and receipt["content_range"].startswith(f"bytes 0-{len(body) - 1}/"),
                "HKEX did not serve the requested beginning of the public quote report")
    with target.open("xb") as stream:
        stream.write(body)
    write_once(receipt_path, receipt)
    return body, receipt


def load_sse(body, prior):
    raw = json.loads(body)
    rows = raw["result"]
    require(int(raw["pageHelp"]["total"]) == len(rows) and rows, "SSE page incomplete")
    dates = {session_date(row["UPDATE_DATE"]) for row in rows}
    require(len(dates) == 1 and next(iter(dates)) <= prior, "SSE roster date missing or future")
    require(all(row["TRADE_FLAG"] in ("1", "2", 1, 2) for row in rows), "unknown SSE buy permission")
    roster = {row["SECURITY_CODE"]: row for row in rows}
    require(len(roster) == len(rows), "duplicated SSE codes")
    return roster, next(iter(dates))


def load_sz_pages(parts, prior):
    roster, dates, total = set(), set(), None
    for index, data in enumerate(parts, 1):
        obj, = json.loads(data)
        meta = obj["metadata"]
        dates.add(session_date(meta["subname"]))
        total = int(meta["recordcount"]) if total is None else total
        require(int(meta["pageno"]) == index and int(meta["pagecount"]) == len(parts)
                and int(meta["recordcount"]) == total and meta["tabkey"] == "tab1", "SZSE roster page mismatch")
        new = {row["zqdm"] for row in obj["data"]}
        require(len(new) == len(obj["data"]) and new.isdisjoint(roster), "duplicated SZSE codes")
        roster.update(new)
    require(total == len(roster) and len(dates) == 1 and next(iter(dates)) <= prior, "SZSE roster incomplete")
    return roster, next(iter(dates))


def check_changes(sh_body, sz_body, sh_day, sz_day, sh, sz, target):
    notices = json.loads(sh_body)["result"]
    require(len(notices) >= 20, "unexpected SSE notice feed size")
    latest_sh = max(row["VALID_DATE"] for row in notices)
    require(latest_sh <= sh_day, "SSE notice has changes newer than the roster")
    for notice in (row for row in notices if row["VALID_DATE"] == latest_sh):
        admitted = str(sh.get(notice["SECURITY_CODE"], {}).get("TRADE_FLAG")) == "1"
        require(notice["ADJUST_TYPE"] in {"调进", "调出"} and admitted == (notice["ADJUST_TYPE"] == "调进"),
                "SSE notice and roster conflict")
    sz_html = sz_body.decode()
    notices = re.findall(r"""curHref\s*=\s*['"]\./t(\d{8})_\d+\.html""", sz_html)
    require(notices, "SZSE notice index missing")
    sz_notice_day = datetime.strptime(max(notices), "%Y%m%d").date().isoformat()
    require(sz_notice_day <= sz_day, "SZSE notice index is newer than the roster")
    return {"sh_latest_effective_notice": latest_sh, "sz_latest_index_notice": sz_notice_day,
            "target": target, "sz_page_codes": len(sz)}


def capture_roster(out, prior, target):
    sh_raw, sh_receipt = fetch(out, "sse_roster", sse_url("BDZQQD", 1500), referer=SSE_REFERER)
    sh, sh_day = load_sse(sh_raw, prior)
    first_sz = fetch(out, "szse_roster_1", sz_url(1), referer=SZ_REFERER)
    page_count = int(json.loads(first_sz[0])[0]["metadata"]["pagecount"])
    require(1 <= page_count <= 60, "unexpected number of SZSE pages")

    def get_sz(index):
        return fetch(out, f"szse_roster_{index}", sz_url(index), referer=SZ_REFERER)

    with ThreadPoolExecutor(max_workers=3) as pool:
        sz_pairs = [first_sz, *pool.map(get_sz, range(2, page_count + 1))]
    sz, sz_day = load_sz_pages([rows for rows, _ in sz_pairs], prior)
    sh_notice, sh_notice_rec = fetch(out, "sse_notices", sse_url("BDZQTZXX", 50), referer=SSE_REFERER)
    sz_notice, sz_notice_rec = fetch(out, "szse_notices", SZ_NOTICES, referer=SZ_REFERER)
    changes = check_changes(sh_notice, sz_notice, sh_day, sz_day, sh, sz, target)
    dates = [r["received_utc"] for r in (sh_receipt, sh_notice_rec, sz_notice_rec, *(p[1] for p in sz_pairs))]
    require(max(dates) <= at(target, "09:00:00").isoformat(), "target roster capture missed its cutoff")
    receipts = {"SSE": sh_receipt["sha256"], "SSE_notices": sh_notice_rec["sha256"],
                "SZSE_notices": sz_notice_rec["sha256"], "SZSE": [p[1]["sha256"] for p in sz_pairs]}
    def records(codes, day, venue):
        return [{"ticker": code, "trade_permission": "BUY_AND_SELL"
                 if venue == "SZ" or str(sh[code]["TRADE_FLAG"]) == "1" else "SELL_ONLY",
                 "effective_from": day, "effective_to": None} for code in sorted(codes)]
    by_venue = {"SH": records(sh, sh_day, "SH"), "SZ": records(sz, sz_day, "SZ")}
    active = {item["ticker"] for entries in by_venue.values() for item in entries
              if item["trade_permission"] == "BUY_AND_SELL"}
    result = {"snapshot_date": target, "complete": True, "observed_at": max(dates),
              "source_snapshot_dates": {"SH": sh_day, "SZ": sz_day}, "source_sha256": receipts,
              "source_basis": "Date-bound official rosters + unchanged later-notice checks",
              "notices": changes, "venues": {venue: {"snapshot_date": target, "complete": True, "records": rows}
                                               for venue, rows in by_venue.items()},
              "verified_equity_codes": sorted(code for code in sh if code in active and sh[code]["SECURITY_TYPE"] == "股票"),
              "verified_non_equity_codes": sorted(code for code in sh if code in active and sh[code]["SECURITY_TYPE"] == "ETF")}
    write_once(out / "target_roster.json", result)
    return {"target": target, "eligible": len(active), "equities": len(result["verified_equity_codes"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--prior", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("step", choices=("report", "sfc", "roster"))
    args = parser.parse_args(argv)
    try:
        prior, target = session_date(args.prior), session_date(args.target)
        require(at(prior, "16:10:00") <= datetime.now(HKT) < at(target, "09:00:00"),
                "HK-044 postclose capture outside its wall-clock window")
        args.out.mkdir(exist_ok=True)
        if args.step == "report":
            name = datetime.fromisoformat(prior).strftime("d%y%m%de.htm")
            _, result = fetch(args.out, "hkex_report", "https://www.hkex.com.hk/eng/stat/smstat/dayquot/" + name,
                              cap=1_280_000, byte_range=True)
        elif args.step == "sfc":
            _, result = fetch(args.out, "sfc", SFC_SOURCE)
        else:
            result = capture_roster(args.out, prior, target)
        print(canonical({"status": "CAPTURED", "source": args.step, **result}))
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(canonical({"status": "FAIL", "source": args.step, "error": str(error)}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
