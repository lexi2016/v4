import os
from datetime import date, datetime, timedelta

import pytest

from ops.v5_126_board_dryrun import (
    EvidenceGap,
    board_snapshot,
    canonical,
    conclusive_and,
    conclusive_or,
    guard_date,
    sha,
    static_stage,
)


def test_partial_risk_inputs_only_pass_when_guard_can_be_disproved():
    assert conclusive_and(None, False, True) is False
    assert conclusive_and(None, True, True) is None
    assert conclusive_or(None, True) is True
    assert conclusive_or(None, False) is None


def test_a1_a2_are_disjoint_and_prior_limit_requires_positive_evidence():
    day = date(2026, 12, 4)
    earlier = [date(2026, 12, n) for n in (3, 2, 1)] + [date(2026, 11, 30)]
    anchor = day - timedelta(days=28)
    a1, a2, unknown, st = (f'60000{i}.SH' for i in range(1, 5))
    names = {a1: '甲公司', a2: '乙公司', unknown: '丙公司', st: '*ST丁'}
    news = {key: {'name': name, 'news_supported': True} for key, name in names.items()}
    bars = {d: {key: dict(open=10, high=10.1, low=9.99, close=10, pre_close=10, volume=100)
                for key in names} for d in earlier}
    bars[day] = {key: dict(open=10.5, high=11, low=10.4, close=11, pre_close=10, volume=200)
                 for key in names}
    bars[day][a1].update(high=11.1, close=10.9)
    bars[day][st].update(high=11.1, close=10.9)
    recap = {a2: dict(name=names[a2], close=11, consecutive=1, board_type='换手板')}
    results = {key: row for key, row in zip(
        names, static_stage(news, day, {}, earlier, anchor, recap, bars, names), strict=True
    )}
    assert results[a1]['stage_a_pool'] == 'A1'
    assert results[a2]['stage_a_pool'] == 'A2'
    assert results[unknown]['stage_a_pool'] is None
    assert 'PRIOR_LIMIT_STATUS_UNVERIFIED_OR_CONFLICT' in results[unknown]['stage_a_drop_reasons']
    assert results[st]['stage_a_pool'] is None
    assert 'ST_OR_DELIST' in results[st]['stage_a_drop_reasons']


def test_sealed_scope_rejected():
    for n in range(23, 28):
        try:
            guard_date(date(2026, 11, n))
        except EvidenceGap as error:
            assert str(error) == 'SEALED_DATE_REJECTED'
        else:
            raise AssertionError('sealed date admitted')


def clock(hhmmss):
    return datetime.fromisoformat(f'2026-12-08T{hhmmss}+08:00')


def write_board_slot(root, published_at, receipt_mtime):
    key='20261208'
    run_id='clock-test'
    run=f'morning_news/runs/{key}/{run_id}'
    group=root/run
    group.mkdir(parents=True)
    refs={f'{kind}_relative':f'{run}/{kind}.json' for kind in ('payload','manifest','receipt')}
    scope=dict(schema_version='v3_shared_data.morning_news.v1',trade_date=key,article_count=3,
               orders_sent=False,production_allowed=False,buy_gate_updated=False,run_id=run_id)
    categories=('开盘必读','盘前纪要','盘前解读')
    original='a'*64
    rows=[dict(url=f'https://www.jiuyangongshe.com/a/clock{i}',category=category,title=category,
               fetched_at=clock('08:30:16').isoformat(),body_text='x'*300,body_status='ARTICLE_BODY_READ',
               capture_time_evidence_sha256=original,capture_time_source='SUCCESSFUL_ARTICLE_RESPONSE_BODY_READ')
          for i,category in enumerate(categories)]
    payload=dict(scope,status='MORNING_NEWS_READY',source_mode='PUBLIC_HTML_SINGLE_OWNER',articles=rows,
                 source_hashes={row['url']:original for row in rows})
    payload_sha=sha(canonical(payload))
    manifest=dict(scope,payload_relative=refs['payload_relative'],payload_sha256=payload_sha)
    receipt=dict(manifest,**{k:v for k,v in refs.items() if k!='payload_relative'},
                 status='MORNING_NEWS_READY',manifest_sha256=sha(canonical(manifest)))
    if published_at is not None:
        receipt['published_at']=clock(published_at).isoformat()
    for kind,value,observed in [('payload',payload,'08:30:17'),('manifest',manifest,'08:30:18'),
                                ('receipt',receipt,receipt_mtime)]:
        path=group/f'{kind}.json'
        path.write_bytes(canonical(value))
        observed_seconds=clock(observed).timestamp()
        os.utime(path,(observed_seconds,observed_seconds))
    entry=dict(refs,trade_date=key,run_id=run_id,payload_sha256=payload_sha)
    (root/'morning_news/latest.json').write_bytes(canonical({'entries':{key:entry}}))


@pytest.mark.parametrize(('published_at','receipt_mtime'),[
    ('08:40:01','08:40:02'),
    ('08:30:19','08:40:00'),
    (None,'08:40:01'),
])
def test_board_rejects_early_capture_with_late_publication(tmp_path,published_at,receipt_mtime):
    write_board_slot(tmp_path,published_at,receipt_mtime)
    with pytest.raises(EvidenceGap,match='BOARD_LATE_PUBLICATION'):
        board_snapshot(tmp_path,date(2026,12,8),clock('08:40:00'))


@pytest.mark.parametrize(('published_at','basis'),[
    ('08:30:19','OWNER_RECEIPT_PUBLISHED_AT'),
    (None,'LEGACY_OWNER_RECEIPT_PRESERVED_MTIME'),
])
def test_board_admits_and_reports_strictly_early_ready_slot(tmp_path,published_at,basis):
    write_board_slot(tmp_path,published_at,'08:30:20')
    articles,proof=board_snapshot(tmp_path,date(2026,12,8),clock('08:40:00'))
    assert len(articles)==3
    assert proof['ready_at_cst']==clock('08:30:20').isoformat()
    assert proof['publication_clock_basis']==basis


def test_board_rejects_capture_after_declared_publication(tmp_path):
    write_board_slot(tmp_path,'08:30:15','08:30:20')
    with pytest.raises(EvidenceGap,match='BOARD_CAPTURE_AFTER_PUBLICATION'):
        board_snapshot(tmp_path,date(2026,12,8),clock('08:40:00'))
