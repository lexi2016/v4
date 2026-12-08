"""Deterministic manager views over verified, same-date native evidence."""
from collections import Counter
import math
import re
import unicodedata

from v4_core.contracts.publication import trade_date
from v4_core.contracts.workflows import SAFE, aware_timestamp, timestamp
from v4_core.read_models.workbench_native import read_hk_checkpoint
from v4_core.runner.native_d1 import PREPARED_MODE
from v4_core.strategies.manager_oversold import PRICE40_RULES_VERSION

_RULE = "HKEX_FORMAL_DISCLOSURE_SCREEN_V2"
_MONTHLY_REPORT = re.compile(r"[證证]券[變变][動动]月[報报]表")
_ROUTINE_DISCLOSURE = re.compile(
    r"翌日披露[報报]表|Next\s*Day\s*Disclosure|代表委任表格|股[東东]代理人委任表格|Proxy\s*Form|"
    r"股[東东](?:週|周|特[別别])大會通告|Notice\s+of\s+(?:Annual|Extraordinary)\s+General\s+Meeting|"
    r"[暫暂]停[辦办]理股份[過过][戶户]登[記记]|Closure\s+of\s+Register|海外[監监]管公告|Overseas\s+Regulatory|"
    r"董事名[單单]及?其?與?角色|List\s+of\s+Directors|投票[結结]果|Poll\s+Results|"
    r"授出[購购]股[權权]|授出[獎奖][勵励]股份|Grant\s+of\s+Share\s+Options|"
    r"致(?:登記|非登記)股[東东]之通知|公司[資资]料[報报]表|董事會召開日期|Date\s+of\s+Board\s+Meeting|"
    r"[變变]更[聯联]?席?公司秘[書书]|董事[辭辞]任|委任董事|執行董事辭任|獨立非執行董事辭任",
    re.IGNORECASE,
)
_MATERIAL_CATALYST = re.compile(
    r"[內内]幕消息|Inside\s+Information|盈喜|盈警|盈利[預预][喜警]|Positive\s+Profit\s+Alert|Profit\s+Warning|"
    r"[臨临]床|Clinical|NMPA|FDA|CDE|[獲获]批|授出[專专]利|[戰战]略合作|合作[協协][議议]|"
    r"配售新股份|完成根[據据]一般授權配售|Placing|私有化|Privatisation|收購守則|須予披露交易|"
    r"股價及成交量不尋常波動|Unusual\s+Price|繼續暫停買賣|[停復复]牌|最終發售價及配發結果|持續關連交易",
    re.IGNORECASE,
)
_HK_CODE = re.compile(r"HK\.[0-9]{5}")
_STRICT = {"SELECTED"}
_EXTENDED = {"SELECTED", "CONDITIONAL_WATCH"}


