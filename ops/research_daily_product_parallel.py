"""D29's bounded process scheduling inside the original daily-product owner.

Only missing stock checkpoints are filled. The existing parent materializer
alone publishes the product, charts, completion event and downstream receipts.
"""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from contextlib import ExitStack
from itertools import batched
import json
import multiprocessing
import os
from pathlib import Path
import re
import subprocess
import time

from ops import research_panel_daily_product as product

GIB = 1024 ** 3
MONITOR_INTERVAL_SECONDS = 1.0
_CONTEXT = None
_PARTS = None
_CHARTS = False


def bound_main_sources():
    from ops import research_storage_compaction

    ref = dict(path=os.environ['V4_RELEASE_MANIFEST_PATH'], sha256=os.environ['V4_RELEASE_MANIFEST_SHA256'])
    manifest = json.loads(product.checked(ref).read_text())
    app = Path(manifest['app_root']).resolve()
    paths = [Path(product.__file__).resolve(), Path(__file__).resolve(),
             Path(product.history_checkpoint.__file__).resolve(), Path(research_storage_compaction.__file__).resolve()]
    inventory = {r['path']: r['sha256'] for r in manifest['application_inventory']['entries'] if r.get('kind', 'file') == 'file'}
    for path in paths:
        if app != path.parents[1] or inventory.get(str(path.relative_to(app))) != product.sha(path):
            raise ValueError('DAILY_PARALLEL_MAIN_SOURCE_BINDING:' + str(path))
    return dict(manifest=ref, code=[product.reference(path) for path in paths])


