"""Research correction only. Preserve original signal time, rows and ledger."""
from collections import defaultdict
import hashlib
import json
import re

from global_resonance import require, stamp, TIERS

LEVEL = {"GREEN_RESONANCE": "绿", "WHITE_QUANT_ONLY": "白", "RED_ALERT": "红"}
RANK = {"GREEN": 0, "YELLOW": 1, "RED": 2}
TERMINATION = re.compile(r"(?:关于|^|：|:)终止(?:筹划|推进|实施)(?:本次)?(?:重大资产重组|重大资产收购|发行股份购买资产)(?:的公告|事项|暨|$)")


def evening(path, receipt_path, cut):
    """Use the whole-market list, even if the evening pool was empty."""
    raw = path.read_bytes()
    r = json.loads(receipt_path.read_bytes())
    data = json.loads(raw)
    entries = [x for x in r["files"] if x["file_name"] == path.name]
    require(len(entries) == 1 and entries[0]["bytes"] == len(raw) and
            entries[0]["sha256"] == hashlib.sha256(raw).hexdigest(), "evening digest")
    require(r["schema"] == "v5.evening_1900_risk_sweep.receipt.v1" and
            data["schema"] == "v5.evening_1900_risk_sweep.v1" and r["status"] == "PASS", "receipt")
    for x in (r, data):
        require(x["slot"] == "1900" and x["trade_date"] == cut.date().isoformat()
                and x["signal_date"] == data["signal_date"] < x["trade_date"]
                and x["observed_at"] == data["observed_at"], "evening identity")
    start, end, at = (stamp(data[k]) for k in ("window_start", "window_end", "observed_at"))
    require(start.date().isoformat() == end.date().isoformat() == at.date().isoformat()
            == data["signal_date"] and start <= end <= at <= stamp(r["completed_at"]) <= cut,
            "evening window")
    require(r["red_list_count"] == data["red_list_count"], "red count")
    hits = defaultdict(list)
    for key, count, light in (("red_list", "red_list_count", "RED"),
                              ("yellow_anomaly_list", "yellow_anomaly_count", "YELLOW")):
        require(len(data[key]) == data[count], "list count")
        for row in data[key]:
            require(re.fullmatch(r"[0-9]{6}", row["code"]) and row["title"].strip()
                    and start <= stamp(row["publish_time"]) <= end
                    and row["announcement_light"] == light, "invalid evening row")
            hits[row["code"]].append(row)
    return hits


def review(rows, hits, announcements, cut, stale):
    """Return an overlay, never rewrite the observed ledger. No automatic upgrades."""
    out = []
    codes = [x["ts_code"] for x in rows]
    require(codes and len(codes) == len({x[:6] for x in codes}) and
            set(announcements) <= set(codes) and set(stale) <= set(codes), "pool identity")
    for x in rows:
        code, old = x["ts_code"], x["tier_code"]
        require(re.fullmatch(r"[0-9]{6}\.(?:SH|SZ|BJ)", code) and old in TIERS and x["ann_light"] in RANK
                and stamp(x["cutoff_bjt"]) == cut and x["trade_date"] == cut.date().isoformat(),
                "mixed market or date")
        light = x["ann_light"]
        reasons = []
        for item in hits.get(code[:6], []):
            light = max(light, item["announcement_light"], key=RANK.get)
            reasons.append("晚间公告 " + item["title"])
        for a in announcements.get(code, []):
            require(stamp(a["ann_iso_cst"]) <= cut, "future announcement")
            if TERMINATION.search(a["title"]):
                light = "RED"
                reasons.append("巨潮 " + str(a["announcementId"]) + " " + a["title"])
        tier = old
        if light == "RED":
            tier = "RED_ALERT"
        elif code in stale and old == "GREEN_RESONANCE":
            tier = "WHITE_QUANT_ONLY"
            reasons.append(stale[code])
        if old == "GREEN_RESONANCE":
            reasons.append("历史线索，未证明隔夜新增，材料时间 " + x["n19_published_at"])
        if not reasons:
            reasons.append(x["tier_reason"] if old == "RED_ALERT" else
                           x["ann_display"] if light == "YELLOW" else "常规观察")
        # TDX peers or keyword hits alone cannot establish a stock's W8 exposure.
        direct = x["sector_basis"] == "W8"
        out.append(dict(ts_code=code, entity_name=x["entity_name"], pools=x["pools"],
                        original_tier=LEVEL[old], reviewed_tier=LEVEL[tier], reviewed_light=light,
                        reason=" / ".join(reasons).replace("🟡", "").replace("🔴", "").strip(),
                        tdx_industry=x["tdx_industry"],
                        industry_proxy=x["global_sector"] if direct else "无直接映射",
                        overseas=x["global_premarket_tag"] if direct else "不作个股推断"))
    return out
