from datetime import date, datetime, time, timedelta
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ops.w7_mac import ann_research as ann, drive, morning, preopen, review, run, w7_channel as channel

DAY=date(2026,12,16)
PRIOR=date(2026,12,15)


def at(h,m,s=0):
    return datetime(2026,12,16,h,m,s,tzinfo=drive.TZ)


def write(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(obj,ensure_ascii=False))
    return path


def test_projection_requires_broad_unique_bound_names():
    names={f'{i:06d}.SZ':f'名称{i}' for i in range(5001)}
    binding=dict(signal='20261215',package={'sha256':'p'},input={'sha256':'i'},codes=list(names))
    q=dict(prior='20261215',package_ref=binding['package'],input_ref=binding['input'],names=names)
    assert len(preopen.projection(binding,q))==5001
    for change in [dict(prior='20261214'),dict(package_ref={}),dict(input_ref={})]:
        with pytest.raises(drive.Fault):
            preopen.projection(binding,{**q,**change})
    with pytest.raises(drive.Fault,match='BROAD_UNIQUE'):
        preopen.projection(binding,{**q,'names':{**names,'000000.SZ':'名称1'}})
    with pytest.raises(drive.Fault,match='OFFICIAL_NAMES'):
        preopen.projection(binding,{**q,'names':{**names,'999999.SZ':'其他'}})


def test_binding_rejects_changed_hash_and_date(tmp_path):
    selector=tmp_path/'selector';selector.write_bytes(b'selector')
    package=tmp_path/'package';package.write_bytes(b'package')
    ref=dict(path=str(package),sha256=preopen.file_sha(package))
    inp=write(tmp_path/'input.json',dict(target_date=20261215,package=ref))
    ir=dict(path=str(inp),sha256=preopen.file_sha(inp))
    codes=[f'{i:06d}.SZ' for i in range(5001)]
    manifest=dict(asof_date=20261215,target_date=20261215,generation_id='gen',
        candidate_sha256={'selector':preopen.file_sha(selector)},candidates={'selector':str(selector)},
        market_basis={'A':{'asof_date':20261215}},status='CANDIDATE_READY',
        daily_symbol_coverage=dict(target_date='20261215',accepted_target_codes=codes,raw_accepted_count=len(codes),
                                   official_daily_input=ir,official_daily_package=ref))
    mp=write(tmp_path/'manifest',manifest)
    pointer=dict(source_manifest_path=str(mp),source_manifest_sha256=preopen.file_sha(mp),
        target_trade_date='20261216',source_date='20261215',selector_max_trade_date='20261215',
        generation_id='gen',selector_sha256=preopen.file_sha(selector),selector_path=str(selector),
        selector_size=selector.stat().st_size)
    write(tmp_path/'data_layer_interface_current/CURRENT_SELECTOR_READY_PANEL.json',pointer)
    assert preopen.bind_panel(DAY,tmp_path)['signal']=='20261215'
    selector.write_bytes(b'changed')
    with pytest.raises(drive.Fault,match='SELECTOR_SHA'):
        preopen.bind_panel(DAY,tmp_path)


def test_natural_write_window_and_readonly_default(monkeypatch,tmp_path):
    monkeypatch.setattr(preopen,'locations',lambda:(tmp_path,tmp_path,tmp_path))
    monkeypatch.setattr(preopen,'bind_panel',lambda *a:dict(day='20261216',signal='20261215',
        generation_id='g',selector_sha256='s',manifest_sha256='m',package={'sha256':'p'},input={},codes=[]))
    monkeypatch.setattr(preopen,'invoke',lambda *a:None)
    monkeypatch.setattr(preopen,'projection',lambda *a:{})
    assert preopen.prepare(DAY)['status']=='PROJECTION_READY'
    with pytest.raises(drive.Fault,match='SHARED_WRITE_OUTSIDE'):
        preopen.prepare(DAY,publish=True,clock=lambda:at(14,0))
    assert preopen.allowed_time(DAY,at(8,24))
    assert not preopen.allowed_time(DAY,at(8,25))