def workbench_oversold_inputs(native, history, membership, asof):
    """Use the native panel's audited checkpoint data for the existing 60/5 engine."""
    day = history["trade_date"]
    date = day.replace("-", "")
    body = history["payload"]
    dates = body["calendar"]["sessions"][-61:]
    compact = [session.replace("-", "") for session in dates]
    capture = max(history["observed_at"], membership["observed_at"], key=lambda value: timestamp(value, day))
    member_body = membership["payload"]
    scopes = member_body.get("providers", {})
    scope_sets = [set(scopes.get(p, {}).get("members", ())) for p in ("SSE", "SZSE")]
    if member_body.get("membership_effective_date") != day or not scope_sets[0] or scope_sets[0] != scope_sets[1]:
        raise ValueError("MANAGER_WORKBENCH_CONNECT_AUTHORITY_UNBOUND")
    members = scope_sets[0]
    calendar = {"verification": "VERIFIED", "sha256": body["calendar"]["sha256"], "target_date": date,
                "previous_session": compact[-1], "expected_high_sessions60": compact[:-1],
                "expected_volume_sessions5": compact[-6:-1]}
    records = []
    for symbol, name in body["scope"].items():
        entry = body["history"].get(symbol, {})
        volumes, price = entry.get("volume_basis"), entry.get("price_basis")
        rows = (read_hk_checkpoint(native, history, symbol) or [])[-61:]
        member = {"verification": "VERIFIED", "sha256": membership["input_sha256"],
                  "owner": membership["producer"], "available_at": membership["observed_at"],
                  "effective_from": date, "effective_through": date, "eligible": symbol in members}
        record = {"market": "HK_CONNECT", "symbol": "HK." + symbol[:5], "target_date": date, "name": name,
                  "owner": history["producer"], "source_sha256": entry.get("sha256", history["input_sha256"]),
                  "available_at": capture, "price_unit": "HKD", "volume_unit": volumes, "adjustment": price,
                  "calendar": calendar, "membership": member, "evidence_ids": [history["publication_id"], membership["publication_id"]]}
        if [row["trade_date"] for row in rows] != dates:
            record["window_gap"] = body["window_gaps"].get(symbol, "WORKBENCH_HK_CHECKPOINT_OR_WINDOW_UNAVAILABLE")
        else:
            last = rows[-1]
            record["previous_bar"] = {"session": compact[-1], "available_at": history["observed_at"],
                "close": str(last["close"]), "volume": str(last["volume"]), "adjustment": price,
                "price_unit": "HKD", "volume_unit": volumes, "suspended": last["volume"] == 0}
            record["high_history60"] = [{"session": row["trade_date"].replace("-", ""),
                "high": str(row["high"]), "price_unit": "HKD", "adjustment": price} for row in rows[:-1]]
            record["volume_history5"] = [{"session": row["trade_date"].replace("-", ""),
                "volume": str(row["volume"]), "volume_unit": volumes} for row in rows[-6:-1]]
        records.append(record)
    current = {"market": "HK_CONNECT", "target_date": date, "phase": "INTRADAY", "trigger": "MANUAL",
               "cutoff": asof.isoformat(), "rules_version": PRICE40_RULES_VERSION,
               "source_sessions": {"HK": compact[-1]}, "scope_refs": {}}
    return {"context": current, "batch": {"records": records, "input_sha256": history["input_sha256"],
                "coverage": {"scope_count": len(body["scope"]), "observed_count": len(records)},
                "gaps": ["OVERSOLD_SCOPE_D1_TOP100_ONLY"],
                "evidence_refs": [history["publication_id"], membership["publication_id"]]}}, members


def workbench_us_issuer_lane(context, membership, members):
    """Show verified same-issuer observations without passing the full selection universe."""
    source = context["payload"].get("us_issuer_observations")
    if not source:
        return None
    rows = []
    for value in source["rows"]:
        eligible = value["hk_symbol"] in members
        quote = value["quote"]
        verdict = "OBSERVATION_ONLY" if eligible else "NOT_SELECTED"
        reason = (f"{value['us_symbol']} 同发行人双市场挂牌 · {quote['trade_date']} 美股收盘 "
                  f"{quote['close']:.2f} USD（{quote['change_pct']:+.2f}%）· "
                  f"当日港股通 {'IN' if eligible else 'OUT'}")
        rows.append({**value, **SAFE, "symbol": value["hk_symbol"], "market": "HK", "decision": verdict,
                     "recommendation_status": "WATCH_ONLY" if eligible else "RESEARCH_ONLY", "reason": reason,
                     "membership_status": "IN" if eligible else "OUT",
                     "evidence_ids": [context["publication_id"], membership["publication_id"]]})
    return {"status": "PARTIAL", "rows": rows, "count": None, "diagnostic_rows": rows,
            "data_origin": "NATIVE_WORKBENCH_DIRECT_ISSUER_OBSERVATIONS",
            "coverage": {"scope_count": len(rows), "observed_count": len(rows), "assessed_count": len(rows),
                         "unassessed_count": 0, "scope": "VERIFIED_DIRECT_ISSUER_RELATION_ROWS_ONLY"},
            "cannot_confirm": ["US_MAPPING_FULL_SELECTION_UNIVERSE_NOT_CERTIFIED"]}


def _compact_text(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split())


