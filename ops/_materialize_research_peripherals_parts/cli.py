"""ops.materialize_research_peripherals: cli (review candidate, not deployment)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
import re
import subprocess
import sys
from time import monotonic

from infrastructure.owned_io import LockAcquireTimeout, SafeRoot

from ._namespace import read_global as _v4_global
from .finance_payload import has_retryable_finance_gap

# Public-feed discovery has its own 7.5-second deadline. Keep additional
# time available for validated URL resolution, translation and publication.
OWNER_REFRESH_TIMEOUT_SECONDS = 60


def __detect_named_entities_body(_v4_scope, /, text):
    normalized = _v4_global(_v4_scope, '_clean_markup')(text)
    seen: list[str] = []
    suffix_pattern = r"([\u4e00-\u9fa5A-Za-z]{2,10}(?:科技|电子|通信|股份|精密|光电|新材|材料|药业|能源|集团|证券|电力))"
    known_names = ("英伟达", "康宁", "海力士", "三星", "美光", "联芸科技", "江波龙", "兆易创新", "兴福电子", "华泰电子")
    for name in known_names:
        if name in normalized and name not in seen:
            seen.append(name)
    for match in _v4_global(_v4_scope, 're').finditer(suffix_pattern, normalized):
        name = _v4_global(_v4_scope, '_normalize_entity_name')(match.group(1))
        if _v4_global(_v4_scope, '_is_noise_entity')(name):
            continue
        if name not in seen and name not in {"核心要点", "文字观点"} and "等硬科技" not in name:
            if name.startswith(("在", "及", "和")):
                continue
            seen.append(name)
    return seen[:8]


def __map_ah_relevance_body(_v4_scope, /, title, description, subscription_id):
    haystack = f"{title} {description}".lower()
    mapped: list[str] = []
    for needle, labels in _v4_global(_v4_scope, 'AH_KEYWORDS'):
        if needle in haystack:
            for label in labels:
                if label not in mapped:
                    mapped.append(label)
    if subscription_id in {
        "authority_china_hk",
        "china_hk_stocks",
        "china_tech_ai_semis",
        "hk_ipo_new_economy",
    } and "A/H股票复核" not in mapped:
        mapped.append("A/H股票复核")
    return mapped[:8]


def _dedupe_and_rank_body(_v4_scope, /, rows, max_items, *, fetched_at, lookback_days, rejected_reasons):
    best_by_key: dict[str, dict[str, Any]] = {}
    for source_row in rows:
        row = _v4_global(_v4_scope, 'dict')(source_row)
        reasons = _v4_global(_v4_scope, '_row_admission_reasons')(
            row,
            fetched_at=fetched_at,
            lookback_days=lookback_days,
        )
        if reasons:
            if rejected_reasons is not None:
                rejected_reasons.extend(reasons)
            continue
        if not _v4_global(_v4_scope, '_is_high_signal')(row):
            continue
        key = _v4_global(_v4_scope, 'normalize_key')(_v4_global(_v4_scope, 'str')(row.get("title") or ""))
        if not key:
            continue
        previous = best_by_key.get(key)
        if previous is None or _v4_global(_v4_scope, 'int')(row.get("score") or 0) > _v4_global(_v4_scope, 'int')(previous.get("score") or 0):
            best_by_key[key] = row
    return _v4_global(_v4_scope, 'sorted')(
        best_by_key.values(),
        key=lambda row: (
            _v4_global(_v4_scope, 'int')(row.get("score") or 0),
            _v4_global(_v4_scope, 'str')(row.get("published_at") or row.get("fetched_at") or ""),
            _v4_global(_v4_scope, 'str')(row.get("id") or ""),
        ),
        reverse=True,
    )[: _v4_global(_v4_scope, 'max')(0, max_items)]


def _parse_args_body(_v4_scope, /, argv):
    parser = _v4_global(_v4_scope, 'argparse').ArgumentParser(description=_v4_global(_v4_scope, '__doc__'))
    parser.add_argument("--data-root", type=_v4_global(_v4_scope, 'Path'), required=True)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument(
        "--source",
        choices=("external_finance", "ai_news", "both"),
        default="both",
    )
    parser.add_argument("--ai-url", default=_v4_global(_v4_scope, 'AIHOT_URL'))
    parser.add_argument("--lookback-days", type=_v4_global(_v4_scope, 'int'), default=2)
    parser.add_argument("--limit-per-feed", type=_v4_global(_v4_scope, 'int'), default=10)
    parser.add_argument("--max-items", type=_v4_global(_v4_scope, 'int'), default=36)
    parser.add_argument("--limit", type=_v4_global(_v4_scope, 'int'), default=30)
    parser.add_argument("--timeout", type=_v4_global(_v4_scope, 'int'), default=30)
    parser.add_argument(
        "--translate-existing",
        action="store_true",
        help="Translate current exact-date artifacts without refetching sources.",
    )
    parser.add_argument(
        "--reuse-existing",
        action="store_true",
        help="Use validated exact-date artifacts and fetch only missing sources.",
    )
    parser.add_argument(
        "--owner-refresh",
        action="store_true",
        help="Use the existing publisher with a cross-process scheduled refresh lease.",
    )
    parser.add_argument("--supervise-owner-attempt", metavar="ATTEMPT_ID", help="Supervise a scheduled owner refresh.")
    args = parser.parse_args(_v4_global(_v4_scope, 'list')(argv) if argv is not None else None)
    if args.owner_refresh or args.supervise_owner_attempt:
        if args.source != "both" or not args.reuse_existing or args.translate_existing:
            parser.error("the scheduled owner requires --source both and --reuse-existing")
        if re.fullmatch(r"[0-9]{8}", args.trade_date) is None:
            parser.error("the scheduled owner requires an 8-digit trade date")
    if args.supervise_owner_attempt is not None and (
        args.owner_refresh or re.fullmatch(r"[0-9a-f]{32}", args.supervise_owner_attempt) is None
    ):
        parser.error("the supervisor requires a unique attempt ID and cannot be the publisher")
    return args


def _main_body(_v4_scope, /, argv):
    args = _v4_global(_v4_scope, 'parse_args')(argv)
    if args.supervise_owner_attempt is not None:
        return _supervise_owned_sources(args)
    if not args.owner_refresh:
        return _materialize_args(_v4_scope, args)
    with ExitStack() as stack:
        try:
            stack.enter_context(SafeRoot(args.data_root).kernel_lock(
                "research/peripherals/.scheduled-refresh.lock", timeout=0.0,
            ))
        except LockAcquireTimeout:
            print(_v4_global(_v4_scope, 'json').dumps({
                "status": "PERIPHERAL_OWNER_REFRESH_ALREADY_RUNNING",
                "trade_date": args.trade_date,
                "production_allowed": False,
                "buy_gate_updated": False,
                "orders_sent": False,
            }))
            return 3
        return _materialize_owned_sources(_v4_scope, args)


def _supervise_owned_sources(args):
    command = [
        sys.executable, "-m", "ops.materialize_research_peripherals",
        "--data-root", str(args.data_root), "--trade-date", args.trade_date,
        "--source", "both", "--reuse-existing", "--owner-refresh", "--timeout", str(args.timeout),
    ]
    started = monotonic()
    receipt = {
        "schema_version": "v4.research_peripheral_owner_attempt.v1",
        "trade_date": args.trade_date,
        "attempt_id": args.supervise_owner_attempt,
        "supervisor_pid": os.getpid(),
        "timeout_seconds": OWNER_REFRESH_TIMEOUT_SECONDS,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }
    try:
        completed = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=OWNER_REFRESH_TIMEOUT_SECONDS, check=False, text=True, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        receipt.update(status="TIMEOUT", exit_code=124)
    except OSError as error:
        receipt.update(status="WORKER_START_FAILED", exit_code=1, error_type=type(error).__name__)
    else:
        status = {0: "SUCCEEDED", 2: "PARTIAL", 3: "ALREADY_RUNNING"}.get(completed.returncode, "FAILED")
        receipt.update(status=status, exit_code=completed.returncode)
        try:
            summary = json.loads(completed.stdout)
        except (json.JSONDecodeError, UnicodeError):
            summary = {}
        outputs = _bounded_owner_outputs(summary, args.trade_date)
        if outputs:
            receipt["outputs"] = outputs
    receipt["wall_seconds"] = round(monotonic() - started, 6)
    relative = f"research/peripherals/owner_attempts/{args.trade_date}/{args.supervise_owner_attempt}.json"
    SafeRoot(args.data_root).write_bytes(
        relative, json.dumps(receipt, ensure_ascii=False).encode("utf-8"), require_absent=True,
    )
    return receipt["exit_code"]


def _bounded_owner_outputs(summary, trade_date):
    """Keep only the fixed source receipt descriptors from the child."""
    if not isinstance(summary, dict) or summary.get("trade_date") != trade_date:
        return []
    outputs = summary.get("outputs")
    if not isinstance(outputs, list) or len(outputs) != 2:
        return []
    evidence = []
    for source, output in zip(("external_finance", "ai_news"), outputs, strict=True):
        if not isinstance(output, dict) or output.get("source") != source:
            return []
        status, count = output.get("status"), output.get("item_count")
        if status not in ("READY", "READY_EMPTY", "CANNOT_CONFIRM") or type(count) is not int or count < 0:
            return []
        payload_path = f"research/peripherals/{trade_date}/{source}.json"
        receipt_path = f"receipts/research/peripherals/{trade_date}/{source}.json"
        item = {"source": source, "status": status, "item_count": count}
        if output.get("payload_path") == payload_path and output.get("receipt_path") == receipt_path:
            item.update(payload_path=payload_path, receipt_path=receipt_path)
        elif status == "CANNOT_CONFIRM" and count == 0 and output.get("failure_code") == "PERIPHERAL_SOURCE_REFRESH_FAILED":
            item["failure_code"] = "PERIPHERAL_SOURCE_REFRESH_FAILED"
        else:
            return []
        evidence.append(item)
    return evidence


def _existing_source(scope, args, store, source):
    payload = store.read_exact(args.trade_date, source)
    if not _v4_global(scope, "reuse_existing_payload")(payload):
        return None
    if args.owner_refresh and source == "external_finance" and has_retryable_finance_gap(payload):
        # READY still serves its verified rows. A later owner may recover the
        # skipped feeds; the store retains this snapshot if recovery fails.
        return None
    return {
        "payload": payload,
        "payload_path": f"research/peripherals/{args.trade_date}/{source}.json",
        "receipt_path": f"receipts/research/peripherals/{args.trade_date}/{source}.json",
        "reused": True,
    }


def _fetch_source(scope, args, source):
    if args.translate_existing:
        return _v4_global(scope, "materialize_existing_translations")(
            data_root=args.data_root, trade_date=args.trade_date, source=source, timeout=args.timeout,
        )
    if source == "external_finance":
        return _v4_global(scope, "materialize_external_finance")(
            data_root=args.data_root,
            trade_date=args.trade_date,
            lookback_days=args.lookback_days,
            limit_per_feed=args.limit_per_feed,
            max_items=args.max_items,
            timeout=args.timeout,
        )
    return _v4_global(scope, "materialize_ai_news")(
        data_root=args.data_root,
        trade_date=args.trade_date,
        source_url=args.ai_url,
        timeout=args.timeout,
        limit=args.limit,
    )


def _source_summary(item):
    return {
        "source": item["payload"]["source"],
        "status": item["payload"]["status"],
        "item_count": item["payload"]["item_count"],
        "payload_path": item["payload_path"],
        "receipt_path": item["receipt_path"],
    }


def _emit_source_summary(scope, args, outputs):
    print(_v4_global(scope, "json").dumps({
        "trade_date": args.trade_date,
        "source": args.source,
        "outputs": outputs,
    }, ensure_ascii=False))


def _source_ready(item):
    return (
        item["payload"]["status"] in {"READY", "READY_EMPTY"}
        and "ZH_TRANSLATION_INCOMPLETE" not in item["payload"]["cannot_confirm"]
    )


def _materialize_owned_sources(scope, args):
    def run_source(source):
        try:
            store = _v4_global(scope, "ResearchPeripheralStore")(args.data_root)
            item = _existing_source(scope, args, store, source)
            if item is None:
                item = _fetch_source(scope, args, source)
            return _source_summary(item), _source_ready(item)
        except (OSError, ValueError, _v4_global(scope, "TransportError")) as error:
            return {
                "source": source,
                "status": "CANNOT_CONFIRM",
                "item_count": 0,
                "payload_path": None,
                "receipt_path": None,
                "failure_code": "PERIPHERAL_SOURCE_REFRESH_FAILED",
                "error_type": type(error).__name__,
            }, False

    # Each source uses the original store transaction and can publish while
    # its sibling is still fetching or enriching. Both share the owner lease.
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="research-peripheral-source") as executor:
        results = list(executor.map(run_source, ("external_finance", "ai_news")))
    _emit_source_summary(scope, args, [summary for summary, _ in results])
    return 0 if all(ready for _, ready in results) else 2


def _materialize_args(scope, args):
    sources = ("external_finance", "ai_news") if args.source == "both" else (args.source,)
    outputs = []
    if args.reuse_existing:
        store = _v4_global(scope, "ResearchPeripheralStore")(args.data_root)
        pending = []
        for source in sources:
            item = _existing_source(scope, args, store, source)
            if item is None:
                pending.append(source)
            else:
                outputs.append(item)
        sources = pending
    outputs.extend(_fetch_source(scope, args, source) for source in sources)
    _emit_source_summary(scope, args, [_source_summary(item) for item in outputs])
    return 0 if all(_source_ready(item) for item in outputs) else 2