class Response:
    def __init__(self,data):
        self.data=data
    def json(self):
        return self.data


def test_em_pagination_clock_and_no_eight_stock_filter():
    calls=[]
    def fetch(url,params,timeout):
        calls.append(params)
        n=params['page_index']
        return Response(dict(data=dict(page_index=n,total_hits=2,list=[dict(
            art_code=f'AN{n}',title='甲股:公告',notice_date=str(DAY),
            display_time='2026-12-16 07:59:59' if n==1 else '2026-12-16 08:20:00',
            codes=[dict(stock_code='600156',short_name='甲股')])])))
    rows,stats=ann.eastmoney(DAY,PRIOR,fetch,clock=lambda:at(8,27))
    assert stats['complete'] and len(rows)==2 and 'stock_list' not in calls[0]
    assert rows[0]['published_by_0800'] and not rows[0]['observed_by_0800']
    assert not rows[0]['available_0800'] and rows[0]['available_0830']
    assert not rows[1]['published_by_0800']
    assert ann.title_key('甲股:公告','甲股')==ann.title_key('公告')
    assert ann.title_key('其他:公告','甲股')!=ann.title_key('公告')


def test_cninfo_pages_and_one_source_failure(monkeypatch):
    stamp=int(at(7,0).timestamp()*1000)
    def fetch(url,data,timeout):
        n=data['pageNum']
        return Response(dict(totalRecordNum=2,hasMore=n==1,announcements=[dict(
            secCode=f'60015{n}',secName='甲股',announcementTime=stamp,
            announcementTitle='公告',adjunctUrl=f'finalpage/2026-12-16/{n}.pdf')]))
    assert len(ann.cninfo(DAY,PRIOR,fetch))==2
    monkeypatch.setattr(ann,'eastmoney',lambda *a,**k:(_ for _ in ()).throw(drive.Fault('EM_DOWN')))
    monkeypatch.setattr(ann,'cninfo',lambda *a,**k:{('600156',str(DAY)):[dict(title='公告',source_url='u')]})
    result=ann.collect(DAY,PRIOR,at(8,27),clock=lambda:at(8,28))
    assert result['status']=='PARTIAL' and len(result['cninfo_only'])==1
    assert result['eastmoney_error']=='EM_DOWN'


def test_lock_time_hash_union_and_earliest(tmp_path):
    base=tmp_path/'v5';base.mkdir()
    lock=tmp_path/'one-shot/20261216-w8r01/lock'
    obj=dict(**drive.POLICY,trade_date=str(DAY),signal_date=str(PRIOR),status='ACCEPTED',
             observed_at=at(8,35,2).isoformat(),roster={'600156.SH':['pool']})
    p=write(lock/'research_lock.json',obj)
    raw=p.read_bytes()
    rec=dict(**drive.POLICY,trade_date=str(DAY),status='ACCEPTED',observed_at=obj['observed_at'],
             sha256=drive.digest(raw),bytes=len(raw),count=1)
    write(lock/'research_lock.receipt.json',rec)
    assert review.lock_for(DAY,at(14,0),base)[1]['status']=='VERIFIED'
    root=base/'primary/20261216'
    mention=dict(stock_code='600156',stock_name='甲股',source_url='u')
    for slot,mentions in [('0815',[mention]),('0828',[])]:
        write(root/slot/'morning_research.json',dict(trade_date=str(DAY),observed_at=at(8,int(slot[-2:])).isoformat(),
            news=dict(stock_mentions=mentions),master=dict(signal='20261215')))
    write(root/'0827/ann_research.json',dict(trade_date=str(DAY),completed_at=at(8,27).isoformat(),
        status='OBSERVED',rows=[dict(article_id='AN1',available_0830=True,codes=['000001'],
            title='公告',source_url='v',display_at='t',observed_at='t',cninfo_matches=[])]))
    stocks={'600156':dict(code='600156',name='甲股',pools=['ZT'],board='板块')}
    evidence={'manual':[dict(code='000001',name='乙股',sector='行业',summary='摘要',url='u')]}
    result=review.build(DAY,stocks,source_evidence=evidence,base=base,instant=at(14,0))
    assert result['counts']['unique_stocks']==2 and result['counts']['eastmoney_unique_stocks']==1
    assert result['counts']['mentioned_without_lock']==0
    assert result['counts']['mention_or_announcement_without_lock']==1
    assert result['rows'][1]['source_tabs']==['manual'] and result['rows'][1]['theme']=='行业'
    obj['observed_at']=at(14,0).isoformat()
    write(p,obj)
    assert review.lock_for(DAY,at(15,0),base)[1]['status']=='UNKNOWN'