def _positive_d1_members(record: dict, pool: dict | None) -> set[str]:
    day = record["trade_date"]
    if not pool or pool.get("trade_date") != day:
        return set()
    payload = pool.get("payload") or {}
    group = payload.get("pools", {}).get("hk_connect_pool", {})
    binding = group.get("source_binding") or {}
    if (group.get("status") != "READY" or group.get("cannot_confirm")
            or binding.get("role") != "HK_CONNECT_D1_TOP100_0_2"):
        return set()
    try:
        cutoff = timestamp(record["observed_at"], day)
        if pool.get("execution_mode") == PREPARED_MODE:
            observed = aware_timestamp(pool.get("observed_at"))
            signal = trade_date(binding.get("signal_date"))
            if (trade_date(payload.get("target_date")) != day or signal >= day
                    or not signal <= observed.date().isoformat() <= day
                    or not payload.get("calendar_sha256")
                    or payload["calendar_sha256"] != binding.get("calendar_sha256")
                    or aware_timestamp(payload.get("prepared_evidence_asof")) != observed):
                return set()
        else:
            observed = timestamp(pool.get("observed_at"), day)
        if observed > cutoff:
            return set()
    except (KeyError, TypeError, ValueError):
        return set()
    return {row["symbol"] for row in group["rows"] if row.get("target_date") in {day, day.replace("-", "")}}


def screen_disclosures(record: dict, positive_pool: dict | None, authority_record: dict | None = None) -> dict:
    """Apply only the verified document-type exclusion and scoped membership evidence."""
    payload = record["payload"]
    day = record["trade_date"]
    positive = _positive_d1_members(record, positive_pool)

    providers = {}
    if authority_record and authority_record["trade_date"] == day:
        authority = authority_record["payload"]
        if authority.get("membership_effective_date") == day:
            providers = authority["providers"]
    authority_members = {symbol for scope in providers.values() for symbol in scope["members"]}
    complete_authority = providers.keys() == {"SZSE", "SSE"}
    qualified_members = authority_members if complete_authority else authority_members | positive

    articles = []
    for row in payload["documents"]:
        title, head = _compact_text(row["title"]), _compact_text(row["body_text"][:400])
        ff301 = bool(_MONTHLY_REPORT.search(title) and head.upper().startswith("FF301") and _MONTHLY_REPORT.search(head))
        routine = ff301 or bool(_ROUTINE_DISCLOSURE.search(title))
        catalyst = (not routine) and bool(_MATERIAL_CATALYST.search(title))
        member_states = {symbol: "IN" if symbol in qualified_members else "OUT" if complete_authority else "UNKNOWN"
                         for symbol in row["stock_symbols"]}
        if complete_authority:
            eligibility_status = (
                "ELIGIBLE_CONFIRMED" if member_states and all(v == "IN" for v in member_states.values())
                else "INELIGIBLE_CONFIRMED"
            )
        else:
            eligibility_status = "ELIGIBILITY_UNCONFIRMED_NO_MONTHLY_AUTHORITY"
        if ff301:
            state, disposition = "NOT_SELECTED", "RULE_ARCHIVED"
            screening_rule = "HKEX_ROUTINE_FILING_EXCLUDED"
            reason = "FF301 例行证券变动月报，规则筛除"
        elif routine:
            state, disposition = "NOT_SELECTED", "RULE_ARCHIVED"
            screening_rule = "HKEX_ROUTINE_FILING_EXCLUDED"
            reason = "港交所例行行政/披露公告，规则筛除"
        elif catalyst:
            state, disposition = "CONDITIONAL_WATCH", "CATALYST_WATCH"
            screening_rule = "HKEX_MATERIAL_CATALYST_WATCH"
            reason = "命中实质催化/资本事件关键词，列为条件观察（待月度港股通资格及正文人工复核）"
        else:
            state, disposition = "NOT_ASSESSED", "SOURCE_GAP"
            screening_rule = "HKEX_MANUAL_REVIEW_REQUIRED"
            reason = "本规则未覆盖该公告类型，等待原生事件评估"
        membership = "、".join(f"{symbol} {state_val}" for symbol, state_val in member_states.items())
        articles.append({
            "article_id": row["event_id"], "title": row["title"], "state": state,
            "disposition": disposition, "screening_rule": screening_rule,
            "eligibility_status": eligibility_status,
            "reason": f"港交所官方正文已核验 · {reason} · 港股通资格 {membership} · 发布时间 {row['published_at']}",
            "source_sha256": row["document_sha256"], "body_sha256": row["body_sha256"], "source_url": row["source_url"],
            "published_at": row["published_at"], "membership_by_symbol": member_states,
        })
    counts = Counter(article["state"] for article in articles)
    symbols = {symbol for article in articles for symbol in article["membership_by_symbol"]}
    qualified = len(symbols & qualified_members)
    unqualified = len(symbols) - qualified
    return {
        "articles": articles, "scope": "ADMITTED_HKEX_FULL_BODIES", "rule_id": _RULE, "rule_version": _RULE,
        "RESEARCH_ONLY": True, **SAFE,
        "classification_counts": {state: counts[state] for state in ("SELECTED", "CONDITIONAL_WATCH", "NOT_SELECTED", "NOT_ASSESSED")},
        "membership_counts": {"IN": qualified, "OUT": unqualified if complete_authority else 0,
                              "UNKNOWN": 0 if complete_authority else unqualified},
        "membership_evidence": {
            "status": "VERIFIED" if complete_authority else "CANNOT_CONFIRM", "target_date": day,
            "member_count": len(authority_members) if providers else None,
            "effective_from": day if providers else None, "effective_to": day if providers else None,
            "cutoff": authority_record["payload"]["observed_at"] if providers else None,
            "authority_sha256": authority_record["input_sha256"] if providers else None,
            "publication_id": authority_record["publication_id"] if providers else None,
            "authority_scopes": {provider: {key: scope[key] for key in ("effective_date", "record_count", "source_pages")}
                                 for provider, scope in providers.items()},
            "failure_code": None if complete_authority else "HK_CONNECT_EXACT_DAY_AUTHORITY_UNAVAILABLE",
            "positive_scope": "EXACT_DAY_EXCHANGE_LISTS" if complete_authority else "AVAILABLE_LISTS_AND_D1_MODEL_TOP100",
            "positive_publication_id": positive_pool["publication_id"] if positive and not complete_authority else None,
        },
    }


