"""Read only the frozen 041 C cohort and the separate 040 observation. No target labels."""
import hashlib
import io
import json
import os
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from binding import (PACK, ROOT, S, checked, definitions, digest, quotes, read)
from patterns import original
from second import KEY

LOCK = '02366eac0efd1894be5771ce8bf6eed5bd727953f92a552b0071d2447f6d164e'
COHORT = '79ecb626b29354892930e780ff2828d422c641d96bf5d29aaaffdb1cd5745790'
EXTRA = '868f2783595b27a8705b88423eb630949aec6cdba6f5ccee3dd1aa1eb900b8b4'
QUERY = '0c7fe50cd1d3c05dbbdddc2f921e785a9479653c97fbdb1eb1085a28f7bb8a4a'
SOURCES = '890f2cc26bc8663b344fc924369128c4d27733f2ebaa167345761bf14d2f7123'
GEN = '6ce49a674f461c389108ab85af8ff4158d28feb88f0e0cd967a7b513a78d9b7f'
U = Path(os.environ['U'])
V = Path(os.environ['I']) / 'audit/v2'
Y = Path(os.environ['Y'])


def sources():
    checked(Path(__file__).with_name('C_SCREEN.md'), LOCK)
    pins = json.loads(checked(V/'sources.json', SOURCES))

    def pinned(suffix):
        path, = [x for x in pins if x.endswith(suffix)]
        assert digest(path) == pins[path]
        return Path(path)

    cal = read(pinned('/contracts/trading_calendar_2026.json'))
    days = [d for d in pd.bdate_range('2026-01-01','2026-12-14').strftime('%Y%m%d')
            if d not in cal['known_non_trading_dates']]
    return days, pinned, pins


def cohort():
    z = pd.read_csv(io.BytesIO(checked(U/'replay.csv', COHORT)), dtype={'signal_date': str})
    z = z[z.single & z.C].copy()
    obs = pd.read_csv(io.BytesIO(checked(ROOT['X']/'BCD-20261214.csv', EXTRA)))
    obs = obs[obs.C].rename(columns={'code':'ts_code', 'ref':'anchor','p':'corr_p','v':'corr_v'})
    obs['signal_date'] = '20261214'
    assert (len(z), z.signal_date.nunique(), len(obs)) == (1692,21,142)
    q = pd.concat([z,obs], ignore_index=True)[KEY + ['name','corr_p','corr_v','anchor']]
    assert not q.duplicated(KEY).any() and q.ts_code.str.endswith(('.SZ','.SH')).all()
    assert q.corr_p.ge(.80).all() and q.corr_v.ge(.50).all()
    q.anchor = q.anchor.astype(int).astype(str)
    assert q.anchor.lt(q.signal_date).all()
    return q, obs


def prepare(canary=False):
    days, pinned, pins = sources()
    q, obs = cohort()
    dates = sorted(q.signal_date.unique())
    assert dates == days[-22:] and dates[0] == '20261113'
    if canary:
        q = q.groupby('signal_date').head(3)
    pool = set(q.ts_code)
    manifest = read(pinned('candidate_receipt.json'))
    assert manifest['generation_id'] == GEN
    reader = pinned('/ops/research_panel_logical.py')
    assert digest(reader) == manifest['logical_reader_sha256']
    sys.path.insert(0,str(reader.parent.parent))
    from ops import research_panel_logical as logical
    assert Path(logical.__file__).resolve() == reader.resolve()
    last = json.loads(checked(ROOT['O']/'HTFZ_040_RECEIPT.json',
                              '199f5827966273d2b0de88c46b014c0166b9f84f8ae9dee1a36ad8d5654bba2b'))
    # Bind only 041's pure readers by hash. Its signal driver is never invoked.
    ns = dict(globals(), logical=logical, last=last, days=days, dates=dates[:-1],
              manifest=manifest, pins=pins)
    definitions(checked(U/'visible.query.txt', QUERY).decode(), ['panel','deltas','daily_bars'], ns)
    fields = ['close','W','Y','vr5','vr20']
    p = ns['panel'](pool)
    p = p[p.single].reset_index().rename(columns={'trade_date':'signal_date'})
    p = pd.concat([p[KEY+fields],obs[KEY+fields]],ignore_index=True)
    q = q.merge(p, on=KEY, how='left', validate='one_to_one', indicator=True)
    assert q._merge.eq('both').all()
    bars, hashes = ns['daily_bars'](pool)
    extra_day = dates[-1]
    assert PACK[extra_day] == pins[read(S/'receipts/a_sync_authority/official_daily'/
                                         extra_day/'input.json')['package']['path']]
    bars = pd.concat([bars, quotes(extra_day,pool)],ignore_index=True)
    assert bars.day.max() == extra_day and not bars.duplicated(['code','day']).any()
    assert set(bars.code) <= pool
    return q.drop(columns='_merge'), bars, days, hashes | {extra_day: PACK[extra_day]}


def enrich(bars):
    # The signed function uses only the raw bars provided here.
    ns = original('20261214')
    ns['packages'] = lambda universe: bars['code day prev o h l c v m'.split()].itertuples(
        index=False,name=None)
    return ns['enrich'](set(bars.code))
