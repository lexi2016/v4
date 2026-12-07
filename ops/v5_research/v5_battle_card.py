"""Build a research card by joining normalized message evidence with a V4 read projection."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from .v5_event_calendar import BJT, FIXED_FLAGS, calendar_items, is_sealed, receipt_bound, source_link, visible_time

from .v5_xiaoniu_observation import direct_observations

POSITION_FIELDS = ("ret_20d", "dist_ma60_pct")
PRICE_FIELDS = (*POSITION_FIELDS, "close_vs_ma20", "turnover_5d", "mv_yi")
HARD_TYPES = frozenset({
    "MAJOR_CONTRACT", "RESTRUCTURING_APPROVAL", "MAJOR_RESTRUCTURING_APPROVAL",
    "RESTRUCTURE_APPROVAL", "REORG_APPROVED", "RESUMPTION", "TRADING_RESUMPTION", "CLINICAL_MILESTONE",
    "CLINICAL_ENDPOINT", "LICENSE_OUT", "BD", "REGULATORY_APPROVAL", "PRODUCT_APPROVAL",
    "DRUG_APPROVAL", "TENDER_AWARD", "AWARDED_TENDER", "MAJOR_ORDER", "MAJOR_ASSET_RESTRUCTURING",
})
ABSOLUTE_RISKS = frozenset({
    "DELIST", "DELISTING", "DELISTING_NOTICE", "STAR_ST", "*ST", "INVESTIGATION", "FORMAL_INVESTIGATION",
    "OVERDUE", "DEBT_OVERDUE", "DEBT_DEFAULT", "MAJOR_REGULATORY_INQUIRY", "MAJOR_REGULATORY_QUERY",
})
UNLOCK_TYPES = {"UNLOCK", "LARGE_UNLOCK", "RESTRICTED_SHARE_UNLOCK"}
REDUCTION_TYPES = {"LARGE_REDUCTION", "REDUCTION_PLAN", "HOLDER_REDUCTION_PLAN", "SHAREHOLDER_REDUCTION"}
ACQUISITION_BAD = {"ACQUISITION_LOSS", "ACQUISITION_HIGH_PREMIUM"}
CODE_FORMAT = re.compile(r"^\d{6}\.(?:SH|SZ|BJ)$|^\d{5}\.HK$")
V4_BASIS = re.compile(r"(?:[A-Z0-9]+[_-])*QFQ(?:[_-][A-Z0-9]+)*", re.I)
SECTIONS = {
    "IGNITION_SIGNAL": "🟢 点火信号",
    "REALIZATION_WARNING": "🔴 兑现警示",
    "ABSOLUTE_RED": "⛔ 绝对红牌",
    "RED_REDUCTION": "🔴 底仓减持红牌",
    "YELLOW_REDUCTION": "🟡 题材减持黄牌",
    "UNLOCK_SPILLOVER_WATCH": "解禁外溢观察",
    "OPENING_REALIZATION_WARNING": "🔴 开幕兑现警示",
    "ADVANCE_WATCH_WINDOW": "🟢 提前潜伏窗",
    "WATCH": "观察",
    "CANNOT_CONFIRM": "待核",
}
CSV_FIELDS = (
    "record_type", "target_date", "research_as_of_bjt", "ts_code", "name", "label", "status",
    "position_pool", "topic_pool", *PRICE_FIELDS, "quote_asof", "quote_basis", "quote_source_locator", "quote_source_sha256",
    "reason", "event_ids", "event_start_date", "directions", "beneficiaries", "eligible_beneficiaries",
    "position_status", "quote_fallback_reason", "mention_count", "topic_ids",
    "observed_pct", "source_urls", "visible_times_bjt", "source_locators", "source_sha256s", *FIXED_FLAGS,
)


def finite_number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return None


def indexed(rows, label):
    result = {}
    for row in rows:
        code = row.get("ts_code")
        if not isinstance(code, str) or not CODE_FORMAT.fullmatch(code):
            raise ValueError(f"invalid {label} code {code!r}")
        if code in result:
            raise ValueError(f"duplicate {label} code {code}")
        result[code] = row
    return result


def type_of(event):
    return str(event.get("type", "")).strip().upper()


def admissible(items, limit):
    clean = []
    rejected = 0
    for row in items:
        if (receipt_bound(row) and source_link(row.get("url"))
                and visible_time(row.get("visible_at_bjt"), limit) is not None):
            clean.append(row)
        else:
            rejected += 1
    return clean, rejected


def price_projection(row, quote_date, authority):
    if not row:
        return {}, "MISSING_V4_PROJECTION"
    asof, basis = row.get("asof"), row.get("basis")
    metadata = {"quote_asof": asof, "quote_basis": basis}
    if (asof != quote_date or row.get("verified") is not True or not isinstance(basis, str)
            or not V4_BASIS.fullmatch(basis) or not isinstance(authority, dict)
            or not receipt_bound(authority) or authority.get("source") != "V4_LOCAL_AUTHORITY"
            or authority.get("asof") != asof or authority.get("basis") != basis
            or any(key in row and row[key] != authority[key] for key in ("source_locator", "source_sha256"))):
        return metadata, "STALE_OR_UNVERIFIED_V4_PROJECTION"
    metadata.update(quote_source_locator=authority["source_locator"], quote_source_sha256=authority["source_sha256"])
    fields = {field: finite_number(row.get(field)) for field in PRICE_FIELDS}
    status = "COMPLETE_V4_PROJECTION" if all(v is not None for v in fields.values()) else "PARTIAL_V4_PROJECTION"
    return {**fields, **metadata}, status


def position_ready(position):
    return all(finite_number(position.get(field)) is not None for field in POSITION_FIELDS)


def summarize(evidence):
    return [f"{type_of(x)} {x.get('summary') or ''}".strip() for x in evidence]


def classify(candidate, position, quote_status, hard_items, risks, opening_windows, rejected):
    hard = [x for x in hard_items if type_of(x) in HARD_TYPES]
    absolute = [x for x in risks if type_of(x) in ABSOLUTE_RISKS]
    open_releases, unlock_spillover, reduction = [], [], []
    ambiguous_risk = False
    for item in risks:
        risk_type = type_of(item)
        pct = finite_number(item.get("pct"))
        if risk_type in UNLOCK_TYPES:
            if pct is None or not 0 <= pct <= 100:
                ambiguous_risk = True
            elif pct >= 5:
                if item.get("explicit_no_reduce") is True:
                    unlock_spillover.append(item)
                elif item.get("explicit_no_reduce") is False:
                    open_releases.append(item)
                else:
                    ambiguous_risk = True
        if risk_type in REDUCTION_TYPES:
            unimplemented = item.get("unimplemented")
            if pct is None or not 0 <= pct <= 100 or not isinstance(unimplemented, bool):
                ambiguous_risk = True
            elif pct >= 1 and unimplemented:
                reduction.append(item)
    if receipt_bound(candidate) and str(candidate.get("name", "")).upper().startswith("*ST"):
        absolute.insert(0, {"type": "*ST", "summary": "冻结证券名称标记"})
    if absolute or open_releases:
        items = absolute + open_releases
        return "ABSOLUTE_RED", summarize(items)
    if reduction and candidate.get("position_pool") is True:
        return "RED_REDUCTION", summarize(reduction)
    if unlock_spillover:
        return "UNLOCK_SPILLOVER_WATCH", summarize(unlock_spillover)
    if opening_windows:
        return "OPENING_REALIZATION_WARNING", [x["name"] for x in opening_windows]
    ret, distance = position.get("ret_20d"), position.get("dist_ma60_pct")
    quality_risk = [x for x in hard if str(x.get("acquisition_quality", "")).upper() in {"LOSS", "HIGH_PREMIUM"}]
    quality_risk += [x for x in risks if type_of(x) in ACQUISITION_BAD]
    ready = quote_status in {"COMPLETE_V4_PROJECTION", "PARTIAL_V4_PROJECTION"} and position_ready(position)
    position_high = [name for name in POSITION_FIELDS if ready and position[name] >= 25]
    if hard and (position_high or quality_risk):
        return "REALIZATION_WARNING", summarize(hard) + [f"{x} >= 25%" for x in position_high] + summarize(quality_risk)
    if ambiguous_risk or rejected or candidate.get("risk_coverage") != "COMPLETE":
        return "CANNOT_CONFIRM", ["风险来源、可见时间或事件字段待核"] + summarize(hard + reduction)
    if reduction:
        if candidate.get("topic_pool") is True and ready and max(ret, distance) < 25:
            return "YELLOW_REDUCTION", summarize(reduction)
        return "WATCH" if ready else "CANNOT_CONFIRM", summarize(reduction) + ["题材池位置未通过黄牌条件"]
    if hard:
        if not ready:
            return "CANNOT_CONFIRM", summarize(hard) + [quote_status, "缺少 ret_20d 或 dist_ma60_pct"]
        if any(x.get("is_acquisition") is True and str(x.get("acquisition_quality", "")).upper() != "CLEAR" for x in hard):
            return "CANNOT_CONFIRM", summarize(hard) + ["收购标的损益或溢价未核实"]
        return "IGNITION_SIGNAL", summarize(hard)
    return "WATCH" if ready else "CANNOT_CONFIRM", ["一手硬催化待核"]


def evidence_fields(rows):
    return {
        "source_urls": list(dict.fromkeys(row["url"] for row in rows if source_link(row.get("url")))),
        "visible_times_bjt": list(dict.fromkeys(row["visible_at_bjt"] for row in rows if row.get("visible_at_bjt"))),
        "source_locators": list(dict.fromkeys(row["source_locator"] for row in rows if receipt_bound(row))),
        "source_sha256s": list(dict.fromkeys(row["source_sha256"] for row in rows if receipt_bound(row))),
    }


def build_card(payload):
    for key, expected in FIXED_FLAGS.items():
        if key in payload and (type(payload[key]) is not type(expected) or payload[key] != expected):
            raise ValueError(f"invalid safety flag {key}")
    target = date.fromisoformat(payload["target_date"])
    quote_date = date.fromisoformat(payload["quote_date"])
    as_of = datetime.fromisoformat(payload["research_as_of_bjt"])
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("research_as_of_bjt must be timezone-aware")
    as_of = as_of.astimezone(BJT)
    if is_sealed(target) or is_sealed(quote_date) or is_sealed(as_of.date()):
        raise ValueError("sealed date is out of scope")
    if not quote_date < target or quote_date > as_of.date():
        raise ValueError("quote date must precede target and be available at research as-of")
    fallback_reason = payload.get("quote_fallback_reason", "")
    if not isinstance(fallback_reason, str):
        raise ValueError("invalid quote fallback reason")
    trading_days = payload.get("trading_days") or []
    if trading_days:
        calendar = [date.fromisoformat(x) for x in trading_days]
        if any(is_sealed(day) for day in calendar):
            raise ValueError("sealed calendar rows are out of scope")
        eligible = [day for day in calendar if day < target]
        if (target not in calendar or quote_date not in eligible
                or (max(eligible) != quote_date and not fallback_reason.strip())):
            raise ValueError("target/quote date conflict with admitted exchange calendar")
    limit = min(as_of, datetime.combine(target, time(9, 15), BJT) - timedelta(microseconds=1))
    events = calendar_items(payload.get("events", []), target, limit,
                            preview_start=payload.get("preview_window_start"), preview_end=payload.get("preview_window_end"))
    by_security = defaultdict(list)
    for event in events:
        for member in event.get("beneficiaries", []):
            if not CODE_FORMAT.fullmatch(member):
                raise ValueError(f"invalid calendar beneficiary {member!r}")
            by_security[member].append(event)
    candidates = indexed(payload.get("candidates", []), "candidate")
    quotes = indexed(payload.get("quotes", []), "quote")
    stock_rows = []
    for code, candidate in sorted(candidates.items()):
        projected, quote_status = price_projection(quotes.get(code), quote_date.isoformat(), payload.get("quote_authority"))
        hard, rejected_hard = admissible(candidate.get("hard_catalysts", []), limit)
        risks, rejected_risk = admissible(candidate.get("risks", []), limit)
        relevant = by_security[code]
        opening = [x for x in relevant if x["window"] == "OPENING_REALIZATION_WARNING"]
        label, reasons = classify(candidate, projected, quote_status, hard, risks, opening, rejected_hard + rejected_risk)
        low_preview = [x for x in relevant if x["window"] == "ADVANCE_WATCH_WINDOW"] if (
            projected.get("ret_20d") is not None and projected["ret_20d"] < 15
            and position_ready(projected) and label in {"WATCH", "IGNITION_SIGNAL"}
        ) else []
        if label == "WATCH" and low_preview:
            label = "ADVANCE_WATCH_WINDOW"
            reasons = [x["name"] for x in low_preview]
        if low_preview:
            for event in low_preview:
                event.setdefault("eligible_beneficiaries", []).append(code)
        row = {
            "record_type": "SECURITY", "ts_code": code, "name": candidate.get("name", ""),
            "position_pool": candidate.get("position_pool"), "topic_pool": candidate.get("topic_pool"),
            **projected, "label": label, "status": quote_status, "reason": reasons,
            "position_status": "READY" if position_ready(projected) else "MISSING_OR_UNVERIFIED",
            "event_ids": [x["event_id"] for x in relevant], **evidence_fields(hard + risks + opening + low_preview),
        }
        stock_rows.append(row)
    calendar_rows = [{
        "record_type": "CALENDAR_EVENT", "name": row["name"], "label": row["window"],
        "status": "SOURCE_BOUND" if row["window"] == row["planned_window"] else "CANNOT_CONFIRM",
        "reason": [row.get("summary", "")], "event_ids": [row["event_id"]],
        "event_start_date": row["start_date"], "directions": row.get("directions", []),
        "beneficiaries": row.get("beneficiaries", []),
        "eligible_beneficiaries": row.get("eligible_beneficiaries", []), **evidence_fields([row]),
    } for row in events]
    diagnostic_rows = []
    for section, record_type in (("commodity_observations", "COMMODITY"), ("l4_signals", "L4"), ("special_checks", "SPECIAL_CHECK")):
        for row in payload.get(section, []):
            visible = visible_time(row.get("visible_at_bjt"), limit)
            bound = visible is not None and source_link(row.get("url"))
            raw_reasons = row.get("reason", [row.get("summary", "")])
            if not isinstance(raw_reasons, list):
                raw_reasons = [raw_reasons]
            diagnostic_rows.append({
                "record_type": record_type, "ts_code": row.get("ts_code", ""), "name": row.get("name", ""),
                "label": row.get("label", "OBSERVATION") if bound else "CANNOT_CONFIRM",
                "status": row.get("status", "SOURCE_BOUND") if bound else (row.get("status") if row.get("status") in {"AWAITING_0830", "SOURCE_OR_SESSION_MISSING", "SOURCE_OR_SESSION_MISMATCH", "REGULAR_SESSION_NOT_STARTED", "NOT_RUN"} else "CANNOT_CONFIRM"),
                "reason": raw_reasons, "observed_pct": finite_number(row.get("pct")) if bound else None,
                **(evidence_fields([row]) if bound else {}),
            })
    observation_rows = []
    if payload.get("xiaoniu_topics"):
        for code, name, mentions in direct_observations(
            payload["xiaoniu_topics"], payload.get("xiaoniu_security_master", []), limit
        ):
            projected, quote_status = price_projection(quotes.get(code), quote_date.isoformat(), payload.get("quote_authority"))
            observation_rows.append({
                "record_type": "XIAONIU_DIRECT_WATCH", "ts_code": code, "name": name,
                "label": "SELLSIDE_LOCATOR_ONLY", "status": quote_status,
                "position_status": "READY" if position_ready(projected) else "MISSING_OR_UNVERIFIED",
                "mention_count": len(mentions), "topic_ids": [x["topic_id"] for x in mentions],
                "reason": ["小牛组内明确点名，仅供检索定位。来源类型未逐条核实"],
                **projected, **evidence_fields(mentions),
            })
    observation_rows.sort(key=lambda r: (
        -r["mention_count"],
        r["position_status"] != "READY",
        max(r["ret_20d"], r["dist_ma60_pct"]) if r["position_status"] == "READY" else 0,
        r["ts_code"],
    ))
    metadata = {
        "target_date": target.isoformat(), "research_as_of_bjt": as_of.isoformat(),
        "quote_fallback_reason": fallback_reason, **FIXED_FLAGS,
    }
    return [{**metadata, **row} for row in stock_rows + calendar_rows + diagnostic_rows + observation_rows]


def clean_csv_value(value):
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, list):
        value = " | ".join(str(item) for item in value if item)
    if isinstance(value, str) and value.lstrip()[:1] in {"=", "+", "-", "@"}:
        return "'" + value
    return value


def md_text(value):
    return str(value or "").replace("\n", " ").replace("\r", " ").replace("|", "／").replace("<", "&lt;").replace(">", "&gt;")


def markdown(card, payload):
    target, as_of = payload["target_date"], payload["research_as_of_bjt"]
    stock_rows = [r for r in card if r["record_type"] == "SECURITY"]
    quote_status = Counter(r["status"] for r in stock_rows)
    complete = quote_status["COMPLETE_V4_PROJECTION"]
    partial = quote_status["PARTIAL_V4_PROJECTION"]
    stale = quote_status["STALE_OR_UNVERIFIED_V4_PROJECTION"]
    missing = quote_status["MISSING_V4_PROJECTION"]
    market_line = f"目标行情日期 {payload['quote_date']}。V4 同日权威投影完整 {complete} 股、部分 {partial} 股、过期或未核 {stale} 股、缺失 {missing} 股。"
    ready = sum(r.get("position_status") == "READY" for r in stock_rows)
    market_line += f"位置字段齐全 {ready} 股。"
    if payload.get("quote_fallback_reason"):
        market_line += f" 暂用 {payload['quote_date']} 日线。{md_text(payload['quote_fallback_reason'])}"
    if not (complete or partial):
        market_line += "未取得同日权威行情。"
    lines = [f"# {md_text(payload.get('card_version') or 'V5-121')} {target} 盘前研究作战表", "", f"研究截止 {as_of}。{market_line}", "",
             "`RESEARCH_ONLY=true / FIT=0 / orders_sent=false / production_allowed=false / buy_gate_updated=false`", ""]
    counts = Counter(row["label"] for row in stock_rows)
    lines += [f"候选 {len(stock_rows)} 只。" + "；".join(f"{label} {counts.get(key, 0)}" for key, label in SECTIONS.items()), ""]
    for key, label in SECTIONS.items():
        rows = [r for r in stock_rows if r["label"] == key]
        if key in {"WATCH", "CANNOT_CONFIRM"}:
            continue
        lines += [f"## {label}", ""]
        if not rows:
            lines += ["当前输入内无符合条件的已核实标的。", ""]
        for row in rows:
            reasons = "；".join(md_text(x) for x in row.get("reason", []) if x)
            links = " ".join(f"[证据{idx}]({url})" for idx, url in enumerate(row.get("source_urls", []), 1))
            lines.append(f"- {row['ts_code']} {md_text(row['name'])}。{reasons} {links}".rstrip())
        if rows:
            lines.append("")
    for record_type, title in (("CALENDAR_EVENT", "产业大会与政策日历"), ("COMMODITY", "隔夜商品"), ("L4", "L4 小牛共振"), ("XIAONIU_DIRECT_WATCH", "小牛直接点名观察栏"), ("SPECIAL_CHECK", "专项排查")):
        lines += [f"## {title}", ""]
        rows = [row for row in card if row["record_type"] == record_type]
        if not rows:
            lines += ["待核，当前输入未提供可列示资料。", ""]
        for row in rows:
            parts = [row.get("event_start_date"), row.get("ts_code"), row["name"], SECTIONS.get(row["label"], row["label"]), *(row.get("reason") or [])]
            if record_type == "XIAONIU_DIRECT_WATCH":
                parts.append(f"点名 {row['mention_count']} 篇")
                for field in POSITION_FIELDS:
                    value = row.get(field)
                    parts.append(f"{field} {value:+.2f}%" if value is not None else f"{field} 待核")
            if row.get("directions"):
                parts.append("受益方向 " + "、".join(row["directions"]))
            if row.get("eligible_beneficiaries"):
                parts.append("已核低位 " + "、".join(row["eligible_beneficiaries"]))
            links = " ".join(f"[来源{idx}]({url})" for idx, url in enumerate(row.get("source_urls", []), 1))
            lines.append("- " + "。".join(md_text(part) for part in parts if part) + (f" {links}" if links else ""))
        if rows:
            lines.append("")
    if payload.get("source_status"):
        lines += ["## 输入状态", ""]
        lines += [f"- {md_text(key)} {md_text(val)}" for key, val in sorted(payload["source_status"].items())]
        lines.append("")
    return "\n".join(lines)


def write_atomic(path, writer):
    tmp_path = None
    try:
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", newline="", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            writer(tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", required=True, type=Path)
    cli.add_argument("--output-dir", required=True, type=Path)
    args = cli.parse_args(argv)
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    rows = build_card(payload)
    prefix = f"V5_121_{date.fromisoformat(payload['target_date']):%m%d}_PREMARKET_BATTLE_CARD"
    md_file, csv_file = (args.output_dir / f"{prefix}.{ext}" for ext in ("md", "csv"))
    text = markdown(rows, payload)

    def write_csv(handle):
        output = csv.DictWriter(handle, fieldnames=CSV_FIELDS, lineterminator="\n")
        output.writeheader()
        output.writerows({k: clean_csv_value(v) for k, v in row.items()} for row in rows)

    write_atomic(md_file, lambda handle: handle.write(text))
    write_atomic(csv_file, write_csv)
    print(json.dumps({"rows": len(rows), "md": str(md_file), "csv": str(csv_file), **FIXED_FLAGS}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
