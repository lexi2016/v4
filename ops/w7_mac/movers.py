"""Post-close cross-check. A source keyword, a linked news item and a cause are distinct."""
from .context import grouped_cn, supplement
from datetime import datetime
import json
import subprocess
import re
import time

from .drive import TZ, require, digest, now
from .notices import request, reason
from .jy import attributed, ROOT

PUSH = 'https://push2ex.eastmoney.com/getTopic'
RANK = 'https://push2.eastmoney.com/api/qt/clist/get'
FLASH = 'https://np-listapi.eastmoney.com/comm/web/getFastNewsList'


def retry(fn,*a,**kw):
    try:
        return fn(*a,**kw)
    except Exception:
        time.sleep(0.45)
        return fn(*a,**kw)


def topic(day,kind):
    # Use the installed quotation adapter's public web parameter, no personal API credentials.
    import akshare as ak
    import inspect
    param = re.search(r'["\x27]ut["\x27]:\s*["\x27](\w+)',inspect.getsource(ak.stock_zt_pool_em))[1]
    r = request(PUSH+kind+'Pool',params=dict(ut=param,dpt='wz.ztzt',Pageindex=0,pagesize=1000,
                sort='fbt:asc',date=day.strftime('%Y%m%d')),timeout=5)
    d = r.json()['data']
    rows = d['pool']
    require(str(d['qdate'])==day.strftime('%Y%m%d') and
            len({v['c'] for v in rows})==len(rows)==int(d['tc']), 'POOL_MISMATCH')
    return [dict(code=x['c'],name=x['n'],pct_chg=round(x['zdp'],2),board=x.get('hybk'),
                 limit_days=x.get('lbc'),seal_amount=x.get('fund'),pools=[kind]) for x in rows],digest(r.content)


def ranking(day):
    out, hashes = [], []
    for i in (1,2):
        r = request(RANK,params=dict(pn=i,pz=100,po=1,np=1,fltt=2,invt=2,fid='f3',
            fs='m:0 t:6,m:0 t:80,m:1 t:2,m:1 t:23,m:0 t:81 s:2048',
            fields='f12,f13,f14,f3,f100,f124,f297'),timeout=5)
        d = r.json()['data']
        require(len(d['diff'])==100 and int(d['total'])>=200,'RANK_PAGE')
        hashes.append(digest(r.content))
        for x in d['diff']:
            require(str(x['f297'])==day.strftime('%Y%m%d') and
                datetime.fromtimestamp(x['f124'],TZ).date()==day and x['f13'] in (0,1),'STALE_RANK')
            out.append(dict(code=x['f12'],name=x['f14'],pct_chg=x['f3'],board=x.get('f100'),
                       limit_days=None,seal_amount=None,pools=['TOP200'],rank=len(out)+1))
    require(len(set(v['code'] for v in out))==200 and all(
            a['pct_chg']>=b['pct_chg'] for a,b in zip(out,out[1:])), 'RANK_DUP_OR_ORDER')
    return out, hashes


def guest_rank(day, pools):
    require(now().date()==day and now().hour>=15,'GUEST_NOT_TODAY')
    result = subprocess.run(['/usr/bin/osascript',str(ROOT/'session.applescript'),
                             'https://quote.eastmoney.com/center/gridlist.html#hs_a_board',
                             (ROOT/'guest.js').read_text()],capture_output=True,timeout=42,check=True)
    require(result.stdout.startswith(b'['),'GUEST_INCOMPLETE')
    rows = json.loads(result.stdout)
    out = [dict(code=x['f12'],name=x['f14'],pct_chg=x['f3'],board=None,
                limit_days=None,seal_amount=None,pools=['TOP200'],rank=i)
           for i,x in enumerate(rows,1)]
    require(len(out)==len({x['code'] for x in out})==200 and all(
            a['pct_chg']>=b['pct_chg'] for a,b in zip(out,out[1:])), 'GUEST_SEQUENCE')
    names = {x['code'] for x in out}
    required = {c for c,x in pools.items() if x['pct_chg']>out[-1]['pct_chg']+.02}
    require(len(required)>=3 and required<=names,'GUEST_DATE_CROSSCHECK')
    return out,digest(result.stdout)


