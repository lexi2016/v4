"""Targeted HKEX dividend/corporate action title inventory. No payloads before 2026."""
from bounded import CODES,START,END,datetime,HK,os,Path,requests,json,time,re,hashlib
import csv,html
registry=json.loads((Path(os.environ['W'])/'card/evidence/hkex.json').read_bytes())['mapping']
prior=list(csv.DictReader((Path(os.environ['W'])/'card/top100.csv').open(encoding='utf-8-sig')))
targets=[r['code'][3:] for r in prior if r['QFQ']=='DAY_IDENTITY']
assert len(targets)==59 and set(targets)<=CODES.keys()
def one(code):
    p=dict(sortDir=0,sortByOptions='DateTime',category=0,market='SEHK',stockId=registry[code]['i'],
           documentType='',fromDate='20260101',toDate='20261211',lang='EN',searchType=0,t1code='',t2Gcode='',t2code='',rowRange=1000)
    x=requests.get('https://www1.hkexnews.hk/search/titleSearchServlet.do',params=p,timeout=15,
        headers={'Referer':'https://www1.hkexnews.hk/','User-Agent':'Mozilla/5.0'},allow_redirects=False)
    x.raise_for_status()
    d=x.json()
    rows=json.loads(d['result'])
    assert d['lang']=='E' and len(rows)==int(d['loadedRecord'])==int(d['recordCnt']) and d['hasNextRow'] is False
    hits=[]
    for row in rows:
        t=datetime.strptime(row['DATE_TIME'],'%d/%m/%Y %H:%M').date().isoformat()
        if not START<=t<=END:raise RuntimeError('date violation')
        if code not in re.split(r'<br\s*/?>',row['STOCK_CODE'],flags=re.I):continue
        title=html.unescape(row['TITLE'])
        if re.search('dividend|subdivision|sub-division|share split|rights issue|bonus issue|bonus shares|consolidation of shares|distribution in specie|capitalisation issue',title,re.I):
            hits.append(dict(date=t,title=title,url='https://www1.hkexnews.hk'+row['FILE_LINK']))
    return dict(code=code,n=len(rows),sha256=hashlib.sha256(x.content).hexdigest(),query=x.url,hits=hits,coverage='EN_TITLE_ONLY')
if __name__=='__main__':
    path=Path('notices.jsonl')
    seen={json.loads(s)['code'] for s in path.read_text().splitlines()} if path.exists() else set()
    for code in targets:
        if code in seen:continue
        try:out=one(code)
        except (requests.RequestException,ValueError,KeyError,AssertionError) as e:
            out=dict(code=code,error=type(e).__name__)
            if not seen or isinstance(e,requests.HTTPError) and e.response.status_code in (403,429):raise
        with path.open('a') as h:h.write(json.dumps(out,ensure_ascii=False)+'\n')
        if not seen:print(code,out.get('n'),len(out.get('hits',[])),flush=True)
        seen.add(code)
        time.sleep(.5)
