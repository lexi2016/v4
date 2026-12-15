"""Public A-share title screen. No model, execution or publishing capability."""
import concurrent.futures as cf
import datetime as dt
import hashlib
import re
import time

import requests

CN = 'https://www.cninfo.com.cn'
EM = 'https://np-anotice-stock.eastmoney.com/api/security/ann'
RULES = {
    'INVESTIGATION': r'立案|被调查|调查通知书',
    'SUSPENSION': r'停牌|暂停上市',
    'UNLOCK': r'解禁|限售.{0,22}(上市流通|解除|流通上市)|解除.{0,15}限售',
    'TERMINATION': r'(终止|取消|放弃|中止|撤回).{0,40}(收购|购买资产|重组|股权交易|吸收合并|并购)|(收购|购买资产|重组|吸收合并|并购).{0,35}(终止|撤回|取消)',
}

def ensure(ok, reason):
    if not ok:
        raise ValueError(reason)

def categories(title):
    flat = re.sub(r'<[^>]*>|\s+', '', title)
    return [k for k, pattern in RULES.items() if re.search(pattern, flat)]

def http(url, data=None):
    with requests.request('POST' if data else 'GET', url, data=data, timeout=(.7, 1.3),
                          headers={'User-Agent':'Mozilla/5.0','Referer':CN+'/' if url.startswith(CN+'/') else 'https://data.eastmoney.com/'},
                          allow_redirects=False) as r:
        ensure(r.status_code == 200 and len(r.content) <= 2_000_000, 'response')
        return r.json(), dict(bytes=len(r.content), sha256=hashlib.sha256(r.content).hexdigest())

def registry(names, allow_code_only=False):
    d, pin = http(CN+'/new/data/szse_stock.json')
    out = {}
    for row in d['stockList']:
        c = row['code']
        if c not in names or row['category'] != 'A股':
            continue
        ensure(c not in out and re.fullmatch(r'(?:60[0135]|68[89]|00[0-3]|30\d)\d{3}', c), 'issuer')
        norm = lambda s: re.sub('[-－ ](?:U|W|UW)$','',s)
        if allow_code_only and names[c] and norm(names[c]) != norm(row["zwjc"]):
            continue
        ensure(row["zwjc"] and (allow_code_only or norm(names[c]) == norm(row["zwjc"]))
               and re.fullmatch('[A-Za-z0-9]+', row['orgId']), 'issuer name '+c)
        out[c] = dict(name=row['zwjc'], org=row['orgId'])
    ensure(allow_code_only or out.keys() == names.keys(), 'incomplete registry '+str(names.keys()-out.keys()))
    return dict(issuers=out, source=pin)

def fetch(src, code, issuer, start, end):
    began = time.monotonic()
    hits, ids = [], set()
    if src == 'cn':
        data = dict(pageNum=1,pageSize=30,column='sse' if code.startswith('6') else 'szse',
                    tabName='fulltext',plate='',stock=code+','+issuer['org'],searchkey='',secid='',
                    category='',trade='',seDate=start+'~'+end,sortName='',sortType='',isHLtitle='true')
        d,pin = http(CN+'/new/hisAnnouncement/query',data)
        rows = d['announcements'] or []
        ensure(d['hasMore'] is False and d['totalAnnouncement']==len(rows), 'truncated CN')
    else:
        d,pin = http(EM+'?sr=-1&page_size=50&page_index=1&ann_type=A&stock_list='+code+'&begin_time='+start+'&end_time='+end)
        rows = d['data']['list']
        ensure(d['success']==1 and not d.get('error') and len(rows)==d['data']['total_hits'], 'truncated EM')
    for r in rows:
        if src=='cn':
            ensure(r['secCode']==code and issuer['org']==r['orgId'] and issuer['name']==r['secName'],'wrong CN issuer')
            key,title = r['announcementId'],r['announcementTitle']
            m = re.fullmatch(r'finalpage/(\d{4}-\d\d-\d\d)/(\d+)\.pdf',r['adjunctUrl'],re.I)
            ensure(m and m[2]==key,'bad attachment')
            day,url = m[1],'https://static.cninfo.com.cn/'+r['adjunctUrl']
        else:
            ensure(any(x['stock_code']==code and x['short_name']==issuer['name'] and
                       x['market_code']==('1' if code.startswith('6') else '0') for x in r['codes']), 'wrong EM issuer')
            key,title,day = r['art_code'],r['title'],r['notice_date'][:10]
            ensure(re.fullmatch('AN[0-9]+',key),'bad announcement')
            url = 'https://data.eastmoney.com/notices/detail/'+code+'/'+key+'.html'
        ensure(start<=day<=end and key not in ids and title.strip(),'date/duplicate/blank')
        ids.add(key)
        if tags:=categories(title):
            hits.append(dict(day=day,id=key,title=title,tags=tags,url=url))
    return dict(status='OK',count=len(rows),hits=hits,raw=pin,elapsed=round(time.monotonic()-began,4))

def screen(issuers, day, worker=fetch, budget=2.78, windows=()):
    start = time.monotonic()
    lo = (dt.date.fromisoformat(day)-dt.timedelta(days=7)).isoformat()
    ensure(0<len(issuers)<=14 and all(re.fullmatch(r'(?:60[0135]|68[89]|00[0-3]|30\d)\d{3}', c) for c in issuers),'scope')
    pool=cf.ThreadPoolExecutor(max_workers=8)
    jobs={(code,src):pool.submit(worker,src,code,issuer,lo,day)
          for code,issuer in issuers.items() for src in ('cn','em')}
    done,_=cf.wait(jobs.values(),timeout=max(0,budget-(time.monotonic()-start)))
    pool.shutdown(wait=False,cancel_futures=True)
    results={}
    for code in issuers:
        feeds={}
        for src in ('cn','em'):
            f=jobs[code,src]
            if f not in done:
                feeds[src]=dict(status='TIMEOUT')
            elif f.exception():
                feeds[src]=dict(status='ERROR',reason=type(f.exception()).__name__+' '+str(f.exception())[:90])
            else:
                feeds[src]=f.result()
        good=[s for s in feeds if feeds[s]['status']=='OK']
        flags=sorted({t for s in good for r in feeds[s]['hits'] for t in r['tags']})
        carry=[w for w in windows if w['code']==code and w['name']==issuers[code]['name'] and w['start']<=day<=w['end']]
        verdict='VETO' if flags else 'WATCH' if carry else 'NO_TITLE_HIT' if len(good)==2 else 'UNKNOWN'
        if carry:flags.append('REDUCTION_PLAN_WINDOW_RECHECK')
        results[code]=dict(state=verdict,windows=carry,
                           flags=flags,source=good[0] if good else None,feeds=feeds)
    return dict(day=day,window_start=lo,elapsed_s=round(time.monotonic()-start,4),rows=results)