def universe(day):
    groups,meta = {},{}
    for k in ['ZT','ZB','TOP200']:
        origin = 'EM_DATED_API'
        if k=='TOP200':
            try:
                group,sha = ranking(day)
            except Exception:
                group,sha = guest_rank(day,groups)
                origin = 'EM_GUEST_DOM_CROSSCHECKED'
        else:
            group,sha = retry(topic,day,k)
        meta[k] = dict(count=len(group),response_sha256=sha,origin=origin)
        for row in group:
            c = row['code']
            require(re.fullmatch(r'(00|30|60|68|92|43|83|87|88)\d{4}',c) and
                    row['name'] and isinstance(row['pct_chg'],(float,int)),'NOT_A')
            if c in groups:
                old = groups[c]
                require(k=='TOP200' and old['name']==row['name'] and
                        abs(row['pct_chg']-old['pct_chg'])<0.021, 'POOL_CONFLICT')
                old.update(rank=row['rank'],pools=old['pools']+[k])
            else:
                groups[c]=row
    return groups,meta


def flashes(day, stocks):
    cursor = ''
    out = {}
    for i in range(50):
        data = retry(request,FLASH,params=dict(client='web',biz='web_724',fastColumn='102',
                        sortEnd=cursor,pageSize=100,req_trace='1'),timeout=5).json()['data']
        for x in data['fastNewsList']:
            if x['showTime'][:10]<str(day):
                return out,dict(pages=i+1,complete=True)
            if x['showTime'][:10]!=str(day) or x['showTime'][11:16]>'15:00':
                continue
            title = x.get('title') or x.get('summary','')[:110]
            detail = x.get('summary') or ''
            if any(tag in title for tag in ['H股','港股','港交所','恒生指数']):
                continue
            for s in x.get('stockList') or []:
                c = s[2:]
                if s[:2] not in ('1.','0.') or c not in stocks or stocks[c]['name'] not in title+detail:
                    continue
                if not re.fullmatch(r'\d+',x['code']):
                    continue
                if stocks[c]['name'] in title:
                    fact=title
                else:
                    pos=detail.index(stocks[c]['name'])
                    fact=detail[max(0,pos-35):pos+45]
                out.setdefault(c,dict(title=fact[:140],time=x['showTime'],
                                   source_url=f"https://finance.eastmoney.com/a/{x['code']}.html"))
        if not data['fastNewsList'] or not data['sortEnd'] or cursor==data['sortEnd']:
            break
        cursor=data['sortEnd']
        time.sleep(.12)
    return out,dict(pages=i+1,complete=False)


def collect_post(day):
    stocks,meta = universe(day)
    jy,session = attributed(day,stocks)
    try:
        news,flash_stats = flashes(day,stocks)
    except Exception as e:
        news,flash_stats = {},dict(error=reason(e),complete=False)
    control = grouped_cn(stocks,day)
    for c,row in stocks.items():
        anns = row.get('announcements',[])
        if c in news:
            row['flash']=news[c]
        if c in jy:
            row.update(jy[c])
        elif c in news:
            row.update(driver_source='EM_FLASH',driver_fact=news[c]['title'],
                       source_url=news[c]['source_url'],evidence_type='CONTEXT_ONLY')
        elif anns:
            row.update(driver_source='CNINFO_5D',driver_fact=anns[0]['title'],
                       source_url=anns[0]['source_url'],evidence_type='CONTEXT_ONLY')
        else:
            row.update(driver_source='EM_BOARD',driver_fact=None,source_url='https://quote.eastmoney.com/center/gridlist.html#hs_a_board',
                       evidence_type='UNKNOWN')
        row['causality']='CANNOT_CONFIRM'
    supplement(stocks,day)
    rows=list(stocks.values())
    return dict(trade_date=str(day),producer='MAC_POSTMARKET',sources=meta,jygs=session,
                count=len(rows),rows=rows,smoke=control,flash=flash_stats,generated_at=now().isoformat(),
                status='PASS' if len(jy)==len(rows) and session['session']=='OK' and
                not any('cninfo_gap' in x for x in rows) and flash_stats['complete'] else 'PARTIAL',
                coverage={k:sum(x['driver_source']==k for x in rows) for k in sorted(set(x['driver_source'] for x in rows))},
                source_notes='东财涨幅排名取收盘快照。巨潮五个自然日按公告日期。行情与公告不证明因果，图表关键词为OCR。')
