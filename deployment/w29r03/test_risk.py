from datetime import datetime
from pathlib import Path
import json,os,sys,tempfile,hashlib
from unittest.mock import patch
import infrastructure
if os.environ.get('POST_INSTALL'):
 infrastructure.__path__.insert(0,os.environ['C']+'/infrastructure')
else:
 infrastructure.__path__.insert(0,str(Path.cwd()/'stage/infrastructure'))
from infrastructure import ranking_gate as gate,weekend_risk as risk
from ops.minute_store import wire,SAFETY,atomic
from contracts.trading_calendar import previous_session,load_market_calendar

with tempfile.TemporaryDirectory(dir="cases") as tmp,patch.object(risk,"DIR",Path(tmp)):
 d=risk.DIR/'20261221';d.mkdir()
 rows=[{"code":"000001.SZ"},{"code":"600519.SH"},{"code":"002538.SZ"}]
 pre,_=gate.eligible(rows,"20261221",[])
 assert pre==rows[:2],pre
 class Sim(datetime):
  @classmethod
  def now(cls,tz=None):return datetime.fromisoformat("2026-12-21T09:25:00+08:00").astimezone(tz)
 for day,code in [(19,"000001"),(20,"600519")]:
  rec=dict(status="READY",signal="20261218",target="20261221",source="V5_EM",owner=risk.OWNER,
        completed_at=f"2026-12-{day}T19:01:00+08:00",observed_at=f'2026-12-{day}T19:00:00+08:00',events=[dict(codes=[code],light='RED',
        article_id='AN2026'+str(day),display_at=f'2026-12-{day}T17:00:00+08:00')],**SAFETY)
  b=wire(rec)
  path=d/(hashlib.sha256(b).hexdigest()+'.json')
  atomic(path,b)
  assert not risk.exclusions("20261221","20261218",datetime.fromisoformat('2026-12-18T20:00:00+08:00'))[0]
  with patch('datetime.datetime',Sim):
   after,notes=gate.eligible(rows,'20261221',[])
   assert len(after)==20-day and 'V5_RED_EXCLUDED:'+code in notes
 atomic(path,b+b' ')
 try:risk.exclusions("20261221","20261218",Sim.now(risk.BJT))
 except ValueError:pass
 else:raise AssertionError("drift accepted")
print("PASS weekend additions, prior exclusions, point in time and SHA drift")
