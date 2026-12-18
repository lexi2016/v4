import os,sys,json,plistlib,datetime as dt,contextlib,io
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,os.environ["V"]+"/ops")
import export_align as ex
job=plistlib.loads(Path(os.environ["P"]).read_bytes())
env=job["EnvironmentVariables"]
assert job["ProgramArguments"][-2]==ex.__file__
assert {"Hour":17,"Minute":20} in job["StartCalendarInterval"]
real=dt.datetime
class Clock(real):
 @classmethod
 def now(cls,tz=None): return real(2026,12,21,*slot,tzinfo=tz)
entry=job["ProgramArguments"][-1]
virtual=Path('/virtual/20261221/1610/t.dispatch-receipt.json')
payload=dict(mode="LIVE",slot="1610",target_date="20261221",finished_at="2026-12-21T17:10:00+08:00",workload_results=[dict(workload_id="research_panel_daily_a",status="SUCCEEDED",daily_derivatives=dict(top200=dict(status="REUSED")),formula_groups=dict(status="COMMITTED"),perfect_pattern=dict(status="PUBLISHED"))])
original=Path.read_bytes
def read(p):return json.dumps(payload).encode() if p==virtual else original(p)
with patch.dict(os.environ,env),patch.object(ex.dt,"datetime",Clock),patch.object(sys,"argv",["align",entry]),patch.object(ex.os,"execv") as launch,patch("runpy.run_path",return_value={"reconcile":lambda *a:dict(status="SIMULATED")}),patch.object(Path,"glob",lambda p,s:[virtual] if p.name=="1610" else []),patch.object(Path,"read_bytes",read),patch.object(Path,"is_file",return_value=True),patch.object(Path,"stat",return_value=type("Stat",(),dict(st_size=123))()),patch.object(ex,"decision",return_value=dict(status="ALIGN")) as d:
 for slot in [(15,40),(17,5),(17,20),(17,30)]:
  if slot==(17,30):d.return_value=dict(status="NOOP")
  stream=io.StringIO()
  with contextlib.redirect_stdout(stream):ex.main()
  status=json.loads(stream.getvalue().splitlines()[-1])["status"]
  assert status==("NOT_READY" if slot<(17,10) else d.return_value['status']),status
  assert launch.call_count==int(slot>=(17,20))
  print(slot,status,"delegations",launch.call_count)
 launch.assert_called_once_with(sys.executable,[sys.executable,"-IBS",entry])
