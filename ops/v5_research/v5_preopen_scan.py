"""Run the reviewed V5-119 filing classifier at the V5 research entry."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import re
from threading import Event, Lock
from urllib.error import HTTPError
from urllib.parse import urlencode

from ops.v5_research.v5119 import filings

SOURCE_SHA256 = "8d91a96274a464a8a771df0e3912e28eae930fbae7e354b751794b700d9e09a0"
RULES_SHA256 = filings.hash_bytes(Path(filings.__file__).read_bytes())
BODY_BUDGET = 30
POOL_LIMIT = 3000
WORKERS = 8
_RUN_LOCK = Lock()
BODY_RISK = frozenset({"UNLOCK", "LARGE_REDUCTION"})
MARKET_TITLE_LIMIT = 60
MARKET_CLOCK_BUDGET = 30
MARKET_HARD_TYPES = frozenset({
    "MAJOR_CONTRACT", "AWARDED_TENDER", "REORG_APPROVED", "RESUMPTION",
    "CLINICAL_MILESTONE", "LICENSE_OUT", "DRUG_APPROVAL",
})


def explicit_json(path: Path, expected_sha: str):
    if not re.fullmatch("[0-9a-f]{64}", expected_sha):
        raise ValueError("an exact input SHA-256 is required")
    file = path.resolve(strict=True)
    sealed = {token for d in _sealed_dates() for token in (d.isoformat(), d.strftime("%Y%m%d"))}
    if any(token in str(file) for token in sealed):
        raise ValueError("sealed artifact identifier in input path")
    raw = file.read_bytes()
    if filings.hash_bytes(raw) != expected_sha:
        raise ValueError("input SHA-256 mismatch")
    return json.loads(raw)


def _sealed_dates():
    for offset in range((filings.SEALED_END - filings.SEALED_START).days + 1):
        yield filings.SEALED_START + timedelta(days=offset)


def _exact_codes(value) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= POOL_LIMIT:
        raise ValueError("provide an explicit bounded list of canonical A-share codes")
    codes = tuple(filings.code_of(code) for code in value)
    if list(codes) != value or len(set(codes)) != len(codes):
        raise ValueError("require unique exact codes with market suffixes")
    return codes


def _reviewed_clocks(witnesses, trade_date):
    result = defaultdict(list)
    if witnesses is None:
        return result
    if not isinstance(witnesses, dict) or not isinstance(witnesses.get("clocks"), list):
        raise ValueError("reviewed clock bundle schema mismatch")
    for row in witnesses["clocks"]:
        code = filings.code_of(row["ts_code"])
        precision = row["time_precision"]
        when = filings.stamp(row["public_at"])
        hosts = filings.ISSUER_CLOCK_HOSTS.get(code, ())
        url = row["clock_url"]
        notice_url = row.get("a_share_original_url", row.get("cninfo_url", ""))
        queue_day = date.fromisoformat(row["queue_date"])
        parsed_url = re.fullmatch(r"https://static\.cninfo\.com\.cn/finalpage/(\d{4}-\d{2}-\d{2})/(\d{6,20})\.[Pp][Dd][Ff]", notice_url)
        if (row["ts_code"] != code or not when or not filings.QUERY_START <= when.date() <= trade_date
                or not filings.QUERY_START <= queue_day <= trade_date
                or not parsed_url or parsed_url[2] != row["cninfo_id"]
                or date.fromisoformat(parsed_url[1]) != queue_day
                or not filings.vetted_clock_url(url, precision, issuer_hosts=hosts)
                or not re.fullmatch("[0-9a-f]{64}", row.get("public_clock_raw_sha256", ""))
                or (precision == "HKEX_RELEASE_MINUTE" and
                    row.get("hk_issuer_code") != filings.HKEX_ISSUER_ALIASES.get(code, "UNMAPPED"))):
            raise ValueError("unbound reviewed independent clock witness")
        result[code].append(row | {
            "code": code, "when": when, "issuer_hosts": hosts, "cninfo_url": notice_url,
        })
    return result


def _body_requirement(event):
    original = event["title"]
    if not event["url"] or re.search(r"核查意见|法律意见书|独立财务顾问|保荐机构", original):
        return None
    capture = filings.classify(original)
    if (capture.hard_risk | capture.soft_risk) & BODY_RISK:
        return 0
    if capture.hard_risk:
        return 1
    if capture.hard_catalyst or (capture.soft_catalyst & {"LICENSE_OUT", "CLINICAL_MILESTONE"}):
        return 2
    return None


def _clock_admitted(event):
    original = re.fullmatch(
        r"https://static\.cninfo\.com\.cn/finalpage/(\d{4}-\d{2}-\d{2})/(\d{6,20})\.[Pp][Dd][Ff]",
        event["url"],
    )
    return (event["state"] == "IN_CUTOFF" and bool(event["clock_url"])
            and bool(original) and original[2] == event["id"]
            and filings.QUERY_START <= date.fromisoformat(original[1]) <= filings.TRADE_DATE
            and filings.before_open(filings.stamp(event["public_at"]), event["precision"]))


def _event_output(event, body=None, body_status=None):
    result = filings.classify(event["title"], body or "", in_cutoff=True)
    detail = body_status or {"status": "BODY_NOT_REQUESTED"}
    return {
        "event_id": event["id"], "title": event["title"], "source_url": event["url"],
        "clock_url": event["clock_url"], "clock_precision": event["precision"],
        "public_at_bjt": event["public_at"], "body_status": detail["status"],
        "body_sha256": detail.get("pdf_sha256", ""),
        **result.as_dict(),
    }


def run_scan(
    trade_date: date,
    universe: list[str],
    *,
    universe_sha256: str,
    clock_witnesses=None,
    clocks_sha256: str | None = None,
    body_budget: int = BODY_BUDGET,
    read_directory=filings.read_directory,
    fetch_stock=filings.fetch_stock,
    body_extract=filings.body_extract,
) -> dict:
    """Read admitted evidence once for an explicit universe and actual observation time."""
    codes = _exact_codes(universe)
    if not re.fullmatch("[0-9a-f]{64}", universe_sha256):
        raise ValueError("an exact universe SHA-256 is required")
    if type(body_budget) is not int or not 0 <= body_budget <= BODY_BUDGET:
        raise ValueError("filing body budget exceeds scan contract")
    if (clock_witnesses is None) != (clocks_sha256 is None):
        raise ValueError("bind reviewed clock witnesses to their input SHA-256")
    if clocks_sha256 is not None and not re.fullmatch("[0-9a-f]{64}", clocks_sha256):
        raise ValueError("invalid reviewed clocks SHA-256")

    with _RUN_LOCK:
        filings.configure_preopen(trade_date, cutoff_time=time(9, 15))
        clocks = _reviewed_clocks(clock_witnesses, trade_date)
        if filings.OBSERVED_BEFORE.date() < filings.QUERY_START:
            raise ValueError("observation predates the query window")
        stopped = Event()
        pacer = filings.PublicPacer()
        directory, directory_sha = read_directory()
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            fetched = dict(zip(codes, pool.map(lambda c: fetch_stock(c, directory, clocks, stopped, pacer), codes)))
        admitted = {
            code: [event for event in fetched[code][0] if _clock_admitted(event)]
            for code in codes
        }
        ranked = []
        for events in admitted.values():
            for event in events:
                priority = _body_requirement(event)
                if priority is not None:
                    ranked.append((priority, event["public_at"], event["id"], event["url"], event))
        ranked.sort(key=lambda item: item[:4])
        unique = {}
        for *_, event in ranked:
            unique.setdefault((event["id"], event["url"]), event)
        eligible = list(unique.values())[:body_budget] if not stopped.is_set() else []
        body_results = {}
        for event in eligible:
            if not pacer.wait(stopped):
                break
            unique_key = event["id"], event["url"]
            body_results[unique_key] = body_extract(event)
        rows = []
        for code in codes:
            all_rows, query = fetched[code]
            events = []
            for event in admitted[code]:
                lookup = event["id"], event["url"]
                body, detail = body_results.get(lookup, (None, None))
                if lookup in unique and detail is None:
                    detail = {"status": "BODY_BUDGET_OR_ACCESS_DEFERRED"}
                events.append(_event_output(event, body, detail))
            name = query.get("current_issuer", "")
            rows.append({
                "ts_code": code, "name": name, "query_status": query["status"],
                "publication_catalog_status": query.get("publication_catalog", {}).get("status", ""),
                "status_risk": ["ST"] if filings.ST_NAME.search(name) else [],
                "clock_admitted_missing_or_unbound_original_count":
                    sum(event["state"] == "IN_CUTOFF" for event in all_rows) - len(events),
                "notice_state_counts": dict(Counter(event["state"] for event in all_rows)),
                "evidence_events": events, "query_evidence": query,
            })
        return filings.RULES | {
            "status": "PARTIAL_QUERY_COVERAGE" if any(row["query_status"] != "COMPLETE" for row in rows)
                else "QUERIES_COMPLETE_CLOCKS_AND_BODY_RECORDED_SEPARATELY",
            "run_mode": (
                "LIVE_PREOPEN_OBSERVATION" if filings.OBSERVED_BEFORE.date() == trade_date
                and filings.OBSERVED_BEFORE < filings.CUTOFF else "EVENING_PREVIEW"
                if filings.OBSERVED_BEFORE.date() < trade_date else "AS_OF_RESEARCH_REPLAY"
            ),
            "clock_contract": filings.CLOCK_CONTRACT,
            "v5119_reviewed_source_sha256": SOURCE_SHA256,
            "effective_rules_sha256": RULES_SHA256,
            "trade_date": str(trade_date), "provider_query_dates": filings.DATE_RANGE,
            "cutoff_bjt_exclusive": filings.CUTOFF.isoformat(),
            "admission_upper_bjt": filings.OBSERVED_BEFORE.isoformat(),
            "universe_sha256": universe_sha256, "reviewed_clocks_sha256": clocks_sha256,
            "cninfo_directory_sha256": directory_sha,
            "query_status_counts": dict(Counter(row["query_status"] for row in rows)),
            "clock_admitted_event_count": sum(len(row["evidence_events"]) for row in rows),
            "body_candidates": len(unique), "body_requests": len(body_results),
            "d1_watermark_used": False, "rows": rows,
        }



def _read_market_page(queue_start, trade_date, page):
    # The disclosure search lists all markets when stock and plate are empty.
    form = dict(
        pageNum=page, pageSize=30, column="szse", tabName="fulltext", plate="",
        stock="", searchkey="", secid="", category="", trade="",
        seDate=f"{queue_start}~{trade_date}", sortName="announcementId", sortType="desc", isHLtitle="false",
    )
    return filings.get_bytes(filings.QUERY, 1_500_000, urlencode(form).encode("ascii"))


def _market_titles(queue_start, trade_date, *, stop, pacer, read_page, max_pages):
    records, pages, seen = [], [], set()
    target, previous_id = None, None
    for page in range(1, max_pages + 1):
        if not pacer.wait(stop):
            return [], pages, "PROVIDER_ACCESS_STOP"
        try:
            raw = read_page(queue_start, trade_date, page)
            data = json.loads(raw)
        except (OSError, ValueError) as exc:
            error = f"HTTP_{exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
            pages.append({"page": page, "error": error})
            return [], pages, "PROVIDER_ACCESS_STOP" if error in {"HTTP_401", "HTTP_403", "HTTP_429"} else "QUERY_ERROR"
        if not isinstance(data, dict):
            return [], pages, "RESPONSE_SCHEMA_MISMATCH"
        items, total, more = data.get("announcements"), data.get("totalRecordNum"), data.get("hasMore")
        if items is None and total == 0 and more is False:
            items = []
        if not isinstance(items, list) or type(total) is not int or total < 0 or type(more) is not bool:
            return [], pages, "RESPONSE_SCHEMA_MISMATCH"
        pages.append({"page": page, "count": len(items), "reported_count": total,
                      "has_more": more, "bytes": len(raw), "sha256": filings.hash_bytes(raw)})
        if target is not None and target != total:
            return [], pages, "RESPONSE_TOTAL_CHANGED"
        target = total
        for item in items:
            if not isinstance(item, dict):
                return [], pages, "INVALID_ANNOUNCEMENT"
            identifier = (item.get("secCode"), str(item.get("announcementId") or ""))
            queued = filings.stamp(item.get("announcementTime"))
            if not identifier[1].isdigit() or not queued or not queue_start <= queued.date() <= trade_date:
                return [], pages, "INVALID_OR_OUTSIDE_ANNOUNCEMENT"
            if identifier in seen:
                return [], pages, "DUPLICATE_PAGE_ID"
            numeric_id = int(identifier[1])
            if previous_id is not None and numeric_id > previous_id:
                return [], pages, "RESPONSE_ORDER_CHANGED"
            previous_id = numeric_id
            seen.add(identifier)
            records.append(item)
        if not more:
            return (records, pages, "COMPLETE") if len(seen) == target else ([], pages, "INCOMPLETE_TOTAL")
        if not items or len(seen) >= target:
            return [], pages, "RESPONSE_PAGINATION_MISMATCH"
    return [], pages, "PAGINATION_CAP"


def _market_title_selected(title):
    if re.search(r"核查意见|法律意见书|独立财务顾问|保荐机构", title):
        return False
    candidate = filings.classify(title)
    return bool((candidate.hard_catalyst | candidate.soft_catalyst) & MARKET_HARD_TYPES)


def _market_body_positive(event, body, detail):
    if (not isinstance(body, str) or not body.strip()
            or detail.get("status") != "BODY_CHECKED"
            or not re.fullmatch("[0-9a-f]{64}", detail.get("pdf_sha256") or "")
            or len(set(detail["pdf_sha256"])) == 1):
        return None
    output = _event_output(event, body, detail)
    admitted = MARKET_HARD_TYPES.intersection(output["hard_catalyst"])
    if not admitted:
        return None
    # Treat clauses as content, avoiding unrelated contract termination/risk language
    # elsewhere in the PDF penalizing a verified hard headline.
    body_hard = set()
    body_context = body[:1500] if "LICENSE_OUT" in admitted else ""
    for clause in re.split(r"[。；;]+", body):
        compact = re.sub(r"\s+", "", clause)
        if not any(re.search(filings.POSITIVE[kind], compact, flags=re.I) for kind in (admitted - body_hard)):
            continue
        body_hard.update(filings.classify(compact, body_context).hard_catalyst)
        if admitted <= body_hard:
            break
    admitted &= body_hard
    if not admitted:
        return None
    return {**output, "hard_catalyst": sorted(admitted)}


def run_market_increment(
    trade_date, existing_codes, *, queue_start=None, visible_since=None, observed_at=None,
    clock_witnesses=None, clocks_sha256=None, max_pages=MARKET_TITLE_LIMIT,
    clock_budget=MARKET_CLOCK_BUDGET, body_budget=BODY_BUDGET, read_page=_read_market_page,
    read_directory=filings.read_directory, enrich_clocks=filings.enrich_publication,
    body_extract=filings.body_extract,
):
    """Scan the T-day title stream and extract only independently clocked pool-external hard filings."""
    codes = set(_exact_codes(existing_codes))
    queue_start = trade_date if queue_start is None else queue_start
    if not trade_date - timedelta(days=1) <= queue_start <= trade_date:
        raise ValueError("market increment queue must be T or T-1 through T")
    if (clock_witnesses is None) != (clocks_sha256 is None) or (
            clocks_sha256 is not None and not re.fullmatch("[0-9a-f]{64}", clocks_sha256)):
        raise ValueError("bind reviewed clocks to an input SHA-256")
    for value, maximum in ((max_pages, MARKET_TITLE_LIMIT), (clock_budget, MARKET_CLOCK_BUDGET), (body_budget, BODY_BUDGET)):
        if type(value) is not int or not 0 <= value <= maximum:
            raise ValueError("market increment budget outside contract")
    if not max_pages:
        raise ValueError("market increment page budget must be positive")
    for value in (visible_since, observed_at):
        if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
            raise ValueError("market increment bounds must be timezone-aware")

    with _RUN_LOCK:
        # T-day catalog entries may have been publicly released the prior evening.
        # Widen only the independent clock search, never the title-feed date bounds.
        clock_start = queue_start - timedelta(days=1)
        filings.configure_preopen(trade_date, query_start=clock_start, cutoff_time=time(9, 15))
        observed_at = filings.OBSERVED_BEFORE if observed_at is None else observed_at.astimezone(filings.BJT)
        if not queue_start <= observed_at.date() or observed_at > filings.OBSERVED_BEFORE:
            raise ValueError("market increment observation outside available window")
        if visible_since is not None:
            visible_since = visible_since.astimezone(filings.BJT)
            if not queue_start <= visible_since.date() or visible_since > observed_at:
                raise ValueError("invalid market increment lower bound")
        clocks = _reviewed_clocks(clock_witnesses, trade_date)
        stopped = Event()
        pacer = filings.PublicPacer()
        directory, directory_sha = read_directory()
        records, pages, feed_status = _market_titles(
            queue_start, trade_date, stop=stopped, pacer=pacer, read_page=read_page, max_pages=max_pages,
        )
        by_code, expanded = defaultdict(list), defaultdict(list)
        outcomes, clock_receipts, flagged_issuers = Counter(), {}, []
        observed_markets = Counter()
        for item in records:
            try:
                code = filings.code_of(item.get("secCode") or "")
            except ValueError:
                outcomes["OUTSIDE_A_SHARE_DIRECTORY"] += 1
                continue
            if code not in directory:
                outcomes["OUTSIDE_A_SHARE_DIRECTORY"] += 1
                continue
            observed_markets[code.rsplit(".", 1)[1]] += 1
            if code in codes:
                outcomes["IN_EXISTING_POOL"] += 1
                continue
            options = directory[code]
            if len(options) != 1 or (item.get("orgId") and item["orgId"] != next(iter(options))[0]):
                outcomes["ISSUER_AMBIGUOUS"] += 1
                continue
            try:
                notice = filings.announcement(code, item, clocks)
            except ValueError:
                outcomes["INVALID_A_SHARE_TITLE"] += 1
                continue
            by_code[code].append(notice)
        possible = []
        lookup_count = 0
        for code, filings_rows in sorted(by_code.items()):
            flags = [x for x in filings_rows if _market_title_selected(x["title"])]
            outcomes["NON_HARD_TITLE"] += len(filings_rows) - len(flags)
            if not flags:
                continue
            flagged_issuers.append(code)
            if any(x["state"] == "CUTOFF_TIME_UNRESOLVED" for x in flags):
                if lookup_count < clock_budget and not stopped.is_set():
                    filings_rows, receipt = enrich_clocks(code, filings_rows, clocks, stopped, pacer)
                    clock_receipts[code] = receipt
                    lookup_count += 1
                else:
                    outcomes["CLOCK_LOOKUP_DEFERRED"] += 1
            selected = {x["id"] for x in flags}
            for event in filings_rows:
                if event["id"] not in selected:
                    continue
                clock = filings.stamp(event["public_at"])
                if not _clock_admitted(event):
                    outcomes["AFTER_CUTOFF" if event["state"] == "AFTER_CUTOFF" else "TIME_OR_ORIGINAL_UNVERIFIED"] += 1
                elif filings.publication_upper_bound(clock, event["precision"]) > observed_at:
                    outcomes["NOT_YET_VISIBLE_AT_OBSERVATION"] += 1
                elif visible_since is not None and clock < visible_since:
                    outcomes["BEFORE_REQUESTED_WINDOW"] += 1
                else:
                    possible.append(event)
        possible.sort(key=lambda event: (event["public_at"], event["code"], event["id"]))
        attempted = 0
        for event in possible:
            if attempted == body_budget or not pacer.wait(stopped):
                outcomes["BODY_DEFERRED"] += len(possible) - attempted
                break
            attempted += 1
            body, detail = body_extract(event)
            evidence = _market_body_positive(event, body, detail or {})
            if evidence is None:
                outcomes[(detail or {}).get("status") if (detail or {}).get("status") not in
                         {None, "BODY_CHECKED"} else "BODY_DID_NOT_VERIFY_HARD_EVENT"] += 1
            else:
                expanded[event["code"]].append(evidence)
        rows = [{
            "ts_code": code, "name": next(iter(directory[code]))[1],
            "query_status": "HARD_TITLE_AND_BODY_VERIFIED", "risk_coverage": "PARTIAL",
            "evidence_events": events,
        } for code, events in sorted(expanded.items())]
        return filings.RULES | {
            "status": feed_status, "trade_date": trade_date.isoformat(),
            "provider_query_dates": f"{queue_start}~{trade_date}", "clock_query_dates": filings.DATE_RANGE,
            "source_url": filings.QUERY, "clock_contract": filings.CLOCK_CONTRACT,
            "cutoff_bjt_exclusive": filings.CUTOFF.isoformat(),
            "admission_upper_bjt": min(filings.CUTOFF, observed_at).isoformat(),
            "visible_since_bjt": visible_since.isoformat() if visible_since else None,
            "clock_witnesses_sha256": clocks_sha256, "cninfo_directory_sha256": directory_sha,
            "page_evidence": pages, "title_sort": "announcementId:desc",
            "feed_title_count": len(records), "market_title_counts": dict(observed_markets),
            "title_candidate_issuers": flagged_issuers, "clock_lookup_count": lookup_count,
            "clock_receipts": clock_receipts, "body_candidate_count": len(possible), "body_requests": attempted,
            "outcomes": dict(outcomes), "rows": rows,
        }

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", type=date.fromisoformat, required=True)
    parser.add_argument("--universe", type=Path, required=True)
    parser.add_argument("--universe-sha256", required=True)
    parser.add_argument("--clock-witnesses", type=Path)
    parser.add_argument("--clock-sha256")
    parser.add_argument("--body-budget", type=int, default=BODY_BUDGET)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--market-increment", action="store_true")
    parser.add_argument("--queue-start", type=date.fromisoformat)
    parser.add_argument("--visible-since", type=datetime.fromisoformat)
    parser.add_argument("--observed-at", type=datetime.fromisoformat)
    parser.add_argument("--max-pages", type=int, default=MARKET_TITLE_LIMIT)
    parser.add_argument("--clock-budget", type=int, default=MARKET_CLOCK_BUDGET)
    args = parser.parse_args()
    if bool(args.clock_witnesses) != bool(args.clock_sha256):
        parser.error("provide the exact clock bundle path and SHA-256 together")
    if args.output.exists():
        parser.error("output must be a new run artifact")
    universe = explicit_json(args.universe, args.universe_sha256)
    clocks = explicit_json(args.clock_witnesses, args.clock_sha256) if args.clock_witnesses else None
    common = dict(body_budget=args.body_budget, clock_witnesses=clocks, clocks_sha256=args.clock_sha256)
    if args.market_increment:
        result = run_market_increment(
            args.trade_date, universe, queue_start=args.queue_start, visible_since=args.visible_since,
            observed_at=args.observed_at, max_pages=args.max_pages, clock_budget=args.clock_budget, **common,
        )
        result["universe_sha256"] = args.universe_sha256
    else:
        if args.queue_start or args.visible_since or args.observed_at:
            parser.error("market date bounds require --market-increment")
        result = run_scan(args.trade_date, universe, universe_sha256=args.universe_sha256, **common)
    with args.output.open("x", encoding="utf-8") as destination:
        json.dump(result, destination, ensure_ascii=False, separators=(",", ":"))
        destination.write("\n")
    if args.market_increment:
        print(json.dumps({k: result[k] for k in ("status", "trade_date", "feed_title_count", "body_requests", "outcomes")}))
        return 0 if result["status"] == "COMPLETE" else 2
    print(json.dumps({key: value for key, value in result.items() if key != "rows"}))
    return 0 if not result["status"].startswith("PARTIAL") else 2


if __name__ == "__main__":
    raise SystemExit(main())
