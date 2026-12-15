"""All-A announcement observations. Publication clocks and date-only evidence stay separate."""
from datetime import datetime, time
from concurrent.futures import ThreadPoolExecutor
import math
import time as monotime
import re

from .drive import TZ, now, require
from .notices import EM, CN, request, reason

A_CODE = re.compile(r'(?:00|30|60|68|92|43|83|87|88)\d{4}')


def display_time(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:[:.]\d{1,6})?', value):
        return None
    try:
        return datetime.fromisoformat(value[:19] + value[19:].replace(':', '.')).replace(tzinfo=TZ)
    except ValueError:
        return None


def eastmoney(day, prior, fetch=request, clock=now, deadline=None):
    start = datetime.combine(prior, time(15), TZ)
    limits = [datetime.combine(day, time(8), TZ), datetime.combine(day, time(8,30), TZ)]
    rows, total = {}, None
    for page in range(1, 151):
        if deadline is not None:
            require(monotime.monotonic() < deadline, 'EM_DEADLINE')
        data = fetch(EM, params=dict(sr=-1, page_size=100, page_index=page, ann_type='A',
                     client_source='web', begin_time=str(prior), end_time=str(day)), timeout=3).json()['data']
        seen = clock()
        require(prior <= seen.date() <= day, 'OBSERVATION_DATE')
        require(int(data['page_index']) == page, 'EM_PAGE')
        size = int(data['total_hits'])
        require(total is None or size == total, 'EM_TOTAL_CHANGED')
        total = size
        for x in data['list']:
            key = x['art_code']
            require(re.fullmatch(r'AN\d+', key) and key not in rows, 'EM_DUPLICATE')
            codes = sorted({z['stock_code'] for z in x.get('codes', [])
                            if A_CODE.fullmatch(z.get('stock_code', ''))})
            stamp = display_time(x.get('display_time'))
            names={z['stock_code']:z.get('short_name','') for z in x.get('codes', [])
                   if A_CODE.fullmatch(z.get('stock_code', ''))}
            rows[key] = dict(article_id=key, title=x['title'], codes=codes, names=names,
                display_at=stamp.isoformat() if stamp else None, observed_at=seen.isoformat(),
                notice_date=x.get('notice_date', '')[:10],
                source_url='https://pdf.dfcfw.com/pdf/H2_' + key + '_1.pdf',
                published_by_0800=bool(stamp and start <= stamp <= limits[0]),
                published_by_0830=bool(stamp and start <= stamp <= limits[1]),
                observed_by_0800=seen <= limits[0], observed_by_0830=seen <= limits[1],
                available_0800=bool(stamp and start <= stamp <= seen <= limits[0]),
                available_0830=bool(stamp and start <= stamp <= seen <= limits[1]))
        if len(rows) >= total:
            require(len(rows) == total, 'EM_COVERAGE')
            return [x for x in rows.values() if x['codes']], dict(pages=page, total=total, complete=True)
    raise ValueError('EM_TRUNCATED')


def cninfo(day, prior, fetch=request, deadline=None):
    def page(number):
        if deadline is not None:
            require(monotime.monotonic() < deadline, 'CN_DEADLINE')
        return fetch(CN+'hisAnnouncement/query', data=dict(column='szse', pageNum=number,
                     pageSize=30, tabName='fulltext', seDate=f'{prior}~{day}',
                     isHLtitle='false'), timeout=3).json()
    first=page(1)
    n=int(first['totalRecordNum'])
    first_rows=first['announcements'] or []
    require(n == 0 or first_rows, 'CN_EMPTY_PAGE')
    pages=math.ceil(n/len(first_rows)) if first_rows else 1
    require(pages<=150, 'CN_TRUNCATED')
    rows,unique={},set()
    def consume(data, number):
        require(int(data['totalRecordNum'])==n and bool(data['hasMore'])==(number<pages), 'CN_PAGE')
        for x in data['announcements'] or []:
            code=x['secCode']
            stamp=datetime.fromtimestamp(x['announcementTime']/1000, TZ).date()
            require(prior<=stamp<=day and re.fullmatch(r'finalpage/[0-9-]+/\d+\.pdf',
                    x['adjunctUrl'], re.I), 'CN_ITEM')
            identity=(code,x['adjunctUrl'])
            require(identity not in unique, 'CN_DUPLICATE')
            unique.add(identity)
            if A_CODE.fullmatch(code):
                rows.setdefault((code,str(stamp)), []).append(dict(
                    title=x['announcementTitle'], name=x.get('secName',''),
                    source_url='https://static.cninfo.com.cn/'+x['adjunctUrl']))
    consume(first,1)
    with ThreadPoolExecutor(max_workers=4) as executor:
        for start in range(2,pages+1,4):
            numbers=list(range(start,min(start+4,pages+1)))
            for number,data in zip(numbers,executor.map(page,numbers)):
                consume(data,number)
    require(len(unique)==n, 'CN_COVERAGE')
    return rows


