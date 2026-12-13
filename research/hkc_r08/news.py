"""Only HKEX title requests scoped to a member of the frozen pool."""
from source import *
import time,sys
from concurrent.futures import ThreadPoolExecutor
from v5_hk_catalyst_sources import SEARCH,_returned,inventory,Window,HKT
mapping=doc(Path('evidence/hkex.json'))['mapping']
rows=pool()
codes=[r['code'][3:] for r in rows]
def window():
    now=dt.datetime.now(HKT)
    cutoff=min(now.replace(second=0,microsecond=0),dt.datetime(2026,12,14,8,30,tzinfo=HKT))
    return Window(dt.date(2026,12,14),dt.date(2026,12,11),dt.datetime(2026,12,11,16,tzinfo=HKT),cutoff,cutoff)
def query(c,lang,start,stop):
    assert c in codes and c in mapping
    params=dict(sortDir=0,sortByOptions='DateTime',category=0,market='SEHK',stockId=mapping[c]['i'],documentType='',fromDate=start,toDate=stop,lang=lang,searchType=0,t1code='',t2Gcode='',t2code='',rowRange=200)
    raw=get(SEARCH,params=params)
    rr,more=_returned(raw,lang)
    assert not more
    return raw,rr
def fetch(key):
    c,lang=key
    out=Path('evidence/news')/(c+'_'+lang+'.json')
    if out.exists():return
    try:
        raw,rr=query(c,lang,'20261211','20261214')
        items,proof=inventory(raw,lang,w,{c:mapping[c]})
        save(out,dict(code=c,lang=lang,cutoff=w.cutoff.isoformat(),items=items,proof=proof))
    except (requests.RequestException,KeyError,ValueError,AssertionError,RuntimeError) as exc:
        print(c,lang,type(exc).__name__,str(exc)[:80],flush=True)
        if isinstance(exc,requests.HTTPError) and exc.response.status_code in [403,429]:raise
    time.sleep(.35)
if __name__=='__main__':
    w=window()
    if sys.argv[1]=='test':
        for lang in ['EN','ZH']:fetch((codes[0],lang))
    else:
        assert all((Path('evidence/news')/(codes[0]+'_'+x+'.json')).exists() for x in ['EN','ZH'])
        w=Window(w.target,w.previous,w.start,dt.datetime.fromisoformat(doc(Path('evidence/news/06090_EN.json'))['cutoff']),w.deadline)
        with ThreadPoolExecutor(3) as ex:list(ex.map(fetch,[(c,l) for c in codes if c in mapping for l in ['EN','ZH']]))
    print('total',len(list(Path('evidence/news').glob('*.json'))))
