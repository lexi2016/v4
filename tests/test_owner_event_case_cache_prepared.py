import datetime as dt

import pytest

from domains.research_event_case_cache import EventCaseCache


def test_prepared_group_reuse_preserves_results_and_fingerprints(tmp_path):
    first_day = dt.date(2023, 1, 1)
    calendar = [(first_day + dt.timedelta(days=i)).isoformat() for i in range(276)]
    rows = [{'date': day, 'close': 10 + i / 25} for i, day in enumerate(calendar)
            if i not in (253, 264)]
    rows[9]['close'] = None
    rows[18]['close'] = float('nan')
    rows[29]['close'] = -3
    asof = calendar[271]
    groups = ([], [calendar[253], calendar[263], calendar[270]], [calendar[263], asof])
    identity = dict(symbol='000001.SZ', market='SZ', source_authority={'reader': 'bound'},
                    basis={'price': 'QFQ_ASOF'}, rule_sha256='a' * 64, formula_sha256='b' * 64)
    reference_input = [dict(row) for row in rows]
    old = EventCaseCache(tmp_path / 'separate.sqlite3')
    candidate = EventCaseCache(tmp_path / 'prepared.sqlite3')
    try:
        prepared = candidate.prepare(close_rows=rows, calendar=calendar, asof=asof,
                                     event_dates={day for group in groups for day in group})
        rows[20]['close'] = -100
        rows[-2]['close'] = 100
        with pytest.raises(TypeError):
            prepared.rows[0]['close'] = 100
        for _ in range(2):  # check first insertion and subsequent cache hits
            for events in groups:
                before = old.build(identity=identity, event_dates=events, close_rows=reference_input,
                                   calendar=calendar, asof=asof)
                after = candidate.build_prepared(identity=identity, event_dates=events, prepared=prepared)
                assert before == after
        with pytest.raises(ValueError, match='INVALID_EVENT_DATES'):
            candidate.build_prepared(identity=identity, event_dates=[calendar[255]], prepared=prepared)
        with pytest.raises(ValueError, match='INVALID_EVENT_DATES'):
            candidate.build_prepared(identity=identity, event_dates=[asof, asof], prepared=prepared)
    finally:
        old.close()
        candidate.close()
