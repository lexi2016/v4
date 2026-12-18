"""Test numeric CAS and idempotent chart completion with no calls into a live writer."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json,sys,os,tempfile,datetime
w=Path.cwd()
j=Path(os.environ["J"])
sys.path[:0]=[str(w),str(j),str(j/"upstreams")]
import ops,infrastructure
if not os.environ.get("POST_INSTALL"):
    ops.__path__=[str(w/"main/ops"),*ops.__path__]
    infrastructure.__path__.insert(0,str(w/"main/infrastructure"))
from ops import deferred_charts as chart,research_panel_daily_product as owner,render_original_formula_projection as renderer
from infrastructure import hist_gap
from panels import env
def deny(fn,*args):
    try:fn(*args)
    except (ValueError,KeyError,OSError):return
    raise AssertionError("unexpected success")
def load(ref):return json.loads(owner.checked(ref).read_bytes())
r=Path(env["V4_A_SHARE_DAILY_PRODUCT_ROOT"])/"daily_products/a_share"
event=json.loads((r/"events/latest.json").read_bytes())
samples=load(event["original_charts"]["manifest"])["samples"]
product=load(event['artifact'])
assert len(samples)==446 and set(samples)=={x['symbol'] for x in product['rows']}
for code,row in samples.items():
    assert row['product_row_ref']==product['row_refs'][code] and row["source_binding"]["manifest"]==event["manifest"]
    for item in ["source_cache","projection","html","PNG"]:
        if item=="PNG" and row[item] is None:
            assert row["png_export"]=="ON_USER_REQUEST_CANVAS"
        elif item=="projection":
            from ops.research_panel_chart_blocks import projection_bytes
            owner.checked(row[item]["spec"])
            if os.environ.get("FULL_VIRTUAL") or code in list(samples)[:3]:
                projection_bytes(row[item])
        else:owner.checked(row[item])
print("PASS 446/446 cached assets, numeric, retained and spec hashes. Full virtual verification: %s" % bool(os.environ.get("FULL_VIRTUAL")))
with tempfile.TemporaryDirectory(dir=w/'cases') as tmp:
    base=Path(tmp)
    root=base/'daily_products/a_share'
    day="20261222";gen="e"*64
    symbol="000001.SZ"
    num=dict(rows=[{"symbol":symbol}],row_refs={symbol:{}},unique_count=1,processed_count=1,
             sample_only=False,source_config={},source_generation=gen,data_date=day)
    version=root/"versions"/day/gen/owner.digest(num)
    art=owner.save(version/"product.json",num)
    manifest=owner.save(version/"manifest.json",dict(artifact=art))
    core=dict(manifest=manifest,artifact=art,data_date=day,source_generation=gen,unique_count=1,processed_count=1,status="READY")
    runkey="a"*64
    (root/"checkpoints"/day/runkey).mkdir(parents=True)
    pending=dict(numeric_manifest=manifest,runkey=runkey,gaps={},status="PENDING_AFTER_DISPATCH")
    index=dict(dates={day:manifest},latest=manifest,latest_date=day,original_charts={day:pending})
    event=dict(core,original_charts=pending,input_sha256="x")
    owner._publish_daily_pair(root,index,event,None)
    ctx=SimpleNamespace(root=root,target=int(day),generation=gen,identity={"input_sha256":"x"},config_ref={},unchanged=lambda:None)
    dispatch=dict(slot="1610",run_id="fixture",dispatch_claim_sha256="b"*64,workload_claim_sha256="c"*64)
    natural=dict(candidate_receipt={"sha256":"d"*64},dispatch=dispatch)
    formula=dict(source_status="PASS",generation_id=gen,natural_execution=natural,paired_publication={})
    ref=owner.save(base/("a-"+day+".json"),dict(target_date=day,lane="A",daily_product=core,formula=formula,source_status="PASS"))
    work=dict(dispatch,status="SUCCEEDED",source_recomputed=True,provider_invoked=True,asof_trade_date=day,
              lane="A",source_status="PASS",source_manifest_sha256="d"*64,dated_source_receipt=ref,
              data_available_at="2026-12-22T16:59:02+08:00")
    real=datetime.datetime
    class Clock(real):
        @classmethod
        def now(cls,zone):return cls(2026,12,22,16,59,4,tzinfo=zone)
    with patch.dict(os.environ,V4_RESEARCH_PANEL_RECEIPT_ROOT=str(base),V4_A_SHARE_DAILY_PRODUCT_ROOT=str(base)),patch.object(hist_gap,"OUT",base/"quarantine"),patch.object(datetime,"datetime",Clock):
        for change in ({"provider_invoked":False},{"source_status":"FAIL_CLOSED"},{"data_available_at":"2026-12-22T17:00:00+08:00"},{"run_id":"stale"}):
            deny(chart.publish_core,dict(work,**change),day)
        receipt,bound,output=chart.publish_core(work,day)
        assert output==root and bound==core and load(receipt)["manifest"]==manifest
    sealed=owner.checked(receipt).read_bytes()
    with patch.object(renderer,"finalize_owner_charts",side_effect=ValueError("renderer stopped")):
        deny(chart.attach,ctx,core)
    assert owner.checked(receipt).read_bytes()==sealed and json.loads((root/'events/latest.json').read_bytes())==event
    def done(*args,**kwargs):
        assert owner.checked(receipt).read_bytes()==sealed
        return dict(status="OWNER_CHARTS_COMPLETED",numeric_manifest=manifest,
                    manifest=owner.save(version/"charts.json",{"samples":{symbol:{}}}),
                    receipt=owner.save(version/"complete.json",{}))
    with patch.object(renderer,"finalize_owner_charts",side_effect=done) as render:
        assert chart.attach(ctx,core)==chart.attach(ctx,core) and render.call_count==1
        deny(chart.attach,ctx,dict(core,data_date="20261221"))
    assert owner.checked(receipt).read_bytes()==sealed
    print("PASS core first, late/foreign rejected, renderer failure retained numeric, retry then skip")
