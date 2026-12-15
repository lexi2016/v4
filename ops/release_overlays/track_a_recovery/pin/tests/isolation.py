"""Read-model identity and conflict tests, with no running service or market calls."""
from pathlib import Path
from types import SimpleNamespace
import os,sys
sys.path.insert(0,str(Path(os.environ["X"])/"r16_v4_core"))
from v4_core.api.routes_stage import _a_card_names
from v4_core.api import five_observation as five
from unittest.mock import patch
compact="20261215"; day="2026-12-15";signal="2026-12-14";sym="000001.SZ"
def test(source=None, alternate=None, **changes):
 selected=dict(symbol=sym,market="A",trade_date=compact,stage_score=91,formal_eligible=False)
 r=dict(symbol=sym,market="A",canonical_symbol=sym,target_date=day,trade_date=day,signal_date=signal,
        name_evidence={"signal_date":signal},source_name_evidence=source,source_launch={"publication_id":"a"*64})
 kw=dict(requested_pin=None,snapshot=True,compact=compact,day=day)
 for k,v in changes.items():
  if k in kw:kw[k]=v
  elif k in ("name","stock_name"):selected[k]=v
  else:r[k]=v
 lane=dict(pool_id="a_share_research_recommendation_pool",rows=[r])
 obj=SimpleNamespace(**kw,pools=lambda **kw:dict(trade_date=compact,pools=[lane]))
 other=[dict(ts_code=sym,name=alternate)] if alternate else []
 a=dict(natural_selection_scope="A",trade_date=compact,markets={"A":{"rows":[selected]}},
        unified_rows=[selected.copy(),dict(selected,market="HK")])
 with patch.object(five,"project",return_value=dict(groups={"test":{"rows":other}},signal_date="20261214")):
  _a_card_names(obj,a)
 assert a["unified_rows"][0]==selected and "display_alias" not in a["unified_rows"][1]
 assert selected["stage_score"]==91 and not selected["formal_eligible"]
 return selected.get("display_alias")
assert test("测试甲")["source"]=="研究池"
assert test(None,"测试甲")["source"]=="五池观察"
assert not test("测试甲","测试乙")
for k in (dict(target_date=signal),dict(trade_date=signal),dict(market="HK"),dict(canonical_symbol="000001.SH"),
          dict(requested_pin='old'),dict(snapshot=None),dict(name="正式名称"),dict(source_launch={}),dict(source_launch={"publication_id":"oops"})):
 assert not test("测试甲",**k)
for n in ("未知","名称待同代核验",sym,"<b>注入",None):
 assert not test(n)
print("A row display aliases: isolated markets, dates, pins, conflicting sources, placeholders and missing authority. No reranking.")
from v4_core.api import routes_stage
from v4_core.runner.evidence import EvidenceError
from v4_core.composite_manifest import PublicationUnavailable
assert routes_stage.EvidenceError is EvidenceError
from unittest.mock import Mock
raw=dict(symbol=sym,market="A",trade_date=compact,stage_score=91,formal_eligible=False)
row=dict(symbol=sym,market="A",canonical_symbol=sym,target_date=day,trade_date=day,signal_date=signal,
        name_evidence={"signal_date":signal},source_name_evidence="测试甲",source_launch={"publication_id":"a"*64})
pool=dict(trade_date=compact,pools=[dict(pool_id="a_share_research_recommendation_pool",rows=[row])])
preview=dict(groups={"test":{"rows":[dict(ts_code=sym,name="测试乙")]}},signal_date="20261214")
def expect(p_err,f_err,source):
 item=raw.copy()
 r=SimpleNamespace(requested_pin=None,snapshot=True,compact=compact,day=day,
                   pools=Mock(return_value=pool,side_effect=p_err))
 payload=dict(natural_selection_scope="A",trade_date=compact,markets={"A":{"rows":[item]}},unified_rows=[item.copy()])
 with patch.object(five,"project",return_value=preview,side_effect=f_err) as reader:
  _a_card_names(r,payload)
  reader.assert_called_once_with(compact)
 r.pools.assert_called_once()
 assert item==payload["unified_rows"][0]
 assert item.pop("display_alias",{}).get("source")==source and item==raw
for failure in (EvidenceError,PublicationUnavailable,OSError,ValueError,AttributeError,KeyError,TypeError):
 expect(failure("bad pool"),None,"五池观察")
 expect(failure("bad pool"),ValueError("bad preview"),None)
for failure in five.ERRORS:
 expect(None,failure("bad preview"),"研究池")
print("EvidenceError import verified; pool errors x7, double failure x7, preview errors x7 isolated.")
from v4_core.read_models.live_owner_view import LiveOwnerView
from datetime import datetime
snap=SimpleNamespace(publication_id="a"*64)
idx=SimpleNamespace(clock=lambda:datetime.fromisoformat(day+"T09:40:00+08:00"),
                    native=SimpleNamespace(manifests=SimpleNamespace(active=lambda:snap)))
replay=SimpleNamespace(root=Path.cwd())
live=LiveOwnerView.open(idx,replay,snap,day,snap.publication_id,True)
assert live and live.day==day
assert not LiveOwnerView.open(idx,replay,snap,day,snap.publication_id,False)
assert not LiveOwnerView.open(idx,replay,snap,signal,snap.publication_id,True)
other=SimpleNamespace(publication_id="b"*64)
assert not LiveOwnerView.open(idx,replay,other,day,other.publication_id,True)
for view,pin,expected in [(None,snap.publication_id,False),(live,other.publication_id,False),
                          (SimpleNamespace(day=signal),snap.publication_id,False),(live,snap.publication_id,True)]:
 o=SimpleNamespace(requested_pin=pin,day=day,compact=compact,snapshot=snap,pools=Mock(return_value=pool))
 dto=dict(natural_selection_scope="A",trade_date=compact,publication_id=snap.publication_id,markets={"A":{"rows":[raw.copy()]}})
 with patch.object(five,"project",side_effect=ValueError()):
  _a_card_names(o,dto,view)
 assert o.pools.called==expected
 assert ('display_alias' in dto['markets']['A']['rows'][0])==expected
print("Active pin opt-in, absent owner, detached owner, changed head, non-current date verified")
