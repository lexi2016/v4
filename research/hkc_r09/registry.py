"""Only HK administrative records, not OHLCV. R08 locks apply to this card date alone."""
import csv
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path


def registry(old, calendar, dest):
    frozen = dict(line.split('  ',1)[::-1] for line in (old/'manifest.sha256').read_text().splitlines())

    def read(key):
        b = (old/(key+'.json')).read_bytes()
        assert hashlib.sha256(b).hexdigest() == frozen['evidence/'+key+'.json']
        return json.loads(b)

    ipo = read('ipo')
    names = read('hkex')['mapping']
    alias = read('alias')
    assert set(ipo) == set(names) and len(ipo) == 99
    sfc = {}
    for code, day, _, url in read('sfc')['matches']:
        sfc.setdefault(code, []).append((day,url))
    assert set(sfc) == {'01440','02225'}
    ends = dict(zip('03881 06675 02335 06067 02635 02661 01956 09630 03661 06106'.split(),
                    '18 16 23 22 22 23 26 25 25 24'.split(), strict=True))
    days = [d for d in json.loads(calendar.read_bytes())['session_dates'] if '2026-01-01'<=d<='2026-12-11']
    assert len(days)==234 and sorted(set(days))==days
    result = []
    for code in sorted([*ipo, alias['code']]):
        temporary = code == alias['code']
        issuer = alias['parent'] if temporary else code
        n = sum(day >= ipo[issuer] for day in days)
        tier = 'TEMP' if temporary else ('180+' if n>=180 else '114-179' if n>=114 else '60-113' if n>=60 else '<60')
        action, dates, urls = 'UNKNOWN', '', []
        if issuer in sfc:
            action = 'X_SFC'
            dates = '|'.join(x[0] for x in sfc[issuer])
            urls = [x[1] for x in sfc[issuer]] + ([alias['url']] if temporary else [])
        elif code in ends:
            item = read('locks/'+code)
            assert item['code']==code and item['ipo']==ipo[code]
            action = 'X_LOCK_'+str(item['anniversary'][0])+'M'
            dates = '2026-12-'+ends[code]
            urls = [item['pdfs'][0]['url']]
        elif code=='02272':
            urls = [read('locks/'+code)['pdfs'][0]['url']]
        result.append(dict(code='HK.'+code, issuer='HK.'+issuer, name=names[issuer]['n'],
                           listing_date='' if temporary else ipo[issuer], max_sessions_2026='' if temporary else n,
                           calendar_tier=tier, QFQ='NOT_READ', B1='UNKNOWN', super_B1='UNKNOWN', B3='UNKNOWN',
                           status=action, notice_or_lock_end=dates, official_links='|'.join(urls)))
    assert len(result)==100 and sum(r['status'].startswith('X') for r in result)==13
    with (dest/'top100.csv').open('w',encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=result[0])
        w.writeheader()
        w.writerows(result)
    return dict(tiers=Counter(r['calendar_tier'] for r in result),
                status=Counter(r['status'] for r in result), first_of_180=days[-180],
                calendar_sha256=hashlib.sha256(calendar.read_bytes()).hexdigest())


def inventory(db):
    assert db.parts[-2:] == ('hk_isolated','hk_isolated_index.sqlite')
    assert db.resolve()==db and not any(Path(str(db)+ext).exists() for ext in ('-wal','-journal'))
    stat = db.stat()
    con = sqlite3.connect(db.as_uri()+'?mode=ro&immutable=1', uri=True)
    try:
        con.execute('PRAGMA query_only=ON')
        assert con.execute('SELECT name FROM sqlite_master WHERE type="table"').fetchall()==[('hk_isolated_index',)]
        fields = [r[1] for r in con.execute('PRAGMA table_info(hk_isolated_index)')]
        counts = con.execute("""SELECT reason,count(*),sum(json_array_length(stock_codes)=0),
            sum(json_array_length(stock_codes)=1),sum(json_array_length(stock_codes)>1)
            FROM hk_isolated_index GROUP BY reason""").fetchall()
        symbols = con.execute("""SELECT count(distinct value),sum(length(value)!=5)
            FROM hk_isolated_index,json_each(stock_codes) WHERE reason NOT LIKE 'CONFLICT%'""").fetchone()
    finally:
        con.close()
    assert db.stat().st_mtime_ns == stat.st_mtime_ns and symbols[1]==0
    return dict(fields=fields, reasons_total_empty_single_multi=counts, nonconflict_symbols=symbols[0],
                db_bytes=stat.st_size, db_mtime_ns=stat.st_mtime_ns, admitted=0)


if __name__ == '__main__':
    old, calendar, dest, db = map(Path, sys.argv[1:])
    result = dict(card=registry(old,calendar,dest), hk_index=inventory(db))
    (dest/'registry.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(result)
