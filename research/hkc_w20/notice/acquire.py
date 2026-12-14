"""Optional public input staging. Not imported by the offline indexer."""
from datetime import datetime
import csv, json, hashlib, re, time, html, sys
from pathlib import Path
import requests

if not __debug__:raise RuntimeError('validation requires assertions')
HOST='https://www1.hkexnews.hk'
FOCUS='03310 00668 02768 01511 03355 01879'.split()
def digest(b):
    return hashlib.sha256(b).hexdigest()
def membership(pool):
    assert digest(pool.read_bytes())=='366848c881166bf99701faf750ca64e11b2a6aca587def8285ec414b98fb9abe'
    codes={r['code'][3:] for r in csv.DictReader(pool.open(encoding='utf-8-sig')) if r['code'].startswith('HK.')}
    assert len(codes)==100 and set(FOCUS)<=codes
    return codes

def fetch(url,**kwargs):
    for n in range(3):
        try:
            return requests.get(url,**kwargs)
        except (requests.ConnectionError,requests.Timeout):
            if n==2:raise
            time.sleep(2**n)

def inventory(code, sid):
    args=dict(sortDir=0,sortByOptions='DateTime',category=0,market='SEHK',stockId=sid,
        documentType='',fromDate='20260101',toDate='20261214',lang='ZH',searchType=0,
        t1code='',t2Gcode='',t2code='',rowRange=1000)
    r=fetch(HOST+'/search/titleSearchServlet.do',params=args,timeout=20,allow_redirects=False,
                   headers={'Referer':HOST+'/','User-Agent':'Mozilla/5.0'})
    r.raise_for_status()
    obj=r.json()
    rows=json.loads(obj['result'])
    assert len(rows)==int(obj['recordCnt']) and not obj['hasNextRow']
    hits=[]
    for row in rows:
        stamp=datetime.strptime(row['DATE_TIME'],'%d/%m/%Y %H:%M')
        if not datetime(2026,1,1)<=stamp<datetime(2026,12,14,8,30):continue
        if code not in re.split(r'<br\s*/?>',row['STOCK_CODE'],flags=re.I):continue
        title=html.unescape(row['TITLE'])
        path=row['FILE_LINK']
        if not re.fullmatch('/listedco/listconews/sehk/2026/[0-9]{4}/2026[0-9]+_c[.]pdf',path):continue
        hits.append(dict(code=code,title=title,date=stamp.isoformat(),url=HOST+path))
    return dict(code=code,count=len(rows),sha=digest(r.content),rows=hits)

def selected(t):
    return re.search('配發結果|分配結果|發售結果|配售|供股|盈[利餘警]|虧損|業績公告|業績公佈|監管問|監管函|問詢|查詢|紀律|異常|禁售|解禁|基石',t) and not re.search('董事會會議|股息|通函|代表委任|海外監管公告(?!.*(?:問詢|監管函|查詢))',t)

if __name__=='__main__':
    pool,ids,out=map(Path,sys.argv[1:4])
    codes=membership(pool)
    assert digest(ids.read_bytes())=='02e18bc440c426d6733da64a4c86d98a07c849a84cb8b731f1ffe87251313c56'
    registry=json.loads(ids.read_bytes())['mapping']
    for code in FOCUS:
        p=out/(code+'.json')
        if not p.exists():
            try:report=inventory(code,registry[code]['i'])
            except (requests.ConnectionError,requests.Timeout) as ex:
                print(code,type(ex).__name__,flush=True)
                continue
            p.write_text(json.dumps(report,ensure_ascii=False,indent=2))
            time.sleep(.6)
        for row in json.loads(p.read_bytes())['rows']:
            if not selected(row['title']):continue
            print(code,row['url'].split('/')[-1],row['title'][:70],flush=True)
            if sys.argv[4]!='stage':continue
            dest=out/'pdf'/row['url'].split('/')[-1]
            if not dest.exists():
                assert re.fullmatch(re.escape(HOST)+r'/listedco/listconews/sehk/2026/\d{4}/2026\d+_c\.pdf',row['url'])
                try:res=fetch(row['url'],timeout=30,allow_redirects=False)
                except (requests.ConnectionError,requests.Timeout) as ex:
                    print(code,row['url'],type(ex).__name__,flush=True)
                    continue
                res.raise_for_status()
                assert res.content.startswith(b'%PDF') and len(res.content)<40_000_000
                dest.write_bytes(res.content)
                time.sleep(.6)
