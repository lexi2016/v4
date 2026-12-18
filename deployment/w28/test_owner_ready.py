"""Only fake timer and receipts, no launchd writes or real owner launches."""
import datetime as dt
import json,os,sys,tempfile
from pathlib import Path
from unittest.mock import patch
import export_align as e
now=dt.datetime(2026,12,18,16,45,tzinfo=e.ZoneInfo("Asia/Shanghai"))
root=Path(tempfile.mkdtemp(dir=Path.cwd()/"cases"))
folder=root/"dispatcher/receipts/live/20261218/1610"
folder.mkdir(parents=True)
ledger=folder.parents[1]
file=folder/"test.dispatch-receipt.json"
def record(**change):
    item=dict(workload_id="research_panel_daily_a",status="SUCCEEDED",
              daily_derivatives=dict(top200=dict(status="REUSED")),formula_groups=dict(status="COMMITTED"),
              perfect_pattern=dict(status="PUBLISHED"))
    item.update(change)
    file.write_text(json.dumps(dict(mode="LIVE",slot="1610",target_date="20261218",
                                  finished_at="2026-12-18T08:40:00Z",workload_results=[item])))
assert not e.owner_ready(ledger,now)
for change in [dict(status="FAILED"),dict(status="PARTIAL"),dict(orders_sent=True),dict(formula_groups={}),
               dict(workload_id="research_panel_daily_hk"),dict(perfect_pattern={}),dict(daily_derivatives={})]:
    record(**change)
    assert not e.owner_ready(ledger,now)
record()
assert e.owner_ready(ledger,now) and not e.owner_ready(ledger,now.replace(minute=35))
class Clock(dt.datetime):
    @classmethod
    def now(cls,tz=None):
        return now
entry=root/"no-run"
entry.write_bytes(b"entry")
with patch.dict(os.environ,dict(V4_A_WORKBENCH_EXPORT_ADDON_SHA256=e.sha256(b"entry").hexdigest(),
                                V4_WORKBENCH_POOL_SOURCE=str(root/"data"))),patch.object(e.dt,"datetime",Clock), \
     patch.object(sys,"argv",["export_align.py",str(entry)]),patch.object(e.os,"execv") as launch:
    import contextlib,io
    for stamp in (None, "bad timestamp", "2026-12-18T16:40:00", "failed"):
        record(status="FAILED" if stamp=="failed" else "SUCCEEDED")
        event=json.loads(file.read_bytes())
        if stamp is None:
            del event["finished_at"]
        elif stamp!="failed":
            event["finished_at"]=stamp
        file.write_text(json.dumps(event))
        stream=io.StringIO()
        with contextlib.redirect_stdout(stream):
            e.main()
        result=json.loads(stream.getvalue())
        assert result["status"]=="NOT_READY" and not launch.called
        assert result["reason"]==("A_WORKBENCH_OWNER_COMPLETION_NOT_READY" if stamp=="failed"
                                  else "A_WORKBENCH_OWNER_RECEIPT_INVALID")
    print("PASS missing, invalid, naive finished_at and FAILED produce explicit NOT_READY and zero exec")
    record()
    e.main()
    launch.assert_called_once_with(sys.executable,[sys.executable,"-IBS",str(entry)])
print("PASS absent/failed/partial/unsafe/HK/incomplete/future rejected, complete LIVE delegated exactly once")
