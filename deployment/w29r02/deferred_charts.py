"""Attach charts to a committed numeric version, inside original writer governance."""
import json
import os
import re
from pathlib import Path


def require(value, reason):
    if not value:
        raise ValueError(reason)


def publish_core(work, day):
    """Only after the real provider, paired publication and natural claim have passed."""
    from infrastructure.hist_gap import OUT
    from infrastructure.source_history import immutable
    from ops.research_panel_daily_product import checked
    from datetime import datetime
    from zoneinfo import ZoneInfo
    instant = datetime.fromisoformat(work["data_available_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
    require(work["status"] == "SUCCEEDED" and work["provider_invoked"] is True
            and work["source_recomputed"] is True and work["asof_trade_date"] == day
            and work["lane"] == "A" and work["source_status"] in {"PASS", "PASS_WITH_QUARANTINE"}
            and instant.hour < 17 and instant.strftime("%Y%m%d") == day, "CORE_OWNER")
    ref = work["dated_source_receipt"]
    require(Path(ref["path"]) == Path(os.environ["V4_RESEARCH_PANEL_RECEIPT_ROOT"]) / ("a-" + day + ".json"),
            "CORE_SOURCE_PATH")
    receipt = json.loads(checked(ref).read_bytes())
    product = receipt["daily_product"]
    formula = receipt["formula"]
    natural = formula["natural_execution"]
    require(product["data_date"] == receipt["target_date"] == day and receipt["lane"] == "A"
            and product["status"] in ("READY", "PARTIAL_WITH_ROWS")
            and product["source_generation"] == formula["generation_id"]
            and work["source_manifest_sha256"] == natural["candidate_receipt"]["sha256"]
            and work["source_status"] == receipt["source_status"] == formula["source_status"]
            and all(work[k] == natural["dispatch"][k] for k in
                    ("slot", "run_id", "dispatch_claim_sha256", "workload_claim_sha256")), "CORE_UNBOUND")
    root = Path(os.environ["V4_A_SHARE_DAILY_PRODUCT_ROOT"]) / "daily_products/a_share"
    index = json.loads((root / "index.json").read_bytes())
    event = json.loads((root / "events/latest.json").read_bytes())
    manifest = json.loads(checked(product["manifest"]).read_bytes())
    numeric = json.loads(checked(product["artifact"]).read_bytes())
    require(index["latest"] == index["dates"][day] == product["manifest"] == event["manifest"]
            and manifest["artifact"] == product["artifact"] == event["artifact"]
            and numeric["sample_only"] is False and numeric["data_date"] == day == event["data_date"]
            and numeric["source_generation"] == product["source_generation"] == event["source_generation"]
            and numeric["unique_count"] == len(numeric["rows"]) == product["unique_count"]
            and numeric["processed_count"] == len(numeric["row_refs"]) == product["processed_count"]
            and all(r["symbol"] in numeric["row_refs"] for r in numeric["rows"]), "CORE_PRODUCT")
    proof = {k:work[k] for k in ("run_id", "slot", "dispatch_claim_sha256", "workload_claim_sha256",
                                "source_manifest_sha256", "source_status", "dated_source_receipt", "data_available_at")}
    proof.update(schema="v4.daily.numeric_close.v1", data_date=day, manifest=product["manifest"],
                 artifact=product["artifact"], unique_count=product["unique_count"],
                 generation=product["source_generation"], price_pair=formula["paired_publication"],
                 status=product["status"], RESEARCH_ONLY=True, FIT=0, production_allowed=False,
                 orders_sent=False, buy_gate_updated=False)
    require(re.fullmatch("[0-9a-f]{64}", proof["workload_claim_sha256"]), "CORE_CLAIM")
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    require(now.strftime("%Y%m%d") == day and instant <= now and now.hour < 17, "CORE_LATE")
    path = OUT.parent / "numeric_close" / day / (proof["workload_claim_sha256"] + ".json")
    ref = immutable(path, proof)
    require(datetime.fromtimestamp(path.stat().st_mtime, now.tzinfo).strftime("%Y%m%d%H") < day + "17",
            "CORE_LATE_WRITE")
    return ref, product, root


def render(core, root):
    from ops.research_panel_daily_product import materialize_daily_product
    from ops.research_storage_governance import governed_product
    return governed_product(materialize_daily_product, data_root=os.environ["V4_RESEARCH_PANEL_A_DATA_ROOT"],
                            target=int(core["data_date"]), output_root=root, chart_continuation=core)


def attach(context, core):
    from ops import research_panel_daily_product as owner
    from ops.render_original_formula_projection import finalize_owner_charts
    root = context.root
    day = str(context.target)
    prior = (root / "index.json").read_bytes()
    event_raw = (root / "events/latest.json").read_bytes()
    index, event = json.loads(prior), json.loads(event_raw)
    numeric, artifact = core["manifest"], core["artifact"]
    pending = event["original_charts"]
    require(index["latest_date"] == day == event["data_date"] == core["data_date"]
            and index["dates"][day] == index["latest"] == numeric == event["manifest"]
            and index["original_charts"][day] == pending and pending["numeric_manifest"] == numeric
            and core["source_generation"] == context.generation == event["source_generation"]
            and event["input_sha256"] == context.identity["input_sha256"]
            and event["artifact"] == artifact, "CHART_MOVED")
    manifest = json.loads(owner.checked(numeric).read_bytes())
    product = json.loads(owner.checked(artifact).read_bytes())
    version = root / "versions" / day / context.generation / owner.digest(product)
    require(Path(numeric["path"]) == version / "manifest.json" and Path(artifact["path"]) == version / "product.json"
            and manifest["artifact"] == artifact and product["source_generation"] == context.generation
            and product["sample_only"] is False and product["source_config"] == context.config_ref,
            "CHART_PRODUCT")
    if pending["status"] == "OWNER_CHARTS_COMPLETED":
        owner.checked(pending["manifest"])
        owner.checked(pending["receipt"])
        return pending
    require(pending["status"] == "PENDING_AFTER_DISPATCH" and re.fullmatch("[a-f0-9]{64}", pending["runkey"]),
            "CHART_NOT_PENDING")
    parts = root / "checkpoints" / day / pending["runkey"]
    require(parts.resolve(strict=True) == parts, "CHART_CHECKPOINT")
    context.unchanged()
    rendered = finalize_owner_charts(context, parts, product, numeric, artifact, gaps=pending["gaps"])
    require(rendered["numeric_manifest"] == numeric and rendered["status"] == "OWNER_CHARTS_COMPLETED",
            "CHART_INCOMPLETE")
    samples = json.loads(owner.checked(rendered["manifest"]).read_bytes())["samples"]
    owner.checked(rendered["receipt"])
    require(set(samples) == {r["symbol"] for r in product["rows"]}, "CHART_COVERAGE")
    if day in index.get("event_cases", {}):
        cases = json.loads(owner.checked(index["event_cases"][day]).read_bytes())
        require(cases["numeric_manifest"] == numeric, "CHART_CASES")
        for code, ref in list(cases["items"].items()):
            shard = json.loads(owner.checked(ref).read_bytes())
            require(shard["numeric_manifest"] == numeric and shard["symbol"] == code, "CHART_SHARD")
            shard["projection"] = samples[code]["projection"]
            dest = version / "event_cases" / owner.digest(shard) / (code + ".json")
            cases["items"][code] = owner.save(dest, shard, immutable=True)
        dest = version / "event_cases_index" / (owner.digest(cases) + ".json")
        index["event_cases"][day] = owner.save(dest, cases, immutable=True)
    index["original_charts"][day] = event["original_charts"] = rendered
    event["event_id"] = owner.digest({k:v for k,v in event.items() if k != "event_id"})
    context.unchanged()
    require((root / "events/latest.json").read_bytes() == event_raw, "CHART_EVENT_CAS")
    owner._publish_daily_pair(root, index, event, prior, expected_event=event_raw)
    return rendered
