"""A deterministic post-processor. Only natural raw receipts can produce a Day-1 board."""
import csv
import json
from pathlib import Path
from datetime import datetime
from global_resonance import (BJT, FIELDS, annotate, board, csv_bytes, markdown,
                              require, stamp, verify_watch)
from w35_capture import frozen, mappings, sig, check_snapshot

def run(raw, cut, src, tdx, pre, template, dest, midday=None):
    audit=json.loads((raw/"pipeline_run_audit.json").read_bytes())
    name=f"V5_RESONANCE_WATCHLIST_{cut:%Y%m%d_%H%M}"
    source=raw/(name+".csv")
    require(sig(source)==audit["artifacts"]["csv"]["sha256"] and
            sig(raw/(name+".md"))==audit["artifacts"]["md"]["sha256"], "raw byte drift")
    require(cut.isoformat()=="2026-12-18T08:25:00+08:00" and
            audit["ann_prereg_sha256"]=="301c125b08ddab05b0e7de1caeb1da7c34fe06dbced898a7d057fb05e9a6e0c5",
            "unexpected day or taxonomy")
    with source.open() as f:
        rows=list(csv.DictReader(f))
    verify_watch(rows,audit,cut,True)
    baskets=frozen(src)
    snapshot=check_snapshot(pre,cut,baskets)
    require(stamp(snapshot["cutoff"])==cut and stamp(snapshot["captured"])<=cut, "bad capture")
    mapping=mappings(tdx,baskets,[r["ts_code"] for r in rows])
    tagged=annotate(rows,mapping,snapshot["sectors"],cut)
    require(sig(template)=="ef2561047857e1a2a570ea6b9051cc90bd274a0204d83cf72d8ef3d8bd8fc02c","template mismatch")
    noon=None
    if midday:
        amcut=cut.replace(hour=11,minute=30)
        data=check_snapshot(midday,amcut,baskets,True)
        require(stamp(data["cutoff"])==amcut and amcut<=stamp(data["captured"])<=datetime.now(BJT) and
                stamp(data["captured"]).date()==cut.date(),"invalid midday")
        noon={k:v["am_drift"] for k,v in data["sectors"].items()}
    with template.open() as f:
        scores=board(tagged,next(csv.reader(f)),noon)
    joined=[dict(r,**{k:s[k] for k in (*FIELDS,"am_drift")}) for r,s in zip(tagged,scores,strict=True)]
    score="V5_W35_FORWARD_WINRATE_SCOREBOARD"
    artifacts={name+".csv":csv_bytes(tagged),name+".md":markdown(tagged,"量价 × V5 共振观察表 · 12 月 18 日盘前"),
               score+".csv":csv_bytes(scores),score+".md":markdown(joined,"W35 前瞻记分板 · 第 1 日",True)}
    if midday:
        prefix=f"V5_MIDDAY_RESONANCE_{cut:%Y%m%d}_1130"
        artifacts[prefix+".csv"]=csv_bytes([{k:r[k] for k in ("trade_date","ts_code","entity_name","tier",*FIELDS,"am_drift")} for r in joined])
    require(all(0<len(v)<=9000000 for v in artifacts.values()),"size")
    dest.mkdir(exist_ok=True,parents=True)
    for key,v in artifacts.items():
        f=dest/key
        if f.exists():
            require(f.read_bytes()==v,"conflicting prior evidence")
        else:
            with f.open("xb") as h:
                h.write(v)
    return {name: sig(dest/name) for name in artifacts}
