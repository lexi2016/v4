"""Preserve verified HK diagnostics while exposing human-readable labels."""
import re

FUTU_MINUTE_GAP = re.compile(
    r"futu 只返回 (?P<available>[0-9]+)/(?P<requested>[0-9]+) 只标的分钟线，缺少："
    r"(?P<codes>HK\.[0-9]{5}(?:,HK\.[0-9]{5})*)"
)



def display_stage_gaps(evidence):
    displayed = {}
    details = {}
    for stage, item in evidence.items():
        displayed[stage] = item
        gaps = item.get("cannot_confirm", [])
        compact = []
        for gap in gaps:
            match = FUTU_MINUTE_GAP.fullmatch(gap) if isinstance(gap, str) else None
            if match:
                available, requested = int(match["available"]), int(match["requested"])
                codes = match["codes"].split(",")
                if requested - available == len(codes) == len(set(codes)):
                    compact.append(f"分钟线 {available}/{requested}，缺 {len(codes)} 只")
                    details.setdefault(gap.replace(",", ", "), []).append(stage)
                    continue
            if gap == "HK_STAGE_ORDERBOOK_INCOMPLETE":
                compact.append("盘口缺证")
                details.setdefault(gap, []).append(stage)
                continue
            compact.append(gap)
        if compact != gaps:
            displayed[stage] = {**item, "cannot_confirm": compact, "cannot_confirm_raw": gaps}
    return displayed, [f"{', '.join(stages)}：{gap}" for gap, stages in details.items()]


def summarize_hk_review(report: dict) -> dict:
    raw = report.get("stage_input_evidence")
    if not isinstance(raw, dict) or any(not isinstance(row, dict) for row in raw.values()):
        return report
    displayed, details = display_stage_gaps(raw)
    gaps = report.get("cannot_confirm")
    return {**report, "stage_input_evidence": displayed,
            "cannot_confirm": [*(gaps if isinstance(gaps, list) else []), *details]}
