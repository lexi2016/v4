"""Read-only W35 projection. Run after the three tiers are locked."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta, timezone
import io
import math
from statistics import mean

BJT = timezone(timedelta(hours=8))
GAP = "DATA_GAP"
LOCAL = "DOMESTIC_ONLY"
PENDING = "PENDING_1130"
STRONG = "海外强共振"
REGULAR = "⚪ 内资独立/常规"
TIERS = {"GREEN_RESONANCE", "WHITE_QUANT_ONLY", "RED_ALERT"}
FIELDS = ("global_sector","global_premarket_tag","global_catalyst_type","midday_resonance_confirm")
LABELS = {"TECH_BREAKTHROUGH_LAUNCH":"真趋势-技术突破", "MACRO_TARIFF_CENTRAL_BANK":"真趋势-宏观政策",
          "SUPPLY_PRICE_CYCLE":"真趋势-供需涨价", "MEDIA_SENTIMENT_SPILLOVER":"陷阱预警-媒体情绪",
          "EARNINGS_BEAT":"陷阱预警-财报兑现"}

def require(test, message):
    if not test:
        raise ValueError(message)

def stamp(s):
    t = datetime.fromisoformat(s)
    require(t.tzinfo is not None, "timestamp without timezone")
    return t.astimezone(BJT)

def sector_map(baskets, subindustries, codes):
    """Use actual W8 tickers first, then unique existing subindustry peers. Never guess ties."""
    by_code, by_kind = defaultdict(set), defaultdict(set)
    for key, industry in baskets.items():
        for ticker in industry["a_stocks"]:
            code = ticker.replace(".SS", ".SH")
            by_code[code].add(key)
            if subindustries.get(code):
                by_kind[subindustries[code]].add(key)
    result = {}
    for code in codes:
        kind = subindustries.get(code, "")
        keys = by_code.get(code) or by_kind.get(kind, set())
        basis = "W8" if code in by_code else "TDX_PEER"
        if not keys and kind:
            keys = {k for k,b in baskets.items() if any(
                len(w)>=2 and w in kind for w in b.get("keywords_cn", []))}
            basis = "TDX_W8_KEYWORD"
        if len(keys) == 1:
            result[code] = (next(iter(keys)),basis,kind or GAP)
        elif not kind or keys:
            result[code] = (GAP,"AMBIGUOUS" if keys else "MISSING",kind or GAP)
        else:
            result[code] = (LOCAL,"NO_W8_MATCH",kind)
    return result

def overseas(returns, required):
    """W8-R07A market-equal thresholds, BJT 08:25, no HK or later bars."""
    if "us" not in required or not set(required).intersection({"jp","kr","tw"}):
        return GAP
    vals = [returns.get(x) for x in required]
    if any(v is None or not math.isfinite(v) for v in vals):
        return GAP
    strong = (sum(v >= .012 for v in vals) >= 2 or
              (returns["us"] >= .015 and any(returns[k] >= .010 for k in required if k != "us")))
    return STRONG if strong and mean(vals) >= .010 else "未达强共振"

def confirm(tag, drift):
    if tag in (LOCAL,"未达强共振"):
        return REGULAR
    if tag != STRONG or drift is None or not math.isfinite(drift):
        return GAP
    return "🔥 全球真共振确认" if drift >= 0 else "⚠️ 假补涨防追高"

def label_catalyst(classification, items, media_keywords):
    if not items:
        return GAP
    cat = classification["catalyst_class"]
    if cat == "MEDIA_SENTIMENT_SPILLOVER" and not any(
        k in t["title"].lower() for k in media_keywords for t in items
    ):
        return "无硬催化"
    # CAPEX is a distinct category with no authorized W35 equivalent.
    return LABELS.get(cat,GAP)

def verify_watch(rows, audit, cut, live):
    require(rows and len(rows)==len({r["ts_code"] for r in rows})==audit["total_watchlist_stocks"],"duplicate or missing stock")
    require(stamp(audit["cutoff_bjt"])==cut and audit["ann_rules_self_check"]=="8/8","rules/cutoff")
    if live:
        require(audit["dry_run"] is False and cut <= stamp(audit["executed_at"]) <
                cut.replace(hour=9,minute=30), "not a natural pre-open run")
        stats=audit["cninfo_stats"]
        require(stats["ok_queries"]==stats["total_watchlist"]==len(rows) and not stats["failed_codes"],"official announcement gap")
    require(Counter(r["tier_code"] for r in rows)==audit["tier_counts"],"tier counts")
    for r in rows:
        require(all(str(v or "").strip() for v in r.values()), "empty field")
        require(r["tier_code"] in TIERS and r["trade_date"]==cut.date().isoformat()
                and stamp(r["cutoff_bjt"])==cut and r["ts_code"].endswith((".SH",".SZ",".BJ")), "date/market")
        require(r["ann_light"] in {"RED","GREEN","YELLOW"}, "missing announcement status")
        require(r["ann_light"]!="RED" or r["tier_code"]=="RED_ALERT","red leak")
        if r["n19_fact_status"]!="NO_EVIDENCE_TEXT":
            require(r["hardlock_v2_pass"]==r["v221_pass"]=="True" and stamp(r["n19_published_at"])<=cut, "evidence check")

def annotate(rows, mapping, snapshots, cut):
    out = []
    for row in rows:
        sid, basis, kind = mapping[row["ts_code"]]
        entry = snapshots.get(sid)
        if sid in (LOCAL,GAP):
            tag, cat = sid, ("无硬催化" if sid==LOCAL else GAP)
        elif not entry:
            tag, cat = GAP, GAP
        else:
            require(stamp(entry["cutoff"])==cut and stamp(entry["observed"])<=cut, "snapshot lookahead")
            tag, cat = entry["tag"],entry["catalyst"]
        out.append(dict(row,global_sector=sid,global_premarket_tag=tag,global_catalyst_type=cat,
                        midday_resonance_confirm=PENDING,sector_basis=basis,tdx_industry=kind))
    require(all(all(a[k]==v for k,v in b.items()) for a,b in zip(out,rows,strict=True)), "tier mutation")
    return out

def board(rows, template, midday=None):
    result = []
    for row in rows:
        values = {k:row[k] for k in ("cutoff_bjt","tier","tier_code","ts_code","entity_name","pools",
                  "ann_light","zge_pos_bucket","w33_heat_tag","n19_fact_status","n19_source_batch","verbatim_quote_1sent",*FIELDS)}
        rec = dict.fromkeys(template,"")
        rec.update(values,week_id="W35",signal_date=row["trade_date"],status_flag="PENDING_T0_CLOSE",
                   audit_note="NATURAL_FORWARD_TRACK",t0_date=row["trade_date"],am_drift="")
        if midday is not None:
            drift = midday.get(row["global_sector"])
            rec["midday_resonance_confirm"] = confirm(row["global_premarket_tag"],drift)
            rec["am_drift"] = format(drift,".10g") if drift is not None and math.isfinite(drift) else (LOCAL if row["global_sector"]==LOCAL else GAP)
        result.append(rec)
    return result

def csv_bytes(rows):
    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf,fieldnames=list(rows[0]),lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode()

def markdown(rows, title, scoring=False):
    def record(cells):
        return "| " + " | ".join(str(v).replace("|","\\|").replace("\n","<br>") for v in cells) + " |"
    lines=["# "+title,"",rows[0]["cutoff_bjt"]+"　仅供研究。海外标签不参与分层。", "",
           "W8 代表股优先，同一通达信细分行业仅在唯一对应时映射。DOMESTIC_ONLY 表示没有匹配，DATA_GAP 表示缺证。",
           "台湾 09:00 开盘。盘前缺数不补零，午盘不回填盘前。",""]
    if scoring:
        lines+=["T0 为观察日。T+1、T+2、T+5 均未结算，收益、胜率和左尾待自然成熟。",
                "", "## 分组计数","",record(["档位","盘前","催化","午间","数量"]),record(["---"]*5)]
        groups=Counter((r["tier"],*(r[k] for k in FIELDS[1:])) for r in rows)
        lines += [record([*g,n]) for g,n in sorted(groups.items())]+[""]
    lines.extend(["## 逐股明细",""])
    heads=["档位","股票","代码","触发依据","跨市场行业","盘前","催化","午间"]+(["am_drift"] if scoring else [])
    lines.extend([record(heads),record(["---"]*len(heads))])
    for r in rows:
        why=r["n19_verbatim_quote"] if r["tier_code"]=="GREEN_RESONANCE" else r["tier_reason"]
        lines.append(record([r["tier"],r["entity_name"],r["ts_code"],why,*(r[k] for k in FIELDS)]+([r["am_drift"]] if scoring else [])))
    return ("\n".join(lines)+"\n").encode()
