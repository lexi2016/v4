import json, os, shutil
from datetime import datetime
from pathlib import Path
import pytest
import hub_workflow as wf
from v4_core.read_models import hub_view as reader

@pytest.fixture
def case(tmp_path, monkeypatch):
    root=tmp_path.resolve()
    runtime=root/"runtime"
    runtime.mkdir()
    monkeypatch.setattr(wf,"__file__",str(runtime/"hub_workflow.py"))
    monkeypatch.setattr(reader,"OUTPUTS",root/"outputs")
    now=datetime.fromisoformat("2024-05-10T09:20:00+08:00")
    monkeypatch.setattr(wf,"clock",lambda:now)
    day=now.date().isoformat()
    src=root/"original"/day/"readonly"
    wf.view.publish(src,wf.report("capture","WAITING_INPUT","test"),now,[day])
    return src,day,root/"outputs"/day/"readonly"

def test_pair(case):
    src,day,target=case
    before={f.name:f.read_bytes() for f in src.iterdir() if f.is_file()}
    wf.publish_readonly_copy(src,day)
    wf.publish_readonly_copy(src,day)
    assert {f.name:f.read_bytes() for f in src.iterdir() if f.is_file()}==before
    assert {f.name:f.read_bytes() for f in target.iterdir()}=={n:before[n] for n in (wf.view.NAME,wf.view.MARKER)}
    assert reader.read_hub(day)["status"]=="BOUND"

@pytest.mark.parametrize("bad",["marker","body","old","link","member","failure"])
def test_closed(case,bad,monkeypatch):
    src,day,target=case
    if bad=="marker": (src/wf.view.MARKER).write_text("{}")
    if bad=="body": (src/wf.view.NAME).write_text("{}")
    if bad=="old": day="2024-05-09"
    if bad=="link": target.parents[1].symlink_to(src.parent)
    if bad=="member":
        target.mkdir(parents=True)
        (target/wf.view.NAME).symlink_to(src/wf.view.NAME)
    if bad=="failure":
        original=wf.view.kit.atomic_write
        def stop(path,data):
            if path.name==wf.view.MARKER:raise OSError("interruption")
            return original(path,data)
        monkeypatch.setattr(wf.view.kit,"atomic_write",stop)
    with pytest.raises((ValueError,OSError,RuntimeError)):
        wf.publish_readonly_copy(src,day)
    assert reader.read_hub(day)["status"]!="BOUND"

@pytest.mark.parametrize("mode",["noop","natural","dry"])
def test_dispatch(case,monkeypatch,mode):
    from types import SimpleNamespace
    src,day,target=case
    root=src.parents[2]
    now=wf.clock()
    old=wf.report("capture","SUCCESS","original",audit={"job_sha256":"a"*64})
    wf.view.publish(src,old,now,[day])
    def snapshot(folder):
        return {p.name:(p.stat().st_mtime_ns,p.read_bytes()) for p in folder.iterdir() if p.is_file()}
    before=snapshot(src)
    args=SimpleNamespace(job="premarket_check",namespace_dir=root,calendar=None,read_root=root,
                         dry_run_readonly=mode=="dry",scheduled=True)
    monkeypatch.setattr(wf,"route",lambda *a:"capture")
    monkeypatch.setattr(wf.trust,"market_days",lambda *a:[day])
    monkeypatch.setattr(wf.alarm,"namespace_layout",lambda p:{"outputs":src.parents[1]})
    monkeypatch.setattr(wf.control,"STAGING",root)
    monkeypatch.setattr(wf.control,"scoped",lambda p:None)
    audit={"status":"NOOP" if mode=="noop" else "NEW","job_sha256":"a"*64}
    monkeypatch.setattr(wf,"execute",lambda *a:("SUCCESS","test",{"audit":audit}))
    assert not target.exists()
    event=wf.dispatch(args)
    if mode=="dry":
        assert event["reason"]=="DRY_RUN" and not target.exists() and snapshot(src)==before
        return
    assert event["business_status"]=="SUCCESS"
    assert reader.read_hub(day)["status"]=="BOUND"
    after=snapshot(target)
    assert {f:v[1] for f,v in after.items()}=={n:(src/n).read_bytes() for n in (wf.view.NAME,wf.view.MARKER)}
    if mode=="noop":
        wf.dispatch(args)
        assert snapshot(src)==before and snapshot(target)==after
