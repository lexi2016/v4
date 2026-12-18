"""Verify the QFQ series visible at one dated cutoff. No historical-vintage claim."""
from datetime import datetime
from hashlib import sha256
import json,os,re
from pathlib import Path
from zoneinfo import ZoneInfo

BJT=ZoneInfo("Asia/Shanghai")
SCHEMA="v4.qfq_observed_close_prefix.v1"
SCOPE="REGISTERED_SELECTOR_AS_OF_SIGNAL_CLOSE"
PRICE_COLUMNS=["open","high","low","close","volume"]

def require(ok,reason):
    if not ok:raise ValueError(reason)

def canonical(x):
    return (json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()

def pinned(p,pin):
    p=Path(p)
    require(p.resolve()==p and p.is_file(),"UNSAFE_PIN")
    b=p.read_bytes()
    require(sha256(b).hexdigest()==pin,"PIN_DRIFT")
    return b

def prefix(frame,symbol,day,qual,snapshot):
    import numpy as np
    require(qual["status"]=="CURRENT_PRODUCER_ACCEPTED_FOR_REQUESTED_RESEARCH" and
            qual["symbol"]==symbol and str(qual["target_date"])==day,"ADMISSION")
    require(snapshot["event_coverage_complete"] is True and snapshot["accepted_evidence"]
            and str(snapshot["history_end_date"])==day and all(str(e["ex_date"])<=day for e in snapshot["events"]),"FACTOR_COVERAGE")
    data=frame.sort_values("trade_date",kind="stable")
    require(not data.empty and data.ts_code.eq(symbol).all() and data.exchange.eq(symbol[-2:]).all()
            and data.market_type.isin(["A_SHARE","BJ"]).all(),"SYMBOL_SCOPE")
    dates=data.trade_date.astype(str)
    require(not dates.duplicated().any() and dates.str.fullmatch("[0-9]{8}").all()
            and dates.iloc[0]==str(qual["history_start_date"])==str(snapshot["history_start_date"])
            and dates.iloc[-1]==day,"PREFIX_BOUNDARY")
    values=data[PRICE_COLUMNS].to_numpy(dtype="<f8")
    require(np.isfinite(values).all() and (values[:,4]>=0).all() and (values[-1,:4]>0).all()
            and (values[:,1]>=values[:,2]).all(),"PRICE_INTEGRITY")
    head=dict(symbol=symbol,asof=day,first=dates.iloc[0],rows=len(data),generation_id=qual["source_generation"],
              factor_sha256=sha256(canonical(snapshot)).hexdigest(),columns=PRICE_COLUMNS)
    h=sha256(canonical(head));h.update(dates.to_numpy(dtype="S8").tobytes());h.update(values.tobytes(order="C"))
    return dict(head,prefix_sha256=h.hexdigest(),complete=True)

def observe(context,good,bad,checkpoint):
    import time
    day=str(context.target)
    require(good and not good&bad and set(context.source_scope)==good|bad,"PARTITION")
    ordered=sorted(good)
    out={};failed={};start=time.monotonic()
    for i in range(0,len(ordered),8):
        shard=ordered[i:i+8]
        frames=context.read_stock_frames(shard)
        for symbol in shard:
            try:
                _,generation,target,frame=frames[symbol]
                require(generation==context.generation and str(target)==day,"FRAME_IDENTITY")
                qual=context.qualify(symbol)
                require(qual.get("source_generation")==generation,"SOURCE_GENERATION")
                out[symbol]=prefix(frame,symbol,day,qual,context.snapshot["symbols"][symbol])
            except (KeyError,ValueError,TypeError,ArithmeticError) as error:
                failed[symbol]=str(error)[:140]
        if i%400==0 or i+8>=len(ordered):
            context.unchanged()
            checkpoint(out,failed,round(time.monotonic()-start,2))
    return out,failed


def after_success(result, ledger_root):
    """Original A lane, after dispatch. A failed/late dispatch can never enroll here."""
    from infrastructure.close_authority import ROOT, ENROLLED
    from infrastructure.hist_gap import partition, panel_gate
    from infrastructure.source_history import immutable, readonly
    from ops.research_panel_daily_product import SourceContext
    from ops.research_a_daily_physical import scheduled_storage
    from ops.dualcore_freeze import inputs
    day = result["business_date"]
    ledger = Path(ledger_root).resolve(strict=True)
    path = ledger / result["receipt_path"]
    require(path.is_relative_to(ledger) and path.resolve(strict=True) == path, "DISPATCH_PATH")
    terminal = path.read_bytes()
    dispatch = json.loads(terminal)
    require(dispatch["mode"] == "LIVE" and dispatch["status"] == result["status"] == "SUCCEEDED"
            and dispatch["run_id"] == result["run_id"] and dispatch["business_date"] == day
            and dispatch["slot"] == result["slot"] and dispatch["finished_at"]
            and datetime.now(BJT).strftime("%Y%m%d") == day, "DISPATCH_IDENTITY")
    work, = [r for r in dispatch["workload_results"] if r.get("workload_id") == "research_panel_daily_a"]
    require(work["status"] == "SUCCEEDED" and work["provider_invoked"] is True
            and work["source_recomputed"] is True and work["run_id"] == dispatch["run_id"]
            and work["asof_trade_date"] == day and work["lane"] == "A", "DISPATCH_OWNER")
    ref = work["numeric_close_receipt"]
    core = json.loads(pinned(ref["path"], ref["sha256"]))
    source = work["dated_source_receipt"]
    receipt = json.loads(pinned(source["path"], source["sha256"]))
    formula = receipt["formula"]
    data_root = Path(os.environ["V4_RESEARCH_PANEL_A_DATA_ROOT"])
    meta = Path(os.environ["V4_SELECTOR_POINTER"]).with_suffix(".json")
    before = meta.read_bytes()
    m = json.loads(before)
    target = m["target_trade_date"]
    require(target not in ENROLLED and target > day and core["data_date"] == day
            and core["run_id"] == work["run_id"] and core["dated_source_receipt"] == source
            and m["source_date"] == day and m["pit_safe"] is True and m["temporal_cutoff_safe"] is True
            and datetime.fromisoformat(m["published_at"]) <= datetime.fromisoformat(m["cutoff"]), "PUBLICATION")
    info = inputs(datetime.strptime(target, "%Y%m%d").date())
    inc = json.loads(info["increment"])
    with scheduled_storage():
        gate = panel_gate(receipt["sync"], formula, int(day), data_root, verify=True)
        status = gate["status"]
        require(status == core["source_status"] == work["source_status"] == receipt["source_status"]
                and status in {"PASS", "PASS_WITH_QUARANTINE"}, "UNAPPROVED_SOURCE")
        history = gate["source_history"]
        require(readonly(Path(history["path"])) == pinned(history["path"], history["sha256"]), "HISTORY")
        good, bad = partition(receipt["sync"])
        ctx = SourceContext(data_root, int(day))
        require(ctx.generation == m["generation_id"] == inc["source_generation"]
                and ctx.receipt_ref["sha256"] == m["source_manifest_sha256"] == inc["source"]["sha256"]
                and inc["paired"] == formula["paired_publication"] and inc["snapshot"] == ctx.snapshot_ref
                and inc["raw_key_failures_in_signed_set"] == 0, "INCREMENT")
        out, failed = observe(ctx, good, bad, lambda *_: None)
        ctx.unchanged()
    require(not failed and set(out) == good and meta.read_bytes() == before
            and path.read_bytes() == terminal and inputs(datetime.strptime(target, "%Y%m%d").date()) == info,
            "PREFIX_MOVED_OR_INCOMPLETE")
    for item in out.values():
        item["asof_cutoff_certified"] = True
    doc = dict(schema=SCHEMA, scope=SCOPE, signal=day, target_trade_date=target,
               observed_at=datetime.now(BJT).isoformat(), cutoff=m["cutoff"], published_at=m["published_at"],
               generation_id=ctx.generation, owner_sha256=m["source_manifest_sha256"],
               pair_sha256=inc["paired"]["sha256"], pair=inc["paired"], selector_sha256=formula["selector_sha256"],
               backtest_sha256=formula["backtest_sha256"], pointer_sha256=sha256(before).hexdigest(),
               snapshot_sha256=ctx.snapshot_ref["sha256"], quarantine_sha256=ctx.quarantine_ref["sha256"],
               increment_sha256=sha256(info["increment"]).hexdigest(), source_receipt_sha256=source["sha256"],
               prefixes=out, quarantined_symbols=sorted(bad), failed=failed, historical_PIT=False,
               provider_revision_coverage="CANNOT_CONFIRM", natural_execution=False, RESEARCH_ONLY=True,
               FIT=0, production_allowed=False, buy_gate_updated=False, orders_sent=False,
               source_status=status, source_history=history, numeric_close=ref,
               dispatch_sha256=sha256(terminal).hexdigest(), dispatch_path=str(path))
    publication = immutable(ROOT / ("asof_prefixes-" + target + ".json"), doc)
    anchor = ROOT / "numeric_close" / day / (core["workload_claim_sha256"] + ".prefix.json")
    immutable(anchor, dict(publication, numeric_close=ref, dispatch_sha256=doc["dispatch_sha256"]))
    return publication