def memory_state():
    pids = [os.getpid()] + [p.pid for p in multiprocessing.active_children() if p.pid]
    rss = subprocess.run(['ps', '-o', 'rss=', '-p', ','.join(map(str, pids))], capture_output=True, text=True, check=True).stdout
    pressure = subprocess.run(['memory_pressure'], capture_output=True, text=True, check=True).stdout
    match = re.search(r'System-wide memory free percentage:\s*(\d+)%', pressure)
    if not match:
        raise ValueError('DAILY_PARALLEL_MEMORY_PRESSURE_UNAVAILABLE')
    total = int(subprocess.run(['sysctl', '-n', 'hw.memsize'], capture_output=True, text=True, check=True).stdout)
    return dict(cpu_cores=os.cpu_count() or 1, physical_memory_bytes=total,
        cumulative_rss_bytes=sum(int(x.strip()) for x in rss.splitlines() if x.strip()) * 1024,
        memory_pressure_free_percent=int(match[1]), available_bytes=total * int(match[1]) // 100)


def resource_plan(observed, missing):
    # D04/D05:18cores/128GiB,19GiB parent,38-49GiB aggregate peak.
    # Keep4GiB per worker; allow up to80GiB on this machine, bounded by
    # actual free memory and the24GiB reserve. Pressure still drains jobs.
    total = observed['physical_memory_bytes']
    guard = min(80 * GIB, total * 5 // 8)
    reserve = min(24 * GIB, total * 3 // 16)
    worker_budget = max(0, min(guard, observed['available_bytes'] - reserve) - observed['cumulative_rss_bytes'])
    workers = max(1, min(14, max(1, observed['cpu_cores'] - 4), worker_budget // (4 * GIB), missing))
    return dict(workers=workers, max_pending=min(workers * 2, 28), memory_guard_bytes=guard,
                reserve_available_bytes=reserve, estimated_worker_bytes=4 * GIB, observed=observed)


def checkpoint_parts(context, selected):
    runkey = product.digest(dict(identity=context.identity, config=context.config_ref, symbols=selected, history_dates=[]))
    return context.root / 'checkpoints' / str(context.target) / runkey


def initialize(data_root, target, output_root, parts, identity, config_ref, scope, sources, cache_lock, charts,
               calendar_seed=None, timing_enabled=False):
    global _CONTEXT, _PARTS, _CHARTS
    if bound_main_sources() != sources:
        raise ValueError('DAILY_PARALLEL_WORKER_SOURCE_DRIFT')
    _CONTEXT = product.SourceContext(data_root, target, calendar_seed=calendar_seed, timing_enabled=timing_enabled)
    _CONTEXT.root = Path(output_root)
    _CONTEXT._event_case_cache_lock = cache_lock
    if (_CONTEXT.identity != identity or _CONTEXT.config_ref != config_ref or sorted(_CONTEXT.scope) != scope
            or checkpoint_parts(_CONTEXT, scope) != Path(parts)):
        raise ValueError('DAILY_PARALLEL_WORKER_NAMESPACE_CONFLICT')
    _PARTS, _CHARTS = Path(parts), charts


def retained_same_day_formula(context,symbol,bars):
    """Reuse original owner retention only for an identical full same-day prefix."""
    import gzip
    if not hasattr(context,'_same_day_retained_source'):
        context._same_day_retained_source=None
        path=context.root/'index.json'
        if path.exists():
            index=json.loads(path.read_bytes());day=str(context.target);manifest_ref=index.get('dates',{}).get(day)
            charts_ref=index.get('original_charts',{}).get(day,{}).get('manifest')
            if manifest_ref and charts_ref:
                manifest=json.loads(product.checked(manifest_ref).read_bytes());old=json.loads(product.checked(manifest['artifact']).read_bytes());charts=json.loads(product.checked(charts_ref).read_bytes())
                samples=charts.get('samples',{})
                if (samples and old['source_config']==context.config_ref and old['source_identity']['basis']==context.identity['basis'] and old['data_date']==day):
                    roots={str(Path(item['source_cache']['path']).parent)for item in samples.values()}
                    if len(roots)==1:
                        directory=Path(next(iter(roots)))
                        if directory.name=='original_retained' and directory.is_relative_to(context.root/'checkpoints'/day) and not directory.is_symlink():context._same_day_retained_source=(directory,old,samples,manifest_ref)
    source=context._same_day_retained_source
    if source is None:return None
    directory,old,samples,manifest_ref=source
    if symbol not in old['row_refs']:return None
    prior_row=json.loads(product.checked(old['row_refs'][symbol]).read_bytes())
    path=directory/(symbol+'.json.gz')
    if path.is_symlink() or not path.is_file():return None
    reference=product.reference(path)
    if symbol in samples and reference!={key:samples[symbol]['source_cache'][key]for key in ('path','sha256')}:raise ValueError('DAILY_RETAINED_FORMULA_SOURCE_DRIFT')
    from ops.research_panel_chart_blocks import retained as load_retained
    retained=load_retained(reference,lambda r:product.checked(r).read_bytes())
    if (retained.get('symbol')!=symbol or retained.get('data_date')!=str(context.target) or
            retained.get('identity')!=old['source_identity'] or retained.get('config')!=context.config_ref or
            retained.get('calendar')!=context.calendars[symbol[-2:]] or retained.get('bars_sha256')!=product.digest(bars) or
            retained.get('bar_dates')!=[bar['trade_date']for bar in bars]):return None
    result=retained['formula_result']
    if (result.get('formula_sha256')!=context.config['formula']['sha256'] or result.get('mode')!='prefix' or result.get('field_count')!=51 or result.get('drawing_count')!=22 or [row['trade_date']for row in result['rows']]!=retained['bar_dates']):raise ValueError('DAILY_RETAINED_FORMULA_SHAPE_DRIFT')
    return result,dict(source=reference,source_numeric_manifest=manifest_ref,original_identity=old['source_identity'],current_identity=context.identity,full_prefix_sha256=retained['bars_sha256'],calendar_sha256=product.digest(retained['calendar']),rules_config=context.config_ref,prior_row=old['row_refs'][symbol],prior_groups=prior_row['groups'],formula_engine_compute_calls=0)


def checkpoint(symbol, *, persist_history=True, stock_read_shard=()):
    """Use the same history inputs for the row; independent close may skip the history write."""
    context = _CONTEXT
    path = _PARTS / (symbol + '.json')
    if symbol not in context.scope:
        raise ValueError('DAILY_PARALLEL_SYMBOL_OUTSIDE_SCOPE')
    if path.is_file():
        row = json.loads(path.read_text())
        if row.get('symbol') != symbol or row.get('data_date') != str(context.target):
            raise ValueError('DAILY_PARALLEL_EXISTING_CHECKPOINT_IDENTITY')
        return dict(symbol=symbol, ref=product.reference(path), chart_gaps={})
    if stock_read_shard:
        context.prefetch_stock_frames(stock_read_shard)
    gaps = {}
    def capture(code, bars, result):
        try:
            from ops.render_original_formula_projection import retain_owner_result
            retain_owner_result(context, _PARTS, code, bars, result)
        except Exception as error:
            from ops.research_daily_capacity import propagate_capacity_error
            propagate_capacity_error(error)
            gaps[code] = 'RETAINED_RESULT_UNAVAILABLE:' + str(error)
    engine=context.engine();original_compute=engine.compute;reuse=None
    def reuse_compute(bars,mode):
        nonlocal reuse
        reused=retained_same_day_formula(context,symbol,bars)if mode=='prefix'else None
        if reused is None:return original_compute(bars,mode)
        result,reuse=reused
        return result
    engine.compute=reuse_compute
    try:
        checkpoint_input = {}
        row, cache, cachepath = product.compute_stock(context, symbol, history_dates=(), checkpoint_input=checkpoint_input,
            **({'chart_capture': capture} if _CHARTS else {}))
        if reuse and row['groups']!=reuse['prior_groups']:raise ValueError('DAILY_UNCHANGED_PREFIX_GROUP_PARITY_FAILED')
        if reuse:row['same_day_formula_reuse']=reuse
        context.unchanged()
        if persist_history:
            product.save_history_checkpoint(cachepath, cache, checkpoint_input)
    except (ValueError, KeyError, TypeError, OSError) as error:
        from ops.research_daily_capacity import propagate_capacity_error
        propagate_capacity_error(error)
        if isinstance(error, product.history_checkpoint.HistoryCheckpointError) or str(error).startswith('DAILY_SOURCE_PIN_DRIFT'):
            raise
        row = dict(symbol=symbol, display_name=None, data_date=str(context.target), groups='',
            pending_groups='|'.join(product.GROUPS), latest_new_anchor='', reasons='SOURCE_ISOLATED:' + str(error),
            risk_clear='UNKNOWN', evaluation={'groups': {g: {'status': 'UNKNOWN', 'reasons': ['SOURCE_ISOLATED:' + str(error)]} for g in product.GROUPS}},
            statistics=None, historical_coverage={'known_full_history': False, 'evaluated_count': 0, 'missing': ['SOURCE_ISOLATED']},
            qualification={'status': 'UNKNOWN', 'reason': str(error)})
    finally:engine.compute=original_compute
    context.unchanged()
    row.update(product.FLAGS)
    ref=product.save_daily_stock_checkpoint(_PARTS,path,row,generation=context.generation,
        input_sha256=context.identity['input_sha256'],compress_row=True)
    return dict(symbol=symbol, ref=ref, chart_gaps=gaps)


def timed_checkpoint(symbol, submitted_ns=None, *, history_root=None, stock_read_shard=()):
    """Run the ordinary checkpoint path and return opt-in timing outside the stock row."""
    context = _CONTEXT
    before = context.timing_snapshot
    started_wall = time.perf_counter()
    started_cpu = time.process_time()
    started_ns = time.time_ns()
    if history_root is None:
        result = (checkpoint(symbol, stock_read_shard=stock_read_shard)
                  if stock_read_shard else checkpoint(symbol))
    else:
        result = checkpoint_independent_close(symbol, history_root=history_root)
    ended_cpu = time.process_time()
    ended_wall = time.perf_counter()
    after = context.timing_snapshot
    timing = dict(worker_pid=os.getpid(), task_wall_seconds=ended_wall-started_wall,
        task_cpu_seconds=ended_cpu-started_cpu, data_read_seconds=after['read_seconds']-before['read_seconds'],
        event_cache_lock_wait_seconds=after['event_cache_lock_wait_seconds']-before['event_cache_lock_wait_seconds'],
        event_cache_lock_hold_seconds=after['event_cache_lock_hold_seconds']-before['event_cache_lock_hold_seconds'],
        context_init_seconds=getattr(context,'_context_init_seconds',None),
        calendar_init_seconds=getattr(context,'_calendar_init_seconds',None),
        calendar_source_scan_seconds=getattr(context,'_calendar_source_scan_seconds',None),
        shared_calendar_seed_used=bool(getattr(context,'_shared_calendar_seed_used',False)))
    if submitted_ns is not None:
        # Same-host wall clock includes process queueing and dispatch. It is not a monotonic cross-process clock.
        timing['submission_to_start_wall_seconds']=(started_ns-int(submitted_ns))/1_000_000_000
    return {**result,'timing':timing}


def checkpoint_independent_close(symbol, *, history_root):
    """Use the bound original history as a read-only seed for a detached close row."""
    context = _CONTEXT
    output = Path(context.root).resolve()
    seed = Path(history_root)
    if (not seed.is_absolute() or seed.resolve() != seed or not (seed / 'history').is_dir()
            or (seed / 'history').is_symlink() or output.is_relative_to(seed)
            or seed.is_relative_to(output) or not _PARTS.resolve().is_relative_to(output)
            or (output / 'history').exists() or (output / 'history').is_symlink()):
        raise ValueError('DAILY_INDEPENDENT_CLOSE_HISTORY_NAMESPACE_CONFLICT')
    marker = object()
    old_seed = getattr(context, 'history_checkpoint_seed_root', marker)
    context.history_checkpoint_seed_root = seed
    try:
        return checkpoint(symbol, persist_history=False)
    finally:
        if old_seed is marker:
            del context.history_checkpoint_seed_root
        else:
            context.history_checkpoint_seed_root = old_seed


def run_pending(context, parts, selected, pending, *, original_charts, resources, sources):
    """One bounded wave scheduler; existing jobs drain on failure or pressure."""
    ctx = multiprocessing.get_context('spawn')
    lock = ctx.Lock()
    calendar_seed = context.export_calendar_seed() if hasattr(context,'export_calendar_seed') else None
    timing_enabled = os.environ.get('V4_DAILY_PRODUCT_TIMING') == '1'
    complete = sum((parts / (symbol + '.json')).is_file() for symbol in selected)
    state = dict(status='RUNNING', completed=complete, total=len(selected), generation=context.generation,
        target_date=context.target, source_binding=sources, resource_plan=resources, history_dates=[], **product.FLAGS)
    if calendar_seed is not None:
        state['calendar_seed'] = dict(sha256=calendar_seed['sha256'], exchanges={key:len(value) for key,value in calendar_seed['payload']['calendars'].items()})
    if timing_enabled:state['timing_enabled']=True
    record = parts / ('parallel_run_' + str(os.getpid()) + '_' + str(time.time_ns()) + '.json')
    product.save(record, state)
    started = time.perf_counter()
    next_observation = next_progress = started
    last_symbol = None
    failure = None
    gaps = {}
    timing_samples = []
    peak = resources['observed']['cumulative_rss_bytes']
    # Affinitize each read shard so adjacent stock futures share worker-local
    # frames without serializing data through the parent. The regular one-stock
    # executor seam still precharges and reconciles every write separately.
    workers = resources['workers']
    shard_size = max(1, min(product.STOCK_READ_SHARD_SYMBOLS, resources['max_pending'] // workers,
                            len(pending) // workers))
    iterator = iter(batched(pending, shard_size))
    with ExitStack() as stack:
        pools = [stack.enter_context(ProcessPoolExecutor(max_workers=1, mp_context=ctx, initializer=initialize,
                 initargs=(str(context.data_root), context.target, str(context.root), str(parts), context.identity,
                           context.config_ref, selected, sources, lock, original_charts, calendar_seed, timing_enabled)))
                 for _ in range(workers)]
        inflight = {}
        undispatched = [deque() for _ in pools]
        def submit_next(slot):
            if failure is not None:
                return
            pending_slot = undispatched[slot]
            if not pending_slot:
                symbols = next(iterator, ())
                pending_slot.extend((symbol, symbols if index == 0 else ()) for index, symbol in enumerate(symbols))
            if not pending_slot:
                return
            symbol, shard = pending_slot.popleft()
            options = dict(stock_read_shard=shard) if len(shard) > 1 else {}
            if timing_enabled:
                submitted_ns=time.time_ns()
                future=pools[slot].submit(timed_checkpoint,symbol,submitted_ns,**options)
            else:future=pools[slot].submit(checkpoint,symbol,**options)
            inflight[future] = slot, symbol
        for slot in range(len(pools)):
            for _ in range(shard_size):
                submit_next(slot)
        while inflight:
            timeout = max(0., next_observation - time.perf_counter()) if failure is None else None
            done, _ = wait(inflight, timeout=timeout, return_when=FIRST_COMPLETED)
            if failure is None and time.perf_counter() >= next_observation:
                try:
                    observed = memory_state()
                    peak = max(peak, observed['cumulative_rss_bytes'])
                    if peak > resources['memory_guard_bytes'] or observed['available_bytes'] < resources['reserve_available_bytes']:
                        failure = MemoryError('DAILY_PARALLEL_RESOURCE_GUARD_DRAINED')
                except Exception as error:
                    from ops.research_daily_capacity import propagate_capacity_error
                    propagate_capacity_error(error)
                    failure = error
                next_observation = time.perf_counter() + MONITOR_INTERVAL_SECONDS
            available = []
            for future in done:
                slot, symbol = inflight.pop(future)
                available.append(slot)
                try:
                    result = future.result()
                    if result['symbol'] != symbol:
                        raise ValueError('DAILY_PARALLEL_WORKER_SYMBOL_CONFLICT')
                    product.checked(result['ref'])
                    if timing_enabled and isinstance(result.get('timing'),dict):timing_samples.append(result['timing'])
                    complete += 1
                    gaps.update(result['chart_gaps'])
                except Exception as error:
                    from ops.research_daily_capacity import propagate_capacity_error
                    propagate_capacity_error(error)
                    failure = failure or error
                last_symbol = symbol
            now = time.perf_counter()
            if (done and (now >= next_progress or not inflight)
                    or (failure is not None and not state.get('stop_new_submissions'))):
                state.update(completed=complete, last_symbol=last_symbol, wall_seconds=now - started,
                             peak_cumulative_rss_bytes=peak, stop_new_submissions=failure is not None)
                product.save(record, state)
                product.save(parts / 'progress.json', dict(completed=complete, total=len(selected), target_date=context.target,
                    generation=context.generation, workers=resources['workers'], **product.FLAGS))
                next_progress = now + MONITOR_INTERVAL_SECONDS
            for slot in available:
                submit_next(slot)
    state.update(status='FAILED_DRAINED' if failure else 'CHECKPOINTS_FILLED', wall_seconds=time.perf_counter() - started)
    if timing_enabled:state['timing_summary']=summarize_timing(timing_samples)
    if failure:
        state.update(error_type=type(failure).__name__, error=str(failure))
    product.save(record, state)
    if failure:
        raise failure
    context.unchanged()
    return dict(chart_gaps=gaps, record=product.reference(record))


def summarize_timing(samples):
    fields=('task_wall_seconds','task_cpu_seconds','data_read_seconds','submission_to_start_wall_seconds',
            'event_cache_lock_wait_seconds','event_cache_lock_hold_seconds')
    summary=dict(sample_count=len(samples),workers={})
    by_worker=summary['workers']
    for sample in samples:
        pid=str(sample['worker_pid'])
        worker=by_worker.setdefault(pid,dict(context_init_seconds=sample.get('context_init_seconds'),
            calendar_init_seconds=sample.get('calendar_init_seconds'),
            calendar_source_scan_seconds=sample.get('calendar_source_scan_seconds'),
            shared_calendar_seed_used=sample.get('shared_calendar_seed_used')))
        worker.setdefault('task_count',0);worker['task_count']+=1
    for field in fields:
        values=sorted(float(sample[field]) for sample in samples if sample.get(field) is not None)
        if not values:continue
        p50=values[(len(values)-1)//2]
        p95=values[max(0,(95*len(values)+99)//100-1)]
        summary[field]=dict(total_seconds=sum(values),mean_seconds=sum(values)/len(values),
            p50_seconds=p50,p95_seconds=p95,max_seconds=values[-1],sample_count=len(values))
    return summary


def prefill_missing(context, parts, selected, *, original_charts):
    sources = bound_main_sources()
    if selected != sorted(set(context.scope)) or parts != checkpoint_parts(context, selected):
        raise ValueError('DAILY_PARALLEL_PARENT_NAMESPACE_CONFLICT')
    pending = []
    for symbol in selected:
        path = parts / (symbol + '.json')
        if path.is_file():
            row = json.loads(path.read_text())
            if row.get('symbol') != symbol or row.get('data_date') != str(context.target):
                raise ValueError('DAILY_PARALLEL_CHECKPOINT_CUT_IDENTITY')
        else:
            pending.append(symbol)
    if len(pending) < 2:
        return dict(chart_gaps={})
    resources = resource_plan(memory_state(), len(pending))
    if (resources['observed']['cumulative_rss_bytes'] > resources['memory_guard_bytes']
            or resources['observed']['available_bytes'] < resources['reserve_available_bytes']):
        raise MemoryError('DAILY_PARALLEL_INITIAL_RESOURCE_GUARD')
    if resources['workers'] < 2:
        return dict(chart_gaps={})
    return run_pending(context, parts, selected, pending, original_charts=original_charts, resources=resources, sources=sources)