def test_post_401_only_fallback_and_local_preservation(tmp_path):
    # Avoid touching a real profile or service.
    with patch.object(channel.Path,'read_text',return_value='{"account_sha256":"'+'a'*64+'"}'), \
         patch.object(channel.Channel,'account',side_effect=drive.Fault('GWS_get_401')), \
         patch.object(channel.Channel,'__init__',return_value=None) as init:
        assert isinstance(channel.post_channel(),channel.Channel)
        init.assert_called_once_with(fs_required=True)
    obj=dict(trade_date=str(DAY),slot='1730',producer='MAC_POSTMARKET',status='PARTIAL',count=1)
    with patch.object(channel,'post_channel',side_effect=drive.Fault('GWS_get_403')):
        with pytest.raises(drive.Fault):
            run.publish(tmp_path,'post',obj)
    assert (tmp_path/'post.json').is_file()


def test_pm_remote_slot_name_and_no_duplicate(tmp_path):
    class Fake:
        via='GWS'
        def __init__(self): self.sent=[]
        def send(self,path,name=None):
            self.sent.append(name)
            return dict(file_id='id',file_name=name)
    fake=Fake()
    obj=dict(trade_date=str(DAY),slot='1730',producer='MAC_POSTMARKET',status='PASS',count=1)
    with patch.object(channel,'post_channel',return_value=fake),patch.object(channel,'require_new_names') as check:
        run.publish(tmp_path,'post',obj)
    assert fake.sent==['post_1730.json','post_1730.receipt.json']
    assert check.call_count==1 and (tmp_path/'post.json').exists()


def test_canonical_unknown_publication_zone_is_retrospective_only(tmp_path):
    import textwrap
    current=drive.now()
    article=dict(url='https://example.test/a',body_text='甲股正文',
                 fetched_at=(current-timedelta(minutes=1)).isoformat(),
                 published_at=current.replace(tzinfo=None).isoformat(),
                 source_published_at_timezone_status='TIMEZONE_UNKNOWN')
    branch=preopen.CHILD.split("elif a['op'] == 'canonical':",1)[1].split("elif a['op'] == 'news':",1)[0]
    scope=dict(a=dict(store='unused',day=current.strftime('%Y%m%d'),
                      stocks=[dict(code='600156',name='甲股')]),
        read_morning_news=lambda *a:dict(articles=[article],status='READY'),
        materialize_stock_mentions=lambda articles,rows:[dict(stock_code='600156',stock_name='甲股',
                                                              source_url=articles[0]['url'])])
    exec(textwrap.dedent(branch),scope)
    mention=scope['result']['mentions'][0]
    assert mention['published_timezone_status']=='TIMEZONE_UNKNOWN' and mention['observed_at']
    stocks={'600156':dict(code='600156',name='甲股',pools=['ZT'])}
    result=review.build(DAY,stocks,base=tmp_path/'missing',instant=at(14,0),canonical=lambda:[mention])
    assert result['counts']['retrospective_mentioned']==1
    assert result['counts']['mentioned'] is None
    assert result['rows'][0]['preopen_mentioned'] is None
    article['fetched_at']=(current+timedelta(days=1)).isoformat()
    with pytest.raises(ValueError,match='NO_VALID_CANONICAL_ARTICLES'):
        exec(textwrap.dedent(branch),scope)


