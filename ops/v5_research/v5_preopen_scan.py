"""Run the reviewed V5-119 filing classifier at the V5 research entry."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, time, timedelta
import json
from pathlib import Path
import re
from threading import Event, Lock

from ops.v5_research.v5119 import filings

SOURCE_SHA256 = "8d91a96274a464a8a771df0e3912e28eae930fbae7e354b751794b700d9e09a0"
RULES_SHA256 = filings.hash_bytes(Path(filings.__file__).read_bytes())
BODY_BUDGET = 30
POOL_LIMIT = 3000
WORKERS = 8
_RUN_LOCK = Lock()
BODY_RISK = frozenset({"UNLOCK", "LARGE_REDUCTION"})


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", type=date.fromisoformat, required=True)
    parser.add_argument("--universe", type=Path, required=True)
    parser.add_argument("--universe-sha256", required=True)
    parser.add_argument("--clock-witnesses", type=Path)
    parser.add_argument("--clock-sha256")
    parser.add_argument("--body-budget", type=int, default=BODY_BUDGET)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if bool(args.clock_witnesses) != bool(args.clock_sha256):
        parser.error("provide the exact clock bundle path and SHA-256 together")
    if args.output.exists():
        parser.error("output must be a new run artifact")
    result = run_scan(
        args.trade_date, explicit_json(args.universe, args.universe_sha256),
        universe_sha256=args.universe_sha256, body_budget=args.body_budget,
        clock_witnesses=explicit_json(args.clock_witnesses, args.clock_sha256)
        if args.clock_witnesses else None, clocks_sha256=args.clock_sha256,
    )
    with args.output.open("x", encoding="utf-8") as destination:
        json.dump(result, destination, ensure_ascii=False, separators=(",", ":"))
        destination.write("\n")
    print(json.dumps({key: value for key, value in result.items() if key != "rows"}))
    return 0 if not result["status"].startswith("PARTIAL") else 2


if __name__ == "__main__":
    raise SystemExit(main())