def _plan_decisions(plan: dict) -> dict[str, str]:
    order = ("SELECTED", "CONDITIONAL_WATCH", "OBSERVATION_ONLY", "NOT_SELECTED", "UNASSESSED")
    priority = {decision: len(order) - i for i, decision in enumerate(order)}
    decisions = {}
    for name, lane in plan["lanes"].items():
        if name == "review":
            continue
        for row in lane["rows"]:
            code = row.get("symbol", "")
            if not isinstance(code, str) or not code.endswith(".HK"):
                continue
            code = "HK." + code.removesuffix(".HK")
            if not _HK_CODE.fullmatch(code):
                continue
            decision = row.get("decision")
            if decision not in priority:
                decision = "OBSERVATION_ONLY" if row.get("recommendation_status") == "WATCH_ONLY" else "UNASSESSED"
            if priority[decision] > priority.get(decisions.get(code), 0):
                decisions[code] = decision
    return decisions


def manager_close_review(day: str, plan: dict, close: dict, model: dict) -> dict | None:
    """Evaluate the saved manager classification only within its recorded scope."""
    quotes = model.get("close_quote_evidence") or {}
    compact = day.replace("-", "")
    top = model.get("close_top20") or []
    if (close.get("trade_date") != day or close.get("kind") != "review" or close.get("slot") != "close"
            or not plan.get("run_id") or plan.get("date") != compact or plan.get("phase") == "NEXT_DAY"
            or quotes.get("coverage_status") != "READY" or len(top) != 20
            or {row.get("rank") for row in top} != set(range(1, 21))
            or len({row.get("code") for row in top}) != 20
            or any(not _HK_CODE.fullmatch(row.get("code") or "") or row.get("trade_date") not in {compact, day}
                   or type(row.get("pct_chg_close")) not in {int, float} or not math.isfinite(row["pct_chg_close"])
                   for row in top)):
        return None
    try:
        if timestamp(plan["cutoff_at"], day) > timestamp(quotes["source_timestamp"], day):
            return None
    except (KeyError, ValueError, TypeError):
        return None
    decisions = _plan_decisions(plan)
    compared = ("announcement", "us_mapping", "oversold", "hk_core")
    unresolved = [lane for lane in compared if plan["lanes"].get(lane, {}).get("status") not in {"READY", "READY_EMPTY"}]
    complete = not unresolved
    union = model.get("observed_stage_union")
    model_reference = (model.get("models") or {}).get("observed_0.2_prob_active")
    rows = []
    for row in sorted(top, key=lambda item: item["rank"]):
        code = row["code"]
        decision = decisions.get(code)
        rows.append({"rank": row["rank"], "symbol": code, "name": row.get("name"),
                     "actual_change": row["pct_chg_close"], "stock_decision": decision or ("NOT_IN_PLAN" if complete else None),
                     "strict_hit": True if decision in _STRICT else False if complete else None,
                     "extended_hit": True if decision in _EXTENDED else False if complete else None,
                     "missed_reason": (None if decision in _EXTENDED else "冻结计划内仅观察，无严格/扩展入选"
                         if decision == "OBSERVATION_ONLY" else "冻结计划策略证据不齐" if not complete else "冻结计划无入选")})
    metrics = {}
    for key in ("strict", "extended"):
        hits = sum(row[key + "_hit"] is True for row in rows)
        metrics[key + "_coverage"] = {"covered": hits, "denominator": 20, "ratio": hits / 20,
                                     "status": "COMPLETE" if complete else "SAVED_DECISIONS_LOWER_BOUND"}
    gap_codes = [f"MANAGER_PLAN_{lane.upper()}_DECISION_COVERAGE_INCOMPLETE" for lane in unresolved]
    if not union:
        gap_codes.append("MANAGER_REVIEW_STAGE_UNION_UNAVAILABLE")
    elif (len(union["stage_ids"]) != union["expected_stage_count"]
          or any(item["status"] not in {"READY", "READY_EMPTY"} or item["cannot_confirm"]
                 for item in model.get("observed_stage_inputs", {}).values())):
        gap_codes.append("MANAGER_REVIEW_STAGE_UNION_PARTIAL")
    mode = ("BACKFILL_RESEARCH_ONLY" if close["execution_mode"] != "NATURAL" or plan["execution_mode"] != "NATURAL"
            else "NATURAL_RESEARCH_ONLY")
    stage_count = len(union["stage_ids"]) if union else 0
    stage_expected = union["expected_stage_count"] if union else len(model.get("observed_stage_inputs", {}))
    return {
        "target_date": compact, "plan_run_id": plan["run_id"], "ranking_date": day, "mode": mode,
        "evaluation_scope_ref": ("完整收盘 Top20 · 冻结计划已保存判定" + ("（覆盖率下限）" if unresolved else "")
                                 + (f" · 已核阶段并集 {stage_count}/{stage_expected}" if stage_expected else "")),
        "status": "PARTIAL" if gap_codes else "READY",
        "selected_denominator": sum(decision == "SELECTED" for decision in decisions.values()), "top20_rows": rows,
        "lane_incremental_coverage": {key: {field: metric[field] for field in ("hit_count", "coverage_pct", "evidence_status")}
                                      for key, metric in (("stage_union", union), ("d1_model_reference", model_reference))
                                      if metric},
        **metrics, "stage_input_evidence": model.get("observed_stage_inputs", {}),
        "source_binding": {"plan_publication_id": plan["run_id"], "plan_input_sha256": plan["plan_input_sha256"],
                           "plan_cutoff_at": plan["cutoff_at"], "plan_execution_mode": plan["execution_mode"],
                           "close_publication_id": close["publication_id"], "close_input_sha256": close["input_sha256"],
                           "close_execution_mode": close["execution_mode"], "close_quote_evidence": quotes},
        "uncovered_reasons": gap_codes, "gaps": [{"code": reason} for reason in gap_codes], **SAFE,
    }
