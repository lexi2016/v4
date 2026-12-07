"""Read the Xiaoniu topic window for its existing owner to reconcile with D1."""
from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from datetime import date, datetime
import json
from pathlib import Path
import re
import subprocess
from typing import Any
from zoneinfo import ZoneInfo

BJT = ZoneInfo("Asia/Shanghai")
XIAONIU_GROUP = "15555851111822"
SEALED_START, SEALED_END = date(2026, 11, 23), date(2026, 11, 27)
MAX_PAGES = 20
PAGE_SIZE = 30
SAFETY = {
    "RESEARCH_ONLY": True,
    "FIT": 0,
    "orders_sent": False,
    "production_allowed": False,
    "buy_gate_updated": False,
}


def topic_time(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("topic clock lacks timezone")
    return stamp.astimezone(BJT)


def cli_page(cli: Path, cursor: str | None, *, runner=subprocess.run) -> Mapping[str, Any]:
    """Invoke the existing authenticated owner CLI. Suppress provider body on errors."""
    command = [
        str(cli), "group", "+topics", "--group-id", XIAONIU_GROUP,
        "--limit", str(PAGE_SIZE), "--json",
    ]
    if cursor:
        command.extend(("--end-time", cursor))
    result = runner(command, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
    if result.returncode:
        raise RuntimeError("ZSXQ_CLI_GROUP_FAILED")
    payload = json.loads(result.stdout.lstrip("\ufeff"))
    if not isinstance(payload, Mapping) or payload.get("success") is not True:
        raise ValueError("ZSXQ_CLI_SCHEMA")
    return payload


def collect_through_watermark(
    read_page: Callable[[str | None], Mapping[str, Any]],
    *,
    watermark: datetime,
    observed_at: datetime,
    max_pages: int = MAX_PAGES,
) -> dict[str, Any]:
    """Admit through the inclusive watermark without skipping equal-time topics.

    Timestamp-only pagination must cross strictly below the floor, or verify
    source exhaustion after having seen the floor itself. A stalled cursor,
    changing identity, malformed data or truncation leaves the watermark fixed.
    """
    if watermark.tzinfo is None or observed_at.tzinfo is None:
        raise ValueError("watermark and observation require timezone")
    watermark, observed_at = watermark.astimezone(BJT), observed_at.astimezone(BJT)
    if watermark > observed_at or watermark.date() <= SEALED_END and observed_at.date() >= SEALED_START:
        raise ValueError("invalid or sealed window")
    if type(max_pages) is not int or not 1 <= max_pages <= MAX_PAGES:
        raise ValueError("page budget outside 1..20")
    # Leave enough room to prove the floor without requested access to the sealed set.
    if watermark.date() <= SEALED_END:
        raise ValueError("watermark lacks an admissible older boundary page")

    collected: dict[str, tuple[datetime, dict[str, Any]]] = {}
    cursor: str | None = None
    previous_oldest: datetime | None = None
    saw_equal = False
    status = "PAGE_CAP_BEFORE_WATERMARK"
    pages = 0
    for pages in range(1, max_pages + 1):
        try:
            payload = read_page(cursor)
            if not isinstance(payload, Mapping):
                raise ValueError
            more = payload.get("has_more")
            rows = payload.get("topics_brief", payload.get("topics"))
            if type(more) is not bool or not isinstance(rows, list):
                raise ValueError
            if not rows:
                status = "COMPLETE" if saw_equal and not more else "WATERMARK_UNPROVEN"
                break
            parsed = []
            for entry in rows:
                if not isinstance(entry, Mapping):
                    raise ValueError
                key = str(entry.get("topic_id") or entry.get("id") or "")
                raw_time = entry.get("create_time")
                if not re.fullmatch(r"[0-9]{6,25}", key) or not isinstance(raw_time, str):
                    raise ValueError
                clock = topic_time(raw_time)
                if SEALED_START <= clock.date() <= SEALED_END:
                    raise ValueError
                parsed.append((clock, raw_time, key, entry))
            if any(first[0] < second[0] for first, second in zip(parsed, parsed[1:])):
                raise ValueError
            if previous_oldest is not None and parsed[0][0] > previous_oldest:
                raise ValueError
            oldest, next_cursor, _, _ = parsed[-1]
            for clock, _, key, entry in parsed:
                if clock < watermark or clock > observed_at:
                    continue
                saw_equal |= clock == watermark
                prior = collected.get(key)
                if prior is not None and prior[0] != clock:
                    raise ValueError
                if prior is None:
                    collected[key] = clock, dict(entry)
            if oldest < watermark or saw_equal and not more:
                status = "COMPLETE"
                break
            if not more:
                status = "WATERMARK_UNPROVEN"
                break
            if previous_oldest is not None and oldest >= previous_oldest:
                status = "CURSOR_STALLED_BEFORE_WATERMARK"
                break
            cursor, previous_oldest = next_cursor, oldest
        except (ValueError, TypeError, OverflowError, OSError, RuntimeError, subprocess.SubprocessError):
            status = "PAGE_INVALID_OR_UNAVAILABLE"
            break

    ordered = sorted(collected.items(), key=lambda item: (item[1][0], item[0]))
    candidate = ordered[-1][1][0] if ordered else watermark
    return SAFETY | {
        "status": status,
        "group_id": XIAONIU_GROUP,
        "parts_read": pages,
        "topic_count": len(ordered),
        "lower_inclusive_bjt": watermark.isoformat(),
        "upper_inclusive_bjt": observed_at.isoformat(),
        "source_confirmed_through_watermark": status == "COMPLETE",
        "candidate_watermark_bjt": candidate.isoformat() if status == "COMPLETE" else None,
        "d1_write_status": "NOT_ATTEMPTED",
        "topics": [item[1][1] for item in ordered],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", required=True, type=Path)
    parser.add_argument("--watermark", required=True, type=topic_time)
    parser.add_argument("--observed-at", required=True, type=topic_time)
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = collect_through_watermark(
        lambda cursor: cli_page(args.cli, cursor), watermark=args.watermark,
        observed_at=args.observed_at, max_pages=args.max_pages,
    )
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, separators=(",", ":"))
        output.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k != "topics"}))
    return 0 if result["status"] == "COMPLETE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
