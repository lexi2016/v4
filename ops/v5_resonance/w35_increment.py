"""Project candidate-only V4 publications, then run the frozen validator on new quotes."""
import asyncio
import sys
import fcntl
from contextlib import ExitStack
from datetime import timedelta,datetime
import hashlib
import json
from pathlib import Path
from global_resonance import stamp, require, BJT
from w35_capture import sig

def collect(root, cut, codes):
    start=cut.replace(hour=14,minute=0)-timedelta(days=1)
    require(cut.isoformat()=="2026-12-18T08:25:00+08:00","window")
    by_num={c[:6]:c for c in codes}
    out,checks={},[]
    for d in (start.date(),cut.date()):
        for p in sorted((root/d.strftime("%Y%m%d")).glob("[0-9][0-9][0-9][0-9].json.publication.json")):
            slot=datetime.strptime(f"{d} {p.name[:4]}","%Y-%m-%d %H%M").replace(tzinfo=BJT)
            if not start<=slot<=cut:
                continue
            meta=json.loads(p.read_bytes())
            seen=stamp(meta["available_at"])
            if seen>cut:
                continue
            raw=p.with_name(p.name.removesuffix(".publication.json"))
            require(meta["artifact_ref"].endswith("/"+raw.parent.name+"/"+raw.name)
                    and meta["artifact_sha256"]==sig(raw),"hourly publication drift")
            events=json.loads(raw.read_bytes())["stock_research_timeline"]
            checks.append([d.isoformat(),p.name[:4],seen.isoformat(),meta["artifact_sha256"]])
            for e in events:
                code=by_num.get(str(e["stock_code"]).split(".")[0].zfill(6))
                if not code or e["source_type"]!="zsxq" or e.get("is_direct_stock_mention") is not True:
                    continue
                if not e.get("source_published_at") or not e.get("first_seen_at"):
                    continue
                pub=stamp(e["source_published_at"])
                first=stamp(e["first_seen_at"])
                if not start<=pub<=first<=seen<=cut:
                    continue
                txt=(e.get("evidence_sentence") or "").strip()
                if not txt:
                    continue
                key=(code,hashlib.sha256(txt.encode()).hexdigest())
                item=dict(ts_code=code,raw_text=txt,published_at=pub.isoformat(),first_available_at=first.isoformat(),
                          ingested_at=seen.isoformat(),source=e["url"],text_sha256=key[1],source_channel="ZSXQ",
                          item_id="inc_"+code+"_"+key[1][:12],entity_name=codes[code],code6=code[:6])
                if key not in out or item["first_available_at"]<out[key]["first_available_at"]:
                    out[key]=item
    return list(out.values()),checks

def validate(p, item, result, cut):
    """Independent validation of cache hits too. No durable truth writes."""
    quote=result["verbatim_quote"]
    pos=item["raw_text"].find(quote)
    obj={k:result[k] for k in ("fact_status_enum","verbatim_quote","remaining_condition_quote")}
    obj.update(char_start=pos,char_end=pos+len(quote))
    verdict=p.ghl.validate_hard_locks(item["raw_text"],json.dumps(obj,ensure_ascii=False))
    stage={"FULFILLED_NO_PENDING_CONDITION":"SIGNED_OR_WON",
           "PARTIAL_FULFILLMENT_WITH_PENDING_CONDITION":"PARTIALLY_DELIVERED",
           "PENDING_CONDITION_ONLY":"PLANNED_OR_FORECAST"}.get(obj["fact_status_enum"],"UNVERIFIED")
    rec=dict(evidence_id=item["item_id"],market="A_SHARE",stock_code=item["ts_code"],
             entity_role="TARGET_COMPANY",revision_chain={},review_status="RULE_VERIFIED",
             quote_verbatim=quote,fulfillment_stage=stage,source_type="zsxq",published_at=item["published_at"],
             first_available_at=item["first_available_at"])
    v=p.fw17.v221
    hard=bool(verdict["accepted"] and pos>=0 and result["hardlock_v2_pass"])
    pit=bool(hard and v.check_causal_timestamps(rec)[0] and
             rec["evidence_id"] in v.compute_pit_visible_ids([rec],cut.isoformat()))
    return dict(hardlock_v2=hard,v221=pit,source_sha=item["text_sha256"],quote=quote,
                stock=item["ts_code"],pub=item["published_at"],first=item["first_available_at"],
                available=item["ingested_at"],status=obj["fact_status_enum"],url=item["source"])

