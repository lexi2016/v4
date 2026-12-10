"""Explain skipped ranks from a signed B1-60 premarket export."""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path

LINE_ID = "LINE1_V4"
STRATEGY = "B1-60"
B1_RANK = "b160_entry_rank"
EXCLUSION_PATH = "picks.B1.slots.excluded_currently_held_in_score_order"
CODE = re.compile(r"[0-9]{6}\.(?:SH|SZ|BJ)")
SHA256 = re.compile(r"[0-9a-f]{64}")
LINE1_HEADER = ("ts_code", "stock_name", "line_id", "sub_strategy", "score_or_rank", "frozen_ts")
OUTPUT_HEADER = (
    "line_id", "sub_strategy", "signal_date", "trade_date", "entry_rank", "ts_code", "stock_name",
    "exclusion_reason", "filter_rule", "intent_path", "frozen_ts", "line1_csv_sha256",
    "intent_sha256", "score_table_sha256", "stock_name_authority_sha256",
)


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _pin(content: bytes, expected: str, reason: str) -> str:
    _require(isinstance(expected, str) and SHA256.fullmatch(expected)
             and sha256(content).hexdigest() == expected, reason)
    return expected


def _rank(value: str | int) -> int:
    try:
        text = str(value)
        _require(len(text) <= 16, "B1_EXCLUSION_RANK_INVALID")
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError("B1_EXCLUSION_RANK_INVALID") from exc
    _require(number.is_finite() and 1 <= number <= 1_000_000 and number == number.to_integral_value(),
             "B1_EXCLUSION_RANK_INVALID")
    return int(number)


def _read_csv(content: bytes, *, header=(), required=()) -> list[dict]:
    reader = csv.DictReader(io.StringIO(content.decode("utf-8"), newline=""))
    columns = tuple(reader.fieldnames or ())
    _require((not header or columns == header) and set(required) <= set(columns)
             and len(columns) == len(set(columns)), "B1_EXCLUSION_CSV_HEADER_INVALID")
    rows = list(reader)
    _require(all(None not in row and None not in row.values() for row in rows), "B1_EXCLUSION_CSV_WIDTH_INVALID")
    return rows


