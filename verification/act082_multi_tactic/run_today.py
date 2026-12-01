"""One-shot close-only date-predicate projection through the exact canonical generation."""
from collections import Counter
from datetime import date, datetime, timedelta
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from zoneinfo import ZoneInfo
import ctypes
import json
import os
import sys
import time

import pyarrow as pa
import pyarrow.parquet as physical

from today import LOWER, TARGET, evaluate

OWNER = Path("/Users/lexi/.codex/worktrees/v4-review-qfq-anchor-20261120")
OWNER_PREFIX = "787a36768"
INTERFACE = Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/workspace/数据/data_layer_interface_current/DATA_LAYER_INTERFACE.py")
HISTORICAL = Path("/Users/lexi/Library/Application Support/com.lexi.v35.local/state/workspace/数据/runtime/cache/data_layer_daily_formula_increment_update_v1/native_archive_members/a56c962378a5d3dd86a90186cc830ee6c8fd968557ce6eddeb310d203c5ff3c0")
CLOSE_GENERATION = "e400272a4534a50cc39bb051ea3d699136c1bbb2948f56e197483288f7729f32"
MANIFEST_SHA = "8f98597fcba521af47e540c6323e90f95d8b3045d22305c6e24421d5bbbf338d"
DESCRIPTOR_SHA = "ef9a434745691c6d46328dc7a4c8ac63b2317738155fcd3a568c8ac35bbf8723"
COLUMNS=["trade_date","ts_code","exchange","market_type","name","open","high","low","close","volume","amount",
         "BBI","zge_white_line","zge_yellow_line","J","ma5","ma10","ma20","ma60"]


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def now():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()


def emit(path,obj):
    with path.open("x",encoding="utf-8") as f:
        json.dump(obj,f,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2)
        f.write("\n")


def assert_close_profile(run):
    check=ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
    check.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_void_p]
    check.restype=ctypes.c_int
    def operation(op,path=None):
        return check(os.getpid(),op.encode(),1,ctypes.cast(ctypes.c_char_p(str(path).encode()),ctypes.c_void_p)) if path else check(os.getpid(),op.encode(),0,None)
    tests={
        "historical_raw_market_read_denied":operation("file-read-data",HISTORICAL/"000001.SZ.day")==1,
        "historical_x_read_denied":operation("file-read-data",run/"STAGE_A_FEATURES.zip")==1,
        "historical_y_read_denied":operation("file-read-data",run/"B_AGGREGATE_CHECKPOINT.npz")==1,
        "network_denied":operation("network-outbound")==1,
    }
    if not all(tests.values()):
        raise PermissionError("close only sandbox did not isolate historical lane")
    return tests


def owner_meta():
    spec=spec_from_file_location("act082_verified_owner_iface",INTERFACE)
    iface=module_from_spec(spec)
    spec.loader.exec_module(iface)
    m=iface.get_panel_meta(include_dates=False)
    a=Path(m["path"])
    receipt=Path(m["manifest_path"])
    q=json.loads(receipt.read_bytes())
    av=m["market_basis"]["A"]
    if not (m["generation_id"]==CLOSE_GENERATION==q["generation_id"] and int(q["asof_date"])==TARGET==int(av["asof_date"])
            and digest(receipt)==MANIFEST_SHA and a.stat().st_size==6992314
            and digest(a)==DESCRIPTOR_SHA==q["candidate_sha256"]["selector"]
            and a==Path(q["candidates"]["selector"]) and set(COLUMNS)<=set(m["column_names"])
            and (av["price_basis"],av["volume_basis"],av["amount_basis"])==("QFQ_ASOF","QFQ_EVENT_VOLUME","RAW_TURNOVER")):
        raise ValueError("current canonical close generation, date, or field basis mismatch")
    return a,receipt,av


def bound_literal(field,ymd):
    t=field.type
    if pa.types.is_dictionary(t):
        t=t.value_type
    if pa.types.is_integer(t):
        return ymd
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return str(ymd)
    raise TypeError("unsupported physical date type for mandatory date predicate")


def close_read(anchor,cols,qfrom,qto,symbols=None):
    from ops.research_panel_logical import _keys
    requested,needed=anchor._columns(cols,None)
    latest,seen,stats=[],set(),Counter()
    excluded=set(anchor.value.get("excluded_symbols",[]))
    for i in reversed(range(len(anchor.blocks))):
        block=anchor.blocks[i]
        code_scope=block.get("symbols")
        if symbols is not None and code_scope is not None and not symbols.intersection(code_scope):
            stats["pruned_symbol_blocks"]+=1
            continue
        anchor._check(block)
        with anchor._file(i) as f:
            schema=f.schema_arrow
            if not {"trade_date","ts_code"}<=set(schema.names):
                raise ValueError("canonical component absent key columns")
            lo,hi=(bound_literal(schema.field("trade_date"),v) for v in (qfrom,qto))
            idx=schema.get_field_index("trade_date")
            groups=f.metadata.num_row_groups
            must_read=False
            for j in range(groups):
                s=f.metadata.row_group(j).column(idx).statistics
                stats["inspected_group_footers"]+=1
                if s is None or not s.has_min_max:
                    stats["date_stats_missing_groups"]+=1
                    must_read=True
                elif s.max<lo or s.min>hi:
                    stats["pruned_nonoverlap_groups"]+=1
                else:
                    stats["date_predicate_eligible_groups"]+=1
                    stats["mixed_date_bound_groups"]+=not (s.min>=lo and s.max<=hi)
                    must_read=True
            if not must_read:
                continue
            filters=[("trade_date",">=",lo),("trade_date","<=",hi)]
            if symbols is not None:
                eligible=sorted(symbols if code_scope is None else symbols.intersection(code_scope))
                filters.append(("ts_code","in",eligible))
            selected=[n for n in needed if n in schema.names]
            # This filter reaches the native dataset scanner and Parquet
            # predicate pushdown. Mixed physical rowgroups can still decode
            # pages internally. No out-of-window row reaches the market table.
            table=physical.read_table(block["path"],columns=selected,filters=filters,
                                      use_threads=False,pre_buffer=False)
            stats["price_or_identity_projected_blocks"]+=1
        dates=[int(v) for v in table["trade_date"].to_pylist()]
        if any(not qfrom<=x<=qto for x in dates):
            raise ValueError("date-predicate returned out-of-window rows")
        stats["rows_from_storage_projection"]+=len(table)
        table=anchor._scope(anchor._align(table,needed),block)
        keys=_keys(table)
        if len(keys)!=len(set(keys)):
            raise ValueError("duplicate key under canonical overlay block")
        keep=[k not in seen and k[0] not in excluded for k in keys]
        seen.update(keys)
        if any(keep):
            scoped=table.filter(pa.array(keep,type=pa.bool_()))
            latest.append(anchor._project(scoped).select(requested))
        if stats["price_or_identity_projected_blocks"]%1000==0:
            print(f"current close date projection {stats['price_or_identity_projected_blocks']} blocks",flush=True)
    if not latest:
        raise ValueError("current date-predicate canonical projection empty")
    table=pa.concat_tables(list(reversed(latest)))
    stats["rows_after_owner_overlay"]=len(table)
    return table,dict(stats)


