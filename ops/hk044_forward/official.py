"""Validate a bounded HKEX final quotation report and dated Connect membership."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from html import unescape
import re

from .evidence import at, require, session_date, stamp

START = re.compile(rb'''name\s*=\s*["']quotations["']''', re.IGNORECASE)
NUM = rb"([\d.,-]+)"
HEADER = re.compile(rb"^\s*[*#^+]?\s*(\d{1,5})\s+(.+?)\s+(HKD|CNY|RMB|USD|EUR)\s+(.+?)\s*$")
FIRST = re.compile(rb"\s+".join([NUM] * 4) + rb"\s*$")
SECOND = re.compile(rb"^\s*" + rb"\s+".join([NUM] * 4) + rb"\s*$")
WATCH = {"01880": "主轨", "02589": "主轨", "02476": "副轨", "02631": "副轨", "02672": "副轨"}


def value(raw):
    return Decimal(raw.replace(b",", b"").decode()) if raw != b"-" else None


def report_rows(body, session, wanted):
    header = datetime.strptime(session_date(session), "%Y-%m-%d").strftime("%d/%m/%Y").encode()
    require(header in body[:100_000], "HKEX quotation report date mismatch / pending publication")
    start = START.search(body)
    require(start is not None and wanted, "HKEX quotation section or roster missing")
    observed, pending, passed_end = {}, None, False
    last, max_code = "00000", max(wanted)
    for line in body[start.end():].splitlines():
        line = re.sub(rb"<[^>]*>", b"", line) if b"<" in line else line
        top = HEADER.fullmatch(line)
        if top:
            code = top[1].decode().zfill(5)
            require(code > last, "HKEX report stock section order changed before roster coverage")
            last, pending = code, None
            if code > max_code:
                passed_end = True
                break
            if code not in wanted:
                continue
            identity = {"code": code, "name": unescape(top[2].decode(errors="replace")),
                        "currency": top[3].decode()}
            fields = FIRST.fullmatch(top[4])
            if fields:
                pending = (identity, fields)
            elif b"SUSPENDED" in top[4] or b"HALTED" in top[4]:
                observed[code] = {**identity, "quote_status": "SUSPENDED_OR_HALTED"}
            continue
        if pending:
            identity, top_fields = pending
            pending = None
            bottom = SECOND.fullmatch(line)
            if bottom:
                close, previous, high = value(bottom[1]), value(top_fields[1]), value(top_fields[3])
                active = not (value(top_fields[4]) is None and high is None and value(bottom[3]) is None)
                observed[identity["code"]] = {
                    **identity, "quote_status": "QUOTED" if active else "NO_REPORTED_TRADES", "close_hkd": close, "exchange_prev_close_hkd": previous,
                    "high_hkd": high, "low_hkd": value(bottom[3]), "turnover_hkd": value(bottom[4]),
                    "shares": value(top_fields[4]),
                }
    require(passed_end, "report prefix does not cover maximal requested Connect security code")
    return observed


def roster_codes(roster, session):
    require(roster["snapshot_date"] == session and roster["complete"] is True, "dated Connect roster missing")
    require(stamp(roster["observed_at"]) <= at(session, "09:00:00"), "Connect roster arrived after opening")
    venues = roster["venues"]
    require(set(venues) == {"SH", "SZ"}, "both Southbound routes are required")
    codes = set()
    for venue in venues.values():
        require(venue["complete"] is True and venue["snapshot_date"] == session, "Connect route unverified")
        for row in venue["records"]:
            if row["trade_permission"] == "BUY_AND_SELL":
                require(re.fullmatch(r"[0-9]{5}", row["ticker"]) is not None,
                        "invalid official Southbound security code")
                effective_to = row.get("effective_to")
                require(row["effective_from"] <= session and (effective_to is None or session < effective_to),
                        "Connect record outside its effective dates")
                codes.add(row["ticker"])
    return codes


def return_pct(price, reference):
    return price / reference - 1 if price is not None and reference is not None and reference > 0 else None


def close_check(observed, roster, prior_prices=None):
    results, excluded, unknown = {}, {}, []
    for code in sorted(roster | WATCH.keys()):
        row = observed.get(code, {"code": code, "quote_status": "MISSING_REPORT_ROW"})
        result = {**row, "in_connect": code in roster}
        if row.get("currency") not in ("HKD", None):
            excluded[code] = "NON_HKD_COUNTER"
        elif row["quote_status"] in ("SUSPENDED_OR_HALTED", "NO_REPORTED_TRADES"):
            excluded[code] = row["quote_status"]
        elif row["quote_status"] != "QUOTED":
            if code in roster:
                unknown.append(code)
        else:
            previous = row["exchange_prev_close_hkd"]
            result["close_return"] = return_pct(row["close_hkd"], previous)
            result["intraday_high_return"] = return_pct(row["high_hkd"], previous)
            if prior_prices is not None:
                prior = prior_prices.get(code)
                result["strategy_prior_close_hkd"] = prior
                result["close_vs_strategy_prior"] = return_pct(row["close_hkd"], prior)
                result["high_vs_strategy_prior"] = return_pct(row["high_hkd"], prior)
            if code in roster and None in (result["close_return"], result["intraday_high_return"]):
                unknown.append(code)
        results[code] = result
    ranked = [row for code, row in results.items() if code in roster and code not in excluded
              and code not in unknown]
    top5 = sorted(ranked, key=lambda row: (-row["close_return"], row["code"]))[:5]
    m20 = sorted((row for row in ranked if row["intraday_high_return"] >= Decimal(".20")),
                 key=lambda row: (-row["intraday_high_return"], row["code"]))
    return {"status": "COMPLETE" if not unknown else "CANNOT_CONFIRM_FULL_RANK",
            "eligible_count": len(roster), "rankable_count": len(ranked), "coverage_exclusions": excluded,
            "unresolved_codes": unknown, "top5": top5, "intraday_m20": m20,
            "watch": [{**results[code], "track": group, "in_observed_top5": code in {r["code"] for r in top5},
                       "in_observed_intraday_m20": code in {r["code"] for r in m20}}
                      for code, group in WATCH.items()]}


def sfc_snapshot(html, prior, received_at):
    rows = []
    for tr in re.findall(r"(?is)<tr\b[^>]*>(.*?)</tr>", html):
        fields = [unescape(re.sub(r"<[^>]*>", "", cell)).strip()
                  for cell in re.findall(r"(?is)<td\b[^>]*>(.*?)</td>", tr)]
        if len(fields) == 4 and re.fullmatch(r"\d{5}", fields[2]):
            parsed = datetime.strptime(fields[0], "%d %b %Y").date()
            require(parsed <= date.fromisoformat(prior), "SFC index contains announcements after the cutoff date")
            rows.append((parsed, fields[2]))
    prior_day = date.fromisoformat(prior)
    require(rows and any((prior_day - day).days >= 364 for day, _ in rows), "SFC notice index coverage missing")
    return {"as_of": prior, "last_notice": max(day for day, _ in rows).isoformat(),
            "received_at": received_at.isoformat(), "basis": "HK036 trailing 365 calendar days of published SFC notices",
            "excluded_codes": sorted({f"HK.{code}" for day, code in rows if (prior_day - day).days < 365})}
