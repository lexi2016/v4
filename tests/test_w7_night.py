from copy import deepcopy
from datetime import date, datetime, timedelta
import json
import textwrap

import pytest

from ops.w7_mac import ann_research as ann, drive, morning, night, preopen, review

FRI=date(2026,12,18)
MON=date(2026,12,21)


def stamp(day,h,m,s=0):
    return datetime(day.year,day.month,day.day,h,m,s,tzinfo=drive.TZ)


def test_calendar_next_weekend_holiday_and_unknown():
    branch=preopen.CHILD.split("elif a['op'] == 'next_calendar':",1)[1].split(
        "elif a['op'] == 'publish':",1)[0]
    def calendar(day):
        d=datetime.strptime(day,'%Y%m%d').date()
        if d.year!=2026:
            return dict(status='CALENDAR_OUT_OF_RANGE',eligible=False)
        holiday=date(2026,10,1)<=d<=date(2026,10,7)
        status=('SKIPPED_NON_TRADING_DAY_WEEKEND' if d.weekday()>=5 else
                'SKIPPED_NON_TRADING_DAY_HOLIDAY' if holiday else 'TRADING_DAY_READY')
        return dict(status=status,eligible=status=='TRADING_DAY_READY')
    for local,target,prior in [('20261215','2026-12-16','2026-12-15'),
            ('20261218','2026-12-21','2026-12-18'),('20261219','2026-12-21','2026-12-18'),
            ('20261220','2026-12-21','2026-12-18'),('20260930','2026-10-08','2026-09-30')]:
        scope=dict(a=dict(day=local),evaluate_a_share_trade_date=calendar)
        exec(textwrap.dedent(branch),scope)
        assert scope['result']==dict(target=target,prior=prior)
    with pytest.raises(ValueError,match='CALENDAR_UNKNOWN'):
        exec(textwrap.dedent(branch),dict(a=dict(day='20261231'),evaluate_a_share_trade_date=calendar))


def sample(target=MON,prior=FRI,status='OBSERVED'):
    return dict(trade_date=str(target),prior_trade_date=str(prior),status=status,cninfo_mode='FRESH',
        eastmoney=dict(complete=True,total=1),cninfo_count=1,rows=[dict(article_id='AN1',
        title='甲股:公告',names={'600156':'甲股'},codes=['600156'],notice_date=str(prior),
        source_url='https://example.test/AN1',display_at=stamp(prior,18,0).isoformat(),
        observed_at=stamp(prior,21,30,5).isoformat(),
        available_0830=True,cninfo_matches=[dict(code='600156',source_url='cn',title='公告')])])


def test_night_independent_files_sha_partial_and_weekend(monkeypatch,tmp_path):
    monkeypatch.setattr(night,'context',lambda d:(MON,FRI))
    monkeypatch.setattr(ann,'collect',lambda *a,**kw:sample())
    for day in (FRI,FRI+timedelta(days=1),FRI+timedelta(days=2)):
        folder=tmp_path/'night'/day.strftime('%Y%m%d')/'2130'
        assert night.capture(folder,day,'2130',clock=lambda d=day:stamp(d,21,30,10))=='PASS'
    snapshots,refs=night.verified(MON,FRI,stamp(MON,8,0),base=tmp_path)
    assert len(snapshots)==len(refs)==3
    assert [r['calendar_date'] for r in refs]==['2026-12-18','2026-12-19','2026-12-20']
    only,ref=night.verified(MON,FRI,stamp(MON,8,0),base=tmp_path,local_date=MON-timedelta(days=1))
    assert len(only)==len(ref)==1
    folder=tmp_path/'night/20261220/2130'
    (folder/'ann_research.json').write_text('{}')
    assert night.verified(MON,FRI,stamp(MON,8,0),base=tmp_path,local_date=MON-timedelta(days=1))==([],[])
    assert len(night.verified(MON,FRI,stamp(MON,8,0),base=tmp_path)[0])==2
    assert night.verified(MON,FRI,stamp(FRI,20,0),base=tmp_path)==([],[])


def test_night_partial_failure_not_reusable(monkeypatch,tmp_path):
    monkeypatch.setattr(night,'context',lambda d:(MON,FRI))
    monkeypatch.setattr(ann,'collect',lambda *a,**kw:sample(status='PARTIAL'))
    folder=tmp_path/'night/20261218/2330'
    assert night.capture(folder,FRI,'2330',clock=lambda:stamp(FRI,23,30,10))=='PARTIAL'
    assert night.verified(MON,FRI,stamp(MON,8,0),base=tmp_path)==([],[])
    assert len(night.verified(MON,FRI,stamp(MON,8,0),base=tmp_path,include_partial=True)[0])==1
    monkeypatch.setattr(night,'context',lambda d:(_ for _ in ()).throw(drive.Fault('CALENDAR_UNKNOWN')))
    failed=tmp_path/'night/20261219/2330'
    assert night.capture(failed,FRI+timedelta(days=1),'2330',
                         clock=lambda:stamp(FRI+timedelta(days=1),23,30,10))=='FAILED'
    assert json.loads((failed/'ann_research.receipt.json').read_bytes())['error']=='CALENDAR_UNKNOWN'