def title_key(title, name=''):
    title = re.sub(r'<[^>]*>', '', title).strip()
    if name and (title.startswith(name + ':') or title.startswith(name + '：')):
        title = title[len(name)+1:]
    return re.sub(r'[\s:：()（）]', '', title)


def collect(day, prior, observed, clock=now, night_cache=None, em_budget=18, cn_budget=35):
    require(prior < day and prior <= observed.date() <= day and observed.tzinfo is not None,
            'OBSERVATION_DATE')
    em_error = cn_error = None
    try:
        rows, stats = eastmoney(day, prior, clock=clock, deadline=monotime.monotonic()+em_budget)
    except Exception as e:
        rows, stats, em_error = [], {}, reason(e)
    cached = {}
    if night_cache is not None:
        # Reuse only a previously observed identical EM article and identical issuer/title/date.
        for snapshot in night_cache:
            for old in snapshot['rows']:
                key=(old['article_id'],old['title'],old['notice_date'],old.get('display_at'))
                cached.setdefault(key, []).append(old)
        cn, cn_error = {}, None
    else:
        try:
            cn = cninfo(day, prior, deadline=monotime.monotonic()+cn_budget)
        except Exception as e:
            cn, cn_error = {}, reason(e)
    matched = set()
    for row in rows:
        matches = []
        if night_cache is not None:
            for old in cached.get((row['article_id'],row['title'],row['notice_date'],row.get('display_at')), []):
                if old.get('names') != row.get('names') or old.get('codes') != row.get('codes'):
                    continue
                for match in old.get('cninfo_matches', []):
                    if match not in matches:
                        matches.append(match)
            row['cninfo_state'] = 'CACHED_MATCH' if matches else 'NOT_REFRESHED'
        else:
            for code in row['codes']:
                for v in cn.get((code,row['notice_date']), []):
                    if (not row['names'].get(code) or row['names'][code]==v['name']) and \
                       title_key(v['title']) == title_key(row['title'], row['names'].get(code) or v['name']):
                        matches.append(dict(code=code, source_url=v['source_url'], title=v['title']))
                        matched.add((code, v['source_url']))
            row['cninfo_state'] = 'MATCHED' if matches else 'NO_MATCH'
        row['cninfo_matches'] = matches
        row['causality'] = 'CANNOT_CONFIRM'
    cn_only = [dict(code=c, notice_date=d, **v) for (c,d), group in cn.items() for v in group
               if (c, v['source_url']) not in matched]
    cn_count=sum(len(group) for group in cn.values()) if night_cache is None else None
    complete=bool(stats.get('complete') and stats.get('total',0)>0 and rows and cn_count)
    status=('CACHED' if night_cache is not None and not em_error and rows else
            'OBSERVED' if complete and not em_error and not cn_error else 'PARTIAL')
    return dict(trade_date=str(day), prior_trade_date=str(prior), observed_at=observed.isoformat(),
                completed_at=clock().isoformat(), eastmoney=stats, eastmoney_error=em_error,
                cninfo_error=cn_error, cninfo_count=cn_count,
                cninfo_mode='NIGHT_CACHE' if night_cache is not None else 'FRESH',
                status=status,
                rows=rows, cninfo_only=cn_only,
                source_note='东财展示时间用于截止判断；巨潮日期和标题仅作公告印证，因果未核。')