def export_exclusions(line1_raw: bytes, receipt_raw: bytes, intent_raw: bytes,
                      score_raw: bytes, names_raw: bytes, names_pin: str) -> bytes:
    receipt, intent, names = map(json.loads, (receipt_raw, intent_raw, names_raw))
    line1_sha = _pin(line1_raw, receipt["csv"]["sha256"], "B1_EXCLUSION_LINE1_SHA_MISMATCH")
    _require(len(line1_raw) == receipt["csv"]["bytes"], "B1_EXCLUSION_LINE1_BYTES_MISMATCH")
    intent_sha = _pin(intent_raw, receipt["intent_sha256"], "B1_EXCLUSION_INTENT_SHA_MISMATCH")
    score_sha = _pin(score_raw, intent["scored_file_sha256"]["B1"], "B1_EXCLUSION_SCORE_SHA_MISMATCH")
    _pin(names_raw, names_pin, "B1_EXCLUSION_NAME_AUTHORITY_SHA_MISMATCH")
    _require(intent.get("RESEARCH_ONLY") is True and type(intent.get("FIT")) is int and intent["FIT"] == 0
             and all(intent.get(field) is False for field in ("orders_sent", "production_allowed", "buy_gate_updated")),
             "B1_EXCLUSION_INTENT_SAFETY_INVALID")

    signal, target, frozen = intent["signal_date"], intent["target_date"], receipt["frozen_ts"]
    freeze_time = datetime.fromisoformat(frozen)
    _require(date.fromisoformat(signal) < date.fromisoformat(target)
             and signal == receipt["max_trade_date"] == names["trade_date"]
             and target == receipt["target_trade_date"] == names["payload"]["observation_date"]
             and names["payload"]["schema"] == "v4.native_workbench_day.v1"
             and freeze_time.date().isoformat() == target and freeze_time.utcoffset() == timedelta(hours=8),
             "B1_EXCLUSION_FROZEN_SCOPE_MISMATCH")

    line1 = _read_csv(line1_raw, header=LINE1_HEADER)
    _require(all(row["frozen_ts"] == frozen for row in line1), "B1_EXCLUSION_FROZEN_TS_MISMATCH")
    b1 = intent["picks"]["B1"]
    displayed = [(row["ts_code"], _rank(row["score_or_rank"])) for row in line1
                 if row["sub_strategy"] == STRATEGY and row["line_id"] == LINE_ID]
    _require(bool(displayed) and displayed == [(row["ts_code"], _rank(row["rank"])) for row in b1["candidates"]]
             and len({code for code, _ in displayed}) == len({rank for _, rank in displayed}) == len(displayed),
             "B1_EXCLUSION_DISPLAYED_RANKS_MISMATCH")

    scored = _read_csv(score_raw, required=("ts_code", "trade_date", "edge_eligible", B1_RANK))
    rank_by_code, code_by_rank = {}, {}
    for row in scored:
        code = row["ts_code"]
        _require(row["trade_date"] == signal and CODE.fullmatch(code), "B1_EXCLUSION_SCORE_SCOPE_INVALID")
        if row["edge_eligible"] == "False" and not row[B1_RANK]:
            continue
        _require(row["edge_eligible"] == "True" and row[B1_RANK], "B1_EXCLUSION_SCORE_ELIGIBILITY_INVALID")
        rank = _rank(row[B1_RANK])
        _require(code not in rank_by_code and rank not in code_by_rank, "B1_EXCLUSION_DUPLICATE_FROZEN_RANK")
        rank_by_code[code], code_by_rank[rank] = rank, code
    _require(all(rank_by_code.get(code) == rank for code, rank in displayed), "B1_EXCLUSION_SCORE_RANKS_MISMATCH")

    omitted = b1["slots"]["excluded_currently_held_in_score_order"]
    _require(isinstance(omitted, list) and len(set(omitted)) == len(omitted)
             and not set(omitted).intersection(code for code, _ in displayed)
             and all(code in rank_by_code for code in omitted), "B1_EXCLUSION_HELD_CODES_INVALID")
    emitted_ranks = {rank for _, rank in displayed}
    gap_ranks = set(range(1, max(emitted_ranks) + 1)) - emitted_ranks
    omitted_set = set(omitted)
    authority = names["payload"]["security_names"]
    result = io.StringIO(newline="")
    writer = csv.writer(result, lineterminator="\n")
    writer.writerow(OUTPUT_HEADER)
    for rank in sorted(gap_ranks):
        code = code_by_rank.get(rank)
        _require(code in omitted_set, f"B1_EXCLUSION_UNEXPLAINED_RANK:{rank}")
        name = authority.get(code)
        _require(isinstance(name, str) and bool(name.strip()), f"B1_EXCLUSION_NAME_UNAVAILABLE:{code}")
        writer.writerow((LINE_ID, STRATEGY, signal, target, rank, code, name, "EXCLUDED_CURRENTLY_HELD",
                         "exclude_owned=True", EXCLUSION_PATH, frozen, line1_sha, intent_sha, score_sha, names_pin))
    return result.getvalue().encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("line1", "receipt", "intent", "scores", "names", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--names-sha256", required=True)
    args = parser.parse_args()
    receipt = args.receipt.read_bytes()
    _pin(receipt, args.receipt_sha256, "B1_EXCLUSION_RECEIPT_SHA_MISMATCH")
    output = export_exclusions(args.line1.read_bytes(), receipt, args.intent.read_bytes(),
                               args.scores.read_bytes(), args.names.read_bytes(), args.names_sha256)
    with args.output.open("xb") as handle:
        handle.write(output)
    print(json.dumps({"bytes": len(output), "sha256": sha256(output).hexdigest()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
