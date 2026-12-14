"""A-share issuer evidence. Midnight notice dates and storageTime are not release clocks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import re
import subprocess
import requests
from .drive import TZ, require, Fault, digest, now

CN = 'https://www.cninfo.com.cn/new/'
EM = 'https://np-anotice-stock.eastmoney.com/api/security/ann'
PDF_JS = '''ObjC.import("Foundation"); ObjC.import("PDFKit");
let p=$.PDFDocument.alloc.initWithData($.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile);
ObjC.unwrap(p.string)'''


def request(url, *, timeout=2, **kw):
    r = requests.request('POST' if 'data' in kw else 'GET', url, timeout=timeout,
                         allow_redirects=False, **kw)
    require(r.status_code==200, 'SOURCE_HTTP_'+str(r.status_code))
    return r


def issuers():
    a = request(CN+'data/szse_stock.json').json()['stockList']
    return {x['code']:x['orgId'] for x in a if x['category']=='A股'}


def cn_list(code, ids, start, end):
    return cn_group([code],ids,start,end)[code]


def cn_group(codes, ids, start, end):
    require(all(c in ids for c in codes), 'NO_ORG')
    stocks = ';'.join(c+','+ids[c] for c in codes)
    out = []
    for i in range(1,21):
        j = request(CN+'hisAnnouncement/query',data=dict(stock=stocks,
                    column='sse' if codes[0][0]=='6' else 'szse',pageNum=i,pageSize=30,
                    tabName='fulltext',seDate=f'{start}~{end}',isHLtitle='true')).json()
        for x in j['announcements'] or []:
            code=x['secCode']
            require(code in codes and x['orgId']==ids[code], 'CN_ISSUER')
            day = datetime.fromtimestamp(x['announcementTime']/1000,TZ).date()
            require(start<=day<=end and re.fullmatch(r'finalpage/[0-9-]+/\d+\.pdf',x['adjunctUrl'],re.I), 'CN_ITEM')
            out.append(dict(code=code,title=x['announcementTitle'],notice_date=str(day),
                            source_url='https://static.cninfo.com.cn/'+x['adjunctUrl']))
        if not j['hasMore']:
            require(len({v['source_url'] for v in out})==len(out)==j['totalRecordNum'], 'CN_COVERAGE')
            return {c:[v for v in out if v['code']==c] for c in codes}
    raise Fault('CN_TRUNCATED')


def smoke(day):
    ids = issuers()
    rows = cn_list('600156',ids,day-timedelta(days=90),day)
    require(rows, 'EMPTY_600156')
    return ids,dict(code='600156',orgId=ids['600156'],count=len(rows),sample=rows[0]['source_url'])


def em_list(code, start, end):
    rows = []
    for i in range(1,16):
        j = request(EM,params=dict(sr=-1,page_size=100,page_index=i,ann_type='A',stock_list=code,
                    client_source='web',begin_time=str(start),end_time=str(end))).json()['data']
        require(int(j['page_index'])==i,'EM_PAGE')
        for x in j['list']:
            require(code in {a['stock_code'] for a in x['codes']} and
                    re.fullmatch(r'AN\d+',x['art_code']), 'EM_ISSUER')
            stamp = x.get('display_time') or ''
            # Keep milliseconds at the inclusive boundary. Date-only rows never qualify.
            dt = None
            if re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:[:.]\d{1,6})?',stamp):
                dt = datetime.fromisoformat(stamp[:19]+stamp[19:].replace(':','.')).replace(tzinfo=TZ)
            rows.append(dict(title=x['title'],time=dt,notice_date=x['notice_date'][:10],
                             source_url='https://pdf.dfcfw.com/pdf/H2_'+x['art_code']+'_1.pdf'))
        if len(rows)>=int(j['total_hits']):
            require(len({x['source_url'] for x in rows})==len(rows)==int(j['total_hits']), 'EM_COVERAGE')
            return rows
    raise Fault('EM_TRUNCATED')


def ranges(text, day):
    compact = re.sub(r'\s+','',text)
    stamp = r'(20\d\d)[年./-](\d{1,2})[月./-](\d{1,2})日?'
    found = set()
    for m in re.finditer(stamp+r'(?:至|起至|到|[-—~～－–])+?'+stamp,compact):
        if not re.search(r'减持(?:期间|时间|期限|计划|区间|计划的实施期限)(?:[：:为自起（(]{0,6}|[^。]{0,40}即)$',compact[max(0,m.start()-50):m.start()]):
            continue
        parts = list(map(int,m.groups()))
        try:
            start, end = date(*parts[:3]),date(*parts[3:])
        except ValueError:
            continue
        if start<=end:
            found.add((str(start),str(end),start<=day<=end))
    return [dict(start=a,end=b,original_window_includes_day=c) for a,b,c in sorted(found)]


def plan_pdf(code, url, day):
    raw = request(url).content
    require(raw.startswith(b'%PDF') and len(raw)<9_000_000,'BAD_PDF')
    out = subprocess.run(['/usr/bin/osascript','-l','JavaScript','-e',PDF_JS],
                         input=raw,capture_output=True,check=True,timeout=2).stdout.decode()
    require(code in re.sub(r'\s+','',out), 'PDF_ID')
    return dict(pdf_sha256=digest(raw),windows=ranges(out,day))


def within(dt, day, hm, observed):
    return dt is not None and dt.date()==day and dt <= min(datetime.combine(day,hm,TZ),observed)


def titlekey(s):
    return re.sub(r'[\s:：()（）]','',re.split('[:：]',s,maxsplit=1)[-1])


def reason(exc):
    return str(exc) if isinstance(exc,Fault) else type(exc).__name__


def check(code,ids,day,forced,observed):
    start = day-timedelta(days=4)
    end = day+timedelta(days=1)
    events, history, plans, gaps = [], [], [], []
    cn = []
    try:
        if forced:
            raise Fault('INJECTED_CN_TIMEOUT')
        cn = cn_list(code,ids,start,end)
        require(cn,'CN_EMPTY')
        state = 'CNINFO'
    except Exception as e:
        state = 'EASTMONEY_'+reason(e)
    # EM is also the independent display clock for primary results and the plan index.
    em = em_list(code,day-timedelta(days=366),end)
    require(em,'EM_EMPTY')
    by_title = {(x['notice_date'],titlekey(x['title'])):x for x in cn}
    matched = set()
    for x in em:
        t = x['time']
        if not t:
            gaps.append('CLOCK_MISSING')
            continue
        if t>min(observed,datetime.combine(day,datetime.min.time().replace(hour=8,minute=30),TZ)):
            continue
        k = (x['notice_date'],titlekey(x['title']))
        item = dict(title=x['title'],source_url=x['source_url'],publish_time=t.isoformat(),
                    clock='EASTMONEY.display_time')
        if k in by_title:
            matched.add(k)
            item.update(by_title[k],clock_url=x['source_url'])
        if t.date()==day:
            events.append(dict(item,before_0800=within(t,day,datetime.min.time().replace(hour=8),observed),
                               before_0830=within(t,day,datetime.min.time().replace(hour=8,minute=30),observed)))
        elif start<=t.date()<day:
            history.append(item)
        if re.search(r'减持',x['title']) and re.search('预披露|计划|拟减持',x['title']) and not re.search('结果|完成|届满|终止|进展|过半',x['title']):
            row = dict(item)
            try:
                row.update(plan_pdf(code,x['source_url'],day))
                require(row['windows'], 'WINDOW_UNRESOLVED')
            except Exception as e:
                gaps.append(reason(e))
                row['window_status']='CANNOT_CONFIRM'
            plans.append(row)
    unmatched = [x for k,x in by_title.items() if k not in matched and not any(
        (v['notice_date'],titlekey(v['title']))==k and v['time'] for v in em)]
    if unmatched:
        gaps.append('UNMATCHED_CN_CLOCK')
    return dict(code=code,orgId=ids.get(code),route=state,events=events,prior_notices=history,excluded_unknown_clock=unmatched,
                original_plans=plans,gaps=sorted(set(gaps)),em_rows_checked=len(em))


def collect(day,codes,forced=False):
    try:
        ids,control = smoke(day)
    except Exception as e:
        ids,control = {},dict(code='600156',error=reason(e))
    def one(code):
        try:
            return check(code,ids,day,forced,now())
        except Exception as e:
            return dict(code=code,gaps=[reason(e)],events=[],original_plans=[])
    with ThreadPoolExecutor(6) as pool:
        rows = list(pool.map(one,codes))
    return dict(smoke=control,rows=rows,count=len(rows),history_days=366,
                status='PARTIAL' if any(x['gaps'] for x in rows) or not ids else 'PASS',
                observed_until=now().isoformat(),cutoffs=['08:00:00','08:30:00'],
                limitation='按实测时点与截点较早者。原公示期覆盖不代表剩余额度或实际执行。')