def test_cache_requires_same_id_title_code_date_and_display(monkeypatch):
    old=sample()['rows'][0]
    fresh=deepcopy(old)
    fresh.pop('cninfo_matches')
    changed=[]
    for field,value in [('article_id','AN2'),('title','更正公告'),('notice_date',str(MON)),
                        ('display_at','2026-12-18T19:00:00+08:00'),('codes',['000001'])]:
        changed.append({**fresh,field:value})
    monkeypatch.setattr(ann,'eastmoney',lambda *a,**kw:([fresh]+changed,dict(complete=True,total=6)))
    monkeypatch.setattr(ann,'cninfo',lambda *a,**kw:pytest.fail('night cache must not fetch CN'))
    result=ann.collect(MON,FRI,stamp(MON,8,0),clock=lambda:stamp(MON,8,0),night_cache=[sample()])
    assert result['status']=='CACHED' and result['cninfo_mode']=='NIGHT_CACHE'
    assert result['rows'][0]['cninfo_matches']
    assert all(not r['cninfo_matches'] and r['cninfo_state']=='NOT_REFRESHED' for r in result['rows'][1:])


def test_0800_previous_natural_night_and_fallback(monkeypatch,tmp_path):
    monkeypatch.setattr(morning,'now',lambda:stamp(MON,8,0,10))
    monkeypatch.setattr(preopen,'locations',lambda:(tmp_path,tmp_path,tmp_path))
    monkeypatch.setattr(preopen,'invoke',lambda *a:dict(prior='20261218'))
    calls=[]
    def verified(target,prior,instant,**kw):
        calls.append(kw['local_date'])
        return [sample()],[dict(calendar_date='2026-12-20')]
    monkeypatch.setattr(night,'verified',verified)
    def collect(target,prior,observed,night_cache=None,**kw):
        calls.append(night_cache)
        return dict(status='CACHED' if night_cache else 'PARTIAL',rows=[],
                    cninfo_mode='NIGHT_CACHE' if night_cache else 'FRESH')
    monkeypatch.setattr(ann,'collect',collect)
    monkeypatch.setattr(morning,'outcome',lambda folder,status,**kw:(status,kw))
    from ops.w7_mac import w7_channel
    monkeypatch.setattr(w7_channel,'publish_research',lambda *a:dict(file_id='fixture'))
    status,meta=morning.announcement_slot(tmp_path/'cached',MON,'0800')
    assert status=='CACHED' and calls[0]==MON-timedelta(days=1) and calls[1]
    assert meta['coverage']=='CNINFO_NIGHT_ONLY'
    monkeypatch.setattr(night,'verified',lambda *a,**kw:([],[]))
    status,meta=morning.announcement_slot(tmp_path/'fallback',MON,'0800')
    assert status=='FAIL_CLOSED' and calls[-1] is None and meta['reason']=='INCOMPLETE_ANN_RESEARCH'


def test_review_night_without_morning_or_prior_post(monkeypatch,tmp_path):
    (tmp_path/'night').mkdir()
    monkeypatch.setattr(night,'context',lambda d:(MON,FRI))
    monkeypatch.setattr(night,'verified',lambda *a,**kw:([sample()],[dict(complete=True)]))
    stocks={'600156':dict(code='600156',name='甲股',pools=['ZT'])}
    result=review.build(MON,stocks,base=tmp_path,instant=stamp(MON,14,0))
    assert result['prior_trade_date']=='UNKNOWN'
    assert result['counts']['announcement_clues']==1
    assert result['counts']['announcement_coverage']=='PARTIAL'
    assert result['counts']['mentioned_without_announcement'] is None


def test_later_full_coverage_upgrades_cached_status(tmp_path):
    root=tmp_path/'primary/20261221'
    for slot,status in [('0800','CACHED'),('0820','OBSERVED')]:
        folder=root/slot;folder.mkdir(parents=True)
        row=sample()['rows'][0]
        (folder/'ann_research.json').write_text(json.dumps(dict(trade_date=str(MON),
            completed_at=stamp(MON,8,int(slot[-2:]),10).isoformat(),status=status,
            prior_trade_date=str(FRI),rows=[row])))
    mentions,rows,pool,meta=review.local_early(MON,tmp_path)
    assert len(rows)==1 and meta['announcements']['status']=='OBSERVED'


@pytest.mark.parametrize('failure',[OSError('private path'),__import__('subprocess').TimeoutExpired('private',2)])
def test_night_calendar_failure_does_not_drop_postmarket(monkeypatch,tmp_path,failure):
    (tmp_path/'night').mkdir()
    def fail(_):
        raise failure
    monkeypatch.setattr(night,'context',fail)
    stocks={'600156':dict(code='600156',name='甲股',pools=['ZT'])}
    result=review.build(MON,stocks,base=tmp_path,instant=stamp(MON,14,0))
    assert result['early']['night']=='UNKNOWN'
    assert result['early']['night_error']==type(failure).__name__
    assert len(result['rows'])==1 and result['counts']['unique_stocks']==1
    assert 'private' not in json.dumps(result['early'])


def test_corrupt_night_rows_preserve_other_evidence(monkeypatch,tmp_path):
    (tmp_path/'night').mkdir()
    monkeypatch.setattr(night,'context',lambda d:(MON,FRI))
    monkeypatch.setattr(night,'verified',lambda *a,**kw:([{'rows':[{'available_0830':True,'bad':'private'}]}],[{}]))
    folder=tmp_path/'primary/20261221/0820'
    folder.mkdir(parents=True)
    row=sample()['rows'][0]
    (folder/'ann_research.json').write_text(json.dumps(dict(trade_date=str(MON),
        completed_at=stamp(MON,8,20).isoformat(),status='OBSERVED',
        prior_trade_date=str(FRI),rows=[row])))
    stocks={'600156':dict(code='600156',name='甲股',pools=['ZT'])}
    result=review.build(MON,stocks,base=tmp_path,instant=stamp(MON,14,0))
    assert result['early']['night']=='UNKNOWN' and result['early']['night_error']=='KeyError'
    assert result['counts']['announcement_clues']==1
    assert result['counts']['announcement_coverage']=='FRESH_AS_OBSERVED'