def calendar():
    from contracts.trading_calendar import CALENDAR_PATH, TradingDayState, load_market_calendar, direct_market_state
    c=load_market_calendar()
    start,finish=date.fromisoformat(str(LOWER)),date.fromisoformat(str(TARGET))
    dates=[]
    while start<=finish:
        if direct_market_state(start,c.markets["a_share"]) in (TradingDayState.FULL_TRADING_DAY,TradingDayState.HALF_TRADING_DAY_AM):
            dates.append(int(start.strftime("%Y%m%d")))
        start+=timedelta(days=1)
    if len(dates)!=120:
        raise ValueError("frozen close calendar resolution failed")
    return dates, digest(CALENDAR_PATH)


def main(run):
    tic=time.monotonic()
    sys.path.insert(0,str(OWNER))
    from ops.research_panel_logical import LogicalFile
    freezes=json.loads((run/"CLOSE_IMPLEMENTATION_FREEZE.json").read_bytes())
    home=Path(__file__).resolve().parent
    if not all(digest(home/n)==d for n,d in freezes["source_sha256"].items()):
        raise ValueError("frozen today implementation changed")
    probes=assert_close_profile(run)
    a,m,basis=owner_meta()
    sessions,cal_sha=calendar()
    anchor=LogicalFile(a)
    start_time=now()
    emit(run/"CLOSE_ONE_ATTEMPT.json",dict(started=start_time,generation=CLOSE_GENERATION,lower_date=LOWER,asof=TARGET))
    ids,id_stats=close_read(anchor,["ts_code","trade_date","exchange","market_type"],TARGET,TARGET)
    ident=ids.to_pandas()
    ident=ident[ident.exchange.isin(["SH","SZ"])&(ident.market_type=="A_SHARE")]
    symbols=set(ident.ts_code)
    if len(symbols)!=5221 or ident.exchange.value_counts().to_dict()!={"SH":2317,"SZ":2904}:
        raise ValueError("canonical exact 2026-11-30 SH/SZ identity counts changed")
    print(f"current close verified {len(symbols)} symbols; opening last 120-session predicate",flush=True)
    table,priced=close_read(anchor,COLUMNS,LOWER,TARGET,symbols)
    a2,m2,latest=owner_meta()
    if (a,m,basis)!=(a2,m2,latest):
        raise ValueError("current canonical close generation changed during projection")
    f=table.to_pandas()
    f=f[f.exchange.isin(["SH","SZ"])&(f.market_type=="A_SHARE")]
    result=evaluate(f,sessions,provenance={
        "reader_owner_commit":freezes["owner_git_commit"],"generation_id":CLOSE_GENERATION,"manifest_sha256":MANIFEST_SHA,
        "selector_anchor_sha256":DESCRIPTOR_SHA,"owner_interface_sha256":digest(INTERFACE),
        "calendar_sha256":cal_sha,"owner_before_after_pins_match":True,"basis":basis,
        "storage_projection":"PyArrow reads named fields with inclusive date-key predicate before returning scoped rows; owner align/scope/newest-overlay logic reused, no durable panel",
        "physical_outside_window_bytes":"CANNOT_CONFIRM_MIXED_ROWGROUP_PAGE_DECODING",
        "out_of_window_market_rows_returned":0,"identity_projection":id_stats,"price_projection":priced})
    res=getrusage(RUSAGE_SELF)
    result["execution"]={"began":start_time,"finish_before_artifact":now(),"wall_seconds":time.monotonic()-tic,
                         "cpu_seconds":res.ru_utime+res.ru_stime,"peak_rss_bytes":res.ru_maxrss,
                         "python":sys.executable,"sandbox_probes":probes,"outcome_calculations":0,
                         "temporary_market_copy_files":0}
    emit(run/"ACT082_TODAY_20261130_SCAN.json",result)
    print(json.dumps({k:result[k] for k in ("status","admitted_symbols","scope_rows","BASE_50M_classification",
                                          "qualified_unique_symbols","top5_slots","top5_union_symbols","market_breadth")}),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