def test_original_publisher_binds_same_names_to_source_identity(monkeypatch,tmp_path):
    from pathlib import Path
    source=Path(__file__).resolve().parents[1]/'upstreams/v3_shared_data'
    monkeypatch.syspath_prepend(str(source))
    from shared_data.a_share_security_master import publish_a_share_security_master
    from shared_data.store import StoreError
    import pyarrow.parquet as pq
    store=tmp_path/'store';store.mkdir()
    live=tmp_path/'fake-live';live.mkdir()
    names={f'{i:06d}.SZ':f'股票{i}' for i in range(5001)}
    binding=dict(day='20261216',signal='20261215',generation_id='a'*64,
        selector_sha256='b'*64,manifest_sha256='c'*64,
        input=dict(sha256='d'*64),package=dict(sha256='e'*64),codes=list(names))
    monkeypatch.setattr(preopen,'locations',lambda:(tmp_path,tmp_path,live))
    monkeypatch.setattr(preopen,'bind_panel',lambda *args:binding)
    observed=[]
    def invoke(v,args):
        if args['op']=='quotes':
            return dict(prior=binding['signal'],package_ref=binding['package'],
                        input_ref=binding['input'],names=names)
        schema=pq.read_schema(args['projection'])
        assert schema.names==['trade_date','ts_code','name']
        meta=schema.metadata[b'w7.projection.identity.v1']
        assert str(tmp_path).encode() not in meta
        observed.append(meta)
        return publish_a_share_security_master(store,signal_date=args['signal'],selector_path=args['projection'])
    monkeypatch.setattr(preopen,'invoke',invoke)
    first=preopen.prepare(DAY,publish=True,store=store)
    second=preopen.prepare(DAY,publish=True,store=store)
    assert not first['reused'] and second['reused']
    assert first['master_run_id']==second['master_run_id'] and observed[0]==observed[1]
    for field in ('generation_id','selector_sha256','manifest_sha256','input','package'):
        old=binding[field]
        binding[field]=dict(sha256='f'*64) if field in ('input','package') else 'f'*64
        with pytest.raises(StoreError,match='conflict'):
            preopen.prepare(DAY,publish=True,store=store)
        binding[field]=old


def test_conflict_news_preserves_body_without_old_registry(monkeypatch):
    monkeypatch.setenv('V3_SHARED_A_SHARE_SECURITY_MASTER_ROOT','unused')
    import textwrap
    branch=preopen.CHILD.split("elif a['op'] == 'news':",1)[1].split("else:\n",1)[0]
    scope=dict(a=dict(store='unused',day='20261216',master_run_id=None,signal=None),
        StoreError=ValueError,
        load_verified_a_share_security_master=lambda *a:pytest.fail('old registry used'),
        load_shared_candidate_registry=lambda *a:pytest.fail('old registry used'),
        collect_public_morning_news=lambda day,candidate_registry:dict(
            articles=[dict(body_text='正文')],stock_mentions=[] if candidate_registry is None else ['BAD']))
    # The child branch contains an inner else-free path.
    exec(textwrap.dedent(branch),scope)
    assert scope['result']['status']=='PARTIAL'
    assert scope['result']['payload']['articles'][0]['body_text']=='正文'
    assert 'CANDIDATE_REGISTRY_NOT_READY' in scope['result']['errors']


def test_managed_projection_recovers_only_owned_orphans(tmp_path):
    root=tmp_path/'projection_tmp'
    with preopen.managed_projection(root) as (path,fd):
        assert path.is_dir()
        (path/'selector.parquet').write_bytes(b'partial')
        with pytest.raises(BlockingIOError):
            with preopen.managed_projection(root):
                pass
    assert not path.exists()
    path=root/'w7-projection-active'
    path.mkdir()
    (path/'owner.json').write_text(json.dumps(dict(owner=preopen.PROJECTION_OWNER,uid=__import__('os').getuid())))
    (path/'selector.parquet').write_bytes(b'orphan')
    with preopen.managed_projection(root):
        assert not (path/'selector.parquet').exists()
    path.mkdir()
    (path/'foreign').write_text('keep')
    with pytest.raises(drive.Fault):
        with preopen.managed_projection(root):
            pass
    assert (path/'foreign').read_text()=='keep'
