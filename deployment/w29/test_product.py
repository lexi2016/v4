from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from hashlib import sha256
import sys,os,json,tempfile
w=Path.cwd()
j=Path(os.environ["J"])
sys.path[:0]=[str(w),str(j),str(j/"upstreams")]
import infrastructure,ops
ops.__path__=[str(w/"main/ops"),*ops.__path__]
infrastructure.__path__.insert(0,str(w/"main/infrastructure"))
import infrastructure.scheduling as sched
sched.__path__=[str(w/"main/infrastructure/scheduling"),*sched.__path__]
from ops import research_panel_daily_product as product
from infrastructure import hist_gap as g
from infrastructure.scheduling import executor_registry_review as rev
from panels import env
from ops import research_a_daily_physical as ph
os.environ.update(env)
import importlib
for m in (product,g,rev,ph):
    if not Path(m.__file__).is_relative_to(w/"main"):importlib.reload(m)
assert all(Path(m.__file__).is_relative_to(w/"main") for m in (product,g,rev,ph))
r=Path(env["V4_RESEARCH_PANEL_RECEIPT_ROOT"])
raw=(r/"a-20261218.json").read_bytes()
receipt=json.loads(raw)
s=receipt["sync"]
day="20261218"
f=receipt["formula"]
assert not rev._verified_natural_receipt(receipt,s["natural_dispatch_context"],day,audited_status="PARTIAL_WITH_ROWS")
try:ph.accepted_partial_provider(s,int(day),r)
except ValueError as exc:assert "NON_WHITELISTED" in str(exc)
else:raise AssertionError()
print("PASS actual provider and natural rejection SHA",sha256(raw).hexdigest())
doc=json.loads(g.bound(receipt["daily_product"]["artifact"]))
good,bad=g.partition(s)
assert not {row["symbol"] for row in doc["rows"]}&{"002717.SZ","688121.SH"}
print("12/18 existing rows",len(doc["rows"]),"paired generation",doc["source_generation"])
g.OUT=Path(tempfile.mkdtemp(dir=w/"cases"))
scope=sorted(good|bad)
context=SimpleNamespace(root=g.OUT,scope=scope,source_scope=scope,snapshot={},identity={},receipt=f,config_ref={},unchanged=lambda:None,
                        quarantine=json.loads(g.bound(f["quarantine_manifest"])),generation=f["generation_id"],d30_projection=None)
for symbol in bad:
    try:product.compute_stock(context,symbol)
    except ValueError as err:assert str(err)=="QUARANTINED_AUTHORITY"
    else:raise AssertionError(symbol)
class Observed(Exception):pass
def probe(ctx,parts,selected,**kw):
    assert set(selected)==good and not set(selected)&bad
    raise Observed
with patch.object(product,"SourceContext",return_value=context),patch("ops.research_daily_product_parallel.prefill_missing",probe):
    try:product.materialize_daily_product.__wrapped__(data_root=g.OUT,target=int(day))
    except Observed:pass
    else:raise AssertionError('no prefill')
p,=list(g.OUT.rglob("candidate_difference*.json"))
assert not p.stat().st_mode & 0o222 and set(json.loads(p.read_bytes())["symbols"])==bad
print('PASS before parallel prefill',len(good),'quarantine',len(bad),'difference receipt',sha256(p.read_bytes()).hexdigest())
