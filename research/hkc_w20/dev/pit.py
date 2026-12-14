"""R08A archive is data only. Rebuild as-of selections without running bundled code."""
import csv
import datetime as dt
import hashlib
import io
from collections import Counter, defaultdict
from decimal import Decimal
from zipfile import ZipFile

ZIP_SHA = 'be2f5eadad9c1f086792c8cfabf3d2728c265bff79438bfeb13bd4aa8faef368'
PROFIT = 'profit_attributable_to_owners'
CASH = 'net_cash_from_operating_activities'


def read(path):
    assert hashlib.sha256(path.read_bytes()).hexdigest() == ZIP_SHA
    with ZipFile(path) as z:
        files = {name: digest for digest, name in
                 (line.split() for line in z.read('MANIFEST.sha256').decode().splitlines())}
        assert len(z.namelist()) == 4 and len(files) == 3
        for name, pin in files.items():
            assert hashlib.sha256(z.read(name)).hexdigest() == pin

        def rows(name):
            return list(csv.DictReader(io.StringIO(z.read(name).decode('utf-8-sig'))))
        facts = rows('pit_fundamentals_156.csv')
        signals = rows('pit_signal_coverage_338.csv')
    assert len(facts) == 2586 and len(signals) == 338
    return facts, signals


def prepare(facts):
    docs = set()
    data = defaultdict(list)
    for r in facts:
        assert r['code'].startswith('HK.') and r['period_end'] <= '2021-12-31'
        if r['pit_status'] == 'PIT_UNVERIFIED / UNKNOWN':
            continue
        assert r['pit_status'] in ('VERIFIED', 'VERIFIED_PARTIAL_NO_OCF')
        pub = dt.datetime.fromisoformat(r['publication_ts_HKT'])
        d = dt.date.fromisoformat(r['available_trade_date'])
        assert dt.date.fromisoformat(r['period_end']) < pub.date() <= d
        assert pub.date().year <= 2021 and (pub.hour < 9 or pub.date() < d)
        assert r['doc_id'] and r['doc_id'] not in docs
        assert r['source_url'].startswith('https://www1.hkexnews.hk/')
        assert Decimal(r[PROFIT]).is_finite()
        assert bool(r[CASH]) == (r['pit_status'] == 'VERIFIED')
        if r[CASH]:
            assert Decimal(r[CASH]).is_finite()
        docs.add(r['doc_id'])
        data[r['code']].append(r)
    assert len(docs) == 1973 and len(data) == 156
    return data


def latest(rows, day, formal=False, complete=False):
    candidates = (r for r in rows if r['available_trade_date'] <= day
                  and r['publication_ts_HKT'][:10] <= day
                  and (not formal or r['period_type'] in ('FY', 'H1'))
                  and (not complete or r[CASH]))
    return max(candidates, key=lambda r: (r['period_end'], r['available_trade_date'],
                                         r['publication_ts_HKT']), default=None)


def screen(ev, path):
    facts, mapping = read(path)
    data = prepare(facts)
    ref = {r['signal']: r for r in mapping}
    rows = []
    keys = set()
    for s in ev[ev.P0_id <= 1].itertuples():
        check = ref[s.signal]
        assert (check['code'], check['signal_date'], check['P0']) == (s.code, s.date, s.P0)
        group = data[s.code]
        assert latest(group, s.date, complete=True)['doc_id'] == check['doc_id']
        current = latest(group, s.date)
        formal = latest(group, s.date, formal=True)
        keys.add(s.signal)
        for tag, value in [('F1', current), ('F2a', current), ('F2b', formal)]:
            status = 'UNKNOWN'
            if value and (tag == 'F1' or value[CASH]):
                ok = Decimal(value[PROFIT]) > 0 and (tag == 'F1' or Decimal(value[CASH]) > 0)
                status = 'PASS' if ok else 'FAIL'
            r = dict(signal=s.signal, t=s.t, date=s.date, code=s.code, P0=s.P0, tag=tag,
                     decision=status, upstream_doc=check['doc_id'])
            for field in ['period_type', 'period_end', 'publication_ts_HKT', 'available_trade_date',
                          'doc_id', 'currency', PROFIT, CASH, 'pit_status', 'source_url']:
                r[field] = value[field] if value else ''
            rows.append(r)
    assert keys == set(ref) and len(keys) == 338 and len(rows) == 1014
    assert len({r['code'] for r in rows}) == 156
    print(Counter((r['tag'], r['decision']) for r in rows))
    return rows
