"""Public HKEX staging, strictly separate from offline embedding."""
if not __debug__:raise RuntimeError('checks require normal Python mode')
import os,json,sys,time,re,threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import requests
from acquire import FOCUS,HOST,digest,inventory,membership,fetch

EXTRA='09678 02097 02400 00325 00175 02333'.split()
RULES=dict(lock='配發結果|禁售|解禁',placing='配售.*股|供股|折讓配售',warning='盈警|盈利警告|盈利預警|虧損預告|虧損警告|盈利下跌',
 auditor='(核數師|審計師|會計師事務所).*(辭任|辭職|變更|更換)|辭任.*核數師',
 regulator='問詢函|監管函|紀律行動|監管查詢|聯交所.*查詢|監管問詢',buyback='回購|購回|翌日披露報表',
 index='納入.*(恒生|恆生|指數)|獲選.*指數',order='(訂單|商業化|銷售合同|中標|重大合約|採購合同|供應協議)',
 positive='盈喜|正面盈利|盈利預增|盈利增加|轉虧為盈|扭虧為盈',financial='中期業績|半年度業績|第三季度報告|第三季度業績',event='政府補助|政府補貼|稅收(?:政策)?補貼|稅收優惠')
def choose(rows):
    found={}
    for k,rx in RULES.items():
        group=[r for r in rows if re.search(rx,r['title']) and not re.search('代表委任|董事會會議|股東週年大會|建議授出|海外監管公告.*A股',r['title'])]
        for r in sorted(group,key=lambda r:r['date'],reverse=True)[:3 if k=='buyback' else 1]:
            found.setdefault(r['url'],dict(**r,types=[]))['types'].append(k)
    if not found and rows:
        r=max(rows,key=lambda r:r['date'])
        found[r['url']]=dict(**r,types=['other'])
    return list(found.values())
def source(root,prior,code):
    return (prior if code in FOCUS else root/'inventory')/(code+'.json')
def locate(root,prior,name):
    frozen=json.loads(Path(__file__).with_name('batch.json').read_bytes())
    return (prior if 'pdf/'+name in frozen else root)/'pdf'/name
def main(root,pool,prior,stage):
    mapping=(root/'map.json').read_bytes()
    assert digest(mapping)=='7949b59c4b94c3fed9ebc06b3ea190c9e7b538d76ef8f2dcef5c67171d3edafc'
    ids=json.loads(mapping)['mapping']
    codes=membership(pool)
    assert codes-set(ids)=={'02963'} and '01440' in codes
    todo=sorted((codes-{'02963'})|set(EXTRA))
    if stage=='canary':todo=['02333']
    if stage=='extra':todo=sorted(set((root/'extra.txt').read_text().split())&set(ids))
    stop=threading.Event()
    lock=threading.Lock()
    total=sum(p.stat().st_size for p in (root/'pdf').glob('*.pdf'))
    def job(c):
        nonlocal total
        if stop.is_set():return
        p=source(root,prior,c)
        try:
            if not p.exists():
                time.sleep(.3)
                data=inventory(c,ids[c]['i'])
                p.write_text(json.dumps(data,ensure_ascii=False))
            val=json.loads(p.read_bytes())
            assert val['code']==c
            chosen=choose(val['rows'])
            print('titles',c,len(val['rows']),len(chosen),flush=True)
            return chosen
        except (requests.RequestException,ValueError,KeyError,AssertionError) as exc:
            if getattr(exc,'response',None) is not None and exc.response.status_code in (403,429):stop.set()
            print('ERROR',c,type(exc).__name__,flush=True)
    def pdf(row):
        nonlocal total
        if stop.is_set():return
        url=row['url']
        assert re.fullmatch(re.escape(HOST)+r'/listedco/listconews/sehk/2026/\d{4}/2026\d+_c\.pdf',url)
        path=locate(root,prior,url.split('/')[-1])
        if path.exists():return
        try:
            time.sleep(.35)
            with fetch(url,timeout=(6,20),allow_redirects=False,stream=True) as res:
                if res.status_code in (403,429):stop.set()
                res.raise_for_status()
                raw=bytearray()
                for block in res.iter_content(65536):
                    raw.extend(block)
                    if len(raw)>24000000:raise ValueError('size')
                if not raw.startswith(b'%PDF-') or b'%%EOF' not in raw[-4096:]:raise ValueError('PDF')
                with lock:
                    if total+len(raw)>1550000000:stop.set();return
                    total+=len(raw)
                    path.write_bytes(raw)
            print('ok',path.name,len(raw),flush=True)
        except (requests.RequestException,ValueError) as exc:
            print('PDF_ERROR',row['code'],path.name,type(exc).__name__,flush=True)
    with ThreadPoolExecutor(max_workers=3) as group:
        rows=[r for batch in group.map(job,todo) if batch for r in batch]
        docs={r['url']:r for r in sorted(rows,key=lambda r:'financial' in r['types'],reverse=True)}
        list(group.map(pdf,list(reversed(docs.values()))))
    print('END',len(todo),len(docs),total,'halt',stop.is_set())
    if stop.is_set() or len(rows)<len(todo):raise SystemExit(2)
if __name__=='__main__':main(*map(Path,sys.argv[1:4]),sys.argv[4])
