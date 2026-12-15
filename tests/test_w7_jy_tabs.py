from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ops.w7_mac import drive, jy, run

DAY = date(2026, 12, 14)


def row(code='600156', name='甲股', summary='公开摘要', **kw):
    return dict(code=code, name=name, summary=summary, time='14:30',
                url=jy.SITE+'/a/abc123', **kw)


def page():
    return dict(day=str(DAY), field_seen=True,
                manual=dict(count=1, observed_at='2026-12-14T06:30:00Z', rows=[row(summary='人工摘要')]),
                ai=dict(counts=[1, 1], observed_at='2026-12-14T06:30:00Z', rows=[row(summary='AI摘要'),
                    row('000001', '乙股'),]))


def test_two_tabs_preserve_evidence_and_manual_precedence():
    status, found, stats = jy.parse_tabs(page(), DAY, {'600156': dict(name='甲股')})
    assert status == 'OK'
    assert found['600156']['driver_source'] == 'JYGS_ACTION_MANUAL'
    assert found['600156']['driver_fact'] == '人工摘要'
    assert len(stats['evidence']['ai']) == 2
    assert stats['tabs']['ai']['complete']


def test_empty_gap_duplicates_and_link():
    p = page()
    p['manual']['rows'] = []
    p['manual']['count'] = 0
    p['ai'] = dict(counts=[0, 0], rows=[])
    assert jy.parse_tabs(p, DAY, {})[0] == 'JYGS_EMPTY'
    p = page()
    p['manual']['rows'][0]['url'] = ''
    p['ai']['rows'].append(p['ai']['rows'][0])
    p['ai']['counts'] = [1, 4]
    status, found, stats = jy.parse_tabs(p, DAY, {'600156': dict(name='甲股')})
    assert status == 'JYGS_COUNT_GAP'
    assert found['600156']['driver_source'] == 'JYGS_ACTION_AI'
    assert stats['tabs']['manual']['invalid'] == 1
    assert stats['tabs']['ai']['duplicates'] == 1
    assert stats['tabs']['ai']['expected'] == 5


def test_date_time_and_identity():
    p = page()
    p['day'] = '2026-12-15'
    with pytest.raises(drive.Fault, match='DATE_UNKNOWN'):
        jy.parse_tabs(p, DAY, {})
    p = page()
    p['manual']['rows'][0]['time'] = ''
    status, found, stats = jy.parse_tabs(p, DAY, {'600156': dict(name='其他')})
    assert status == 'OK' and not found
    assert stats['tabs']['manual']['missing_display_time'] == 1


@pytest.mark.parametrize('state', ['JYGS_AUTH_401', 'JYGS_NO_FIELD', 'JYGS_BROWSER_OFF'])
def test_browser_status_is_not_auth_inference(state):
    with patch.object(jy.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=state)):
        assert jy.browser(DAY, {}) == (state, {}, {})


def test_merge_keeps_manual_over_ai():
    old = dict(code='600156', name='甲股', driver_source='JYGS_ACTION_MANUAL',
               driver_fact='人工', source_url=jy.SITE+'/a/abc', evidence_type='SOURCE_ATTRIBUTION')
    obj = dict(trade_date=str(DAY), rows=[dict(code='600156', name='甲股',
               driver_source='JYGS_ACTION_AI', driver_fact='AI')])
    run.merge_pm(obj, dict(trade_date=str(DAY), slot='1630', producer='MAC_POSTMARKET', rows=[old]))
    assert obj['rows'][0]['driver_fact'] == '人工'