async def infer(p, items, cut):
    from omlx.engine.vlm import VLMBatchedEngine
    from omlx.engine_core import get_mlx_executor
    from omlx.model_settings import ModelSettings
    from omlx.scheduler import SchedulerConfig
    with ExitStack() as stack:
        for lock in p.LOCK_PATHS:
            h=stack.enter_context(lock.open("rb"))
            fcntl.flock(h,fcntl.LOCK_EX)
        engine=VLMBatchedEngine(str(p.QWEN4_DIR),trust_remote_code=False,enable_thinking=False,
            model_settings=ModelSettings(mtp_enabled=False,enable_thinking=False,qwen4_ple_ssd_offload=True),
            scheduler_config=SchedulerConfig(max_num_seqs=1,completion_batch_size=1,prefill_step_size=512,paged_ssd_cache_dir=None))
        prior=p.fw17.CUTOFF_ISO
        try:
            p.fw17.CUTOFF_ISO=cut.isoformat()
            await engine.start()
            return await asyncio.get_running_loop().run_in_executor(get_mlx_executor(),p.fw17.run_n19_inference_sync,engine,items)
        finally:
            p.fw17.CUTOFF_ISO=prior
            await engine.stop()

def quickcheck(script, items, cut, caches, dest):
    require(sig(script)=="a4f7d57002414ded71e65b2294d7959b7a9ea865a2f45bd0cd99363cfe1d1a86","entry drift")
    sys.path.insert(0,str(script.parent))
    import v5_resonance_watchlist_pipeline as p
    require(Path(p.__file__).resolve()==script.resolve(),"entry import")
    for f,pin in [(p.N19_ADAPTER_PATH,p.EXPECTED_N19_SHA),(p.FROZEN_FW_DB,p.EXPECTED_FW_SHA),
                  (Path(p.fw17.__file__),"ba31b6ee313f8f924a40b646f8fd89e63b32bb918036005ab910cb1e2fa0ace8"),
                  (Path(p.ghl.__file__),"bad01a2c266f9cac4e3e711482f451b91d802e25a41d5a0e4d76fcbd4f1d5ce9"),
                  (Path(p.fw17.v221.__file__),"b99f3d445c1d7fce271c5a8ca1fd20a28527d9ad27624d73812224f453a5abdd")]:
        require(sig(f)==pin,"asset drift: "+f.name)
    cache={}
    for f in [*caches,dest]:
        cache.update(p.load_n19_disk_cache(f))
    def key(item):
        return item["ts_code"],item["text_sha256"],p.EXPECTED_N19_SHA
    missing=[i for i in items if key(i) not in cache]
    if missing:
        rows=asyncio.run(infer(p,missing,cut))
        for i,r in zip(missing,rows,strict=True):
            require(key(i)==key(r),"inference order")
            rec={k:r[k] for k in ("ts_code","text_sha256","fact_status_enum","verbatim_quote",
                                 "remaining_condition_quote","hardlock_v2_pass","v221_pass")}
            rec.update(n19_sha256=p.EXPECTED_N19_SHA)
            cache[key(i)]=rec
            p.append_n19_disk_cache(dest,[rec])
    checked=[validate(p,i,cache[key(i)],cut) for i in items]
    return {"rows":checked,"new_gpu":len(missing),"cache_hits":len(items)-len(missing)}
