from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ops.w7_mac import drive, morning, run, w7_channel as c

DAY=date(2026,12,16)


def at(h,m,s=0):
    return datetime(2026,12,16,h,m,s,tzinfo=drive.TZ)


@pytest.mark.parametrize('slot,kind',[(s,'ANN' if s in ('0800','0820','0827') else 'MORNING')
    for s in morning.EARLY])
def test_six_research_pairs_are_sanitized_and_bound(tmp_path,slot,kind):
    sent=[]
    class Fake:
        via='DriveFS'
        def send(self,path):
            sent.append(path)
            raw=path.read_bytes()
            return dict(file_id='fixture',file_name=path.name,bytes=len(raw),sha256=drive.digest(raw),parent=drive.W7)
    if kind=='ANN':
        obj=dict(status='PASS',observed_at=at(8,0).isoformat(),completed_at=at(8,0).isoformat(),
            cninfo_mode='FRESH',rows=[dict(article_id='AN1',title='公告',codes=['600156'],
            source_url='https://example.test/a?token=private',display_at=None,observed_at=at(8,0).isoformat(),
            cninfo_matches=[])])
    else:
        obj=dict(status='PASS',observed_at=at(8,15).isoformat(),master={},
            news=dict(articles=[dict(title='晨报',url='https://example.test/a?token=private',
                                    body_text='第三方完整正文不应上传')],
                      stock_mentions=[dict(stock_code='600156',stock_name='甲股',source_title='晨报',
                      source_url='https://example.test/a?token=private',logic_excerpt='私有全文')]))
    original=tmp_path/'original.json'
    original.write_text('local original')
    with patch.object(c,'output_channel',return_value=Fake()),patch.object(c,'require_new_names'):
        ack=c.publish_research(tmp_path,DAY,slot,kind,obj,original)
    assert [p.name for p in sent]==[f'MAC_RESEARCH_{kind}_20261216_{slot}.json',
                                  f'MAC_RESEARCH_{kind}_20261216_{slot}.receipt.json']
    raw=sent[0].read_text()
    assert 'private' not in raw and '第三方完整正文' not in raw and '私有全文' not in raw
    import json
    receipt=json.loads(sent[1].read_bytes())
    assert receipt['files'][0]['sha256']==drive.digest(sent[0].read_bytes())
    assert ack['sha256']==drive.digest(sent[1].read_bytes())
    assert original.read_text()=='local original'


def test_channel_fs_first_and_prewrite_fallback(tmp_path,monkeypatch):
    fs=SimpleNamespace(root=tmp_path,via='DriveFS')
    monkeypatch.setattr(c,'Channel',lambda:fs)
    with patch.object(c.drive,'call') as gws:
        assert c.output_channel() is fs
        gws.assert_not_called()
    gw=SimpleNamespace(root=None,via='GWS')
    monkeypatch.setattr(c,'Channel',lambda:gw)
    with patch.object(c.drive,'call',return_value=dict(id=drive.W7,capabilities=dict(canAddChildren=True))):
        assert c.output_channel() is gw
    (tmp_path/'pending.json').write_text('pending')
    gw.pin='pin'
    monkeypatch.setattr(c,'desktop',lambda *a,**kw:tmp_path)
    with patch.object(c.drive,'call') as gws,pytest.raises(drive.Fault,match='DEST_EXISTS'):
        c.require_new_names(gw,['pending.json'],DAY)
    gws.assert_not_called()


def test_pending_write_never_switches(tmp_path,monkeypatch):
    channel=c.Channel.__new__(c.Channel)
    channel.root=tmp_path
    monkeypatch.setattr(c,'validate',lambda p:None)
    monkeypatch.setattr(c,'drive_running',lambda:True)
    monkeypatch.setattr(c,'item_id',lambda p:'')
    monkeypatch.setattr(c,'rename_new',lambda src,dst:src.rename(dst))
    original=tmp_path/'local.json';original.write_text('{}')
    with patch.object(c.drive,'upload') as gws,pytest.raises(drive.Fault,match='PENDING'):
        channel.send(original,wait=0,name='remote.json')
    gws.assert_not_called()
    assert (tmp_path/'remote.json').exists()


def test_owner_locks_late_and_no_cross_dispatch(tmp_path,monkeypatch):
    monkeypatch.setattr(morning,'BASE',tmp_path)
    monkeypatch.setattr(morning,'now',lambda:at(8,25,1))
    monkeypatch.setattr(morning.os,'umask',lambda x:None)
    calls=[]
    monkeypatch.setattr(morning,'supervise',lambda folder,n,slot,owner,**kw:calls.append((slot,owner)) or 0)
    assert morning.main([],owner='am')==0
    assert morning.main([],owner='am')==0
    assert calls==[('0825','am')]
    assert list((tmp_path/'primary/20261216/0825').glob('SKIP_ALREADY_CLAIMED*'))
    assert morning.main([],owner='pm')==1
    assert list((tmp_path/'primary/20261216').glob('FAIL_CLOSED*'))
    monkeypatch.setattr(run,'now',lambda:at(8,20,1))
    monkeypatch.setattr(morning,'now',lambda:at(8,20,1))
    assert morning.owned_slot(at(8,20),'am') is None
    with patch.object(morning,'main',return_value=17) as dispatch:
        assert run.main(['pm'])==17
        dispatch.assert_called_once_with([],owner='pm')
    assert morning.owned_slot(at(8,29),'pm') is None


@pytest.mark.parametrize('slot,owner,budget',[('0815','pm',44.5),('0825','am',14.8)])
def test_supervisor_kills_only_owned_group_on_budget(tmp_path,monkeypatch,slot,owner,budget):
    n=at(8,int(slot[-2:]))
    class Child:
        pid=4321
        returncode=None
        def poll(self): return self.returncode
        def wait(self): self.returncode=-9;return -9
    child=Child();killed=[]
    monkeypatch.setattr(morning,'now',lambda:n)
    monkeypatch.setattr(morning.time,'monotonic',lambda:budget+.01)
    monkeypatch.setattr(morning.subprocess,'Popen',lambda *a,**kw:child)
    monkeypatch.setattr(morning.os,'killpg',lambda pid,sig:killed.append(pid))
    monkeypatch.setattr(morning,'outcome',lambda folder,status,**kw:(status,kw))
    result=morning.supervise_child(tmp_path,n,slot,owner,started=0)
    assert result[0]=='FAIL_CLOSED' and killed==[4321]


def test_delivery_failure_preserved(tmp_path,monkeypatch):
    class Child:
        pid=1
        returncode=1
        def poll(self):return 1
    (tmp_path/'FAIL_CLOSED_123.receipt.json').write_text('{}')
    monkeypatch.setattr(morning,'now',lambda:at(8,15))
    monkeypatch.setattr(morning.subprocess,'Popen',lambda *a,**kw:Child())
    assert morning.supervise_child(tmp_path,at(8,15),'0815','pm')==1
