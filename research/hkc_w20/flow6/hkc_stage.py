"""Public HKEX staging. Only selected issuer PDFs, separately dated prior financial facts."""
from funnel import window,load,dump,sha,now,v5,HK,ROOT
from datetime import datetime,date,timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import requests,os,sys,re,time,json
if not __debug__:raise RuntimeError('checks required')
sys.path.insert(0,str(ROOT/'notice'))
from acquire import HOST,FOCUS,fetch,inventory as legacy_inventory
from expand import source,locate

def inventory(w,roster):
    # Minute precision cannot demonstrate availability at second zero.
    from dataclasses import replace
    for attempt in range(3):
        try:
            raw=v5._hkex(w,'ZH',now()+timedelta(seconds=90))
            break
        except v5.Fail:
            if attempt==2:raise
            time.sleep(1+attempt)
    rows,proof=v5.inventory(raw,'ZH',replace(w,start=w.start-timedelta(seconds=1)),roster)
    return rows,proof

def pdf_file(url,root,prior,cache):
    if not re.fullmatch(re.escape(HOST)+r'/listedco/listconews/sehk/2026/\d{4}/2026\d+_c\.pdf',url):
        raise ValueError('untrusted HKEX PDF')
    name=url.split('/')[-1]
    path=locate(root,prior,name)
    if not path.is_file():path=cache/name
    if path.is_symlink() or path.resolve()!=path:raise ValueError('bad link')
    if not path.exists():
        with fetch(url,timeout=(6,30),allow_redirects=False,stream=True) as response:
            response.raise_for_status()
            data=bytearray()
            for block in response.iter_content(65536):
                data.extend(block)
                if len(data)>24000000:raise ValueError('oversize')
        if not data.startswith(b'%PDF') or b'%%EOF' not in data[-4096:]:raise ValueError('invalid PDF')
        with path.open('xb') as f:f.write(data)
    return dict(filename=name,sha=sha(path.read_bytes()))

def prior_rows(code,w,root,prior):
    p=source(root,prior,code)
    if not p.is_file():
        mapping=load(root/'map.json')['mapping']
        if code not in mapping:return None
        report=legacy_inventory(code,mapping[code]['i'])
    else:report=load(p)
    assert code==report['code']
    return [r for r in report['rows'] if r['code']==code and '2026-01-01'<=r['date']<w.start.replace(tzinfo=None).isoformat()]

def stage(w,screen,root,prior,out,cache,replay=None):
    cache.mkdir(exist_ok=True)
    selected={k[3:] for k in screen['selected']}
    assert len(selected)<=35
    roster={r['code'][3:]:{} for r in screen['rows']}
    if replay is None:rows,proof=inventory(w,roster)
    else:
        assert w.target<now().date() or w.cutoff<now()
        a=load(replay)
        assert a['cutoff']==w.cutoff.isoformat()
        rows,proof=a['rows'],a['proof']
    dump(out/'titles.json',dict(rows=rows,proof=proof,cutoff=w.cutoff.isoformat()))
    bounds={c for r in proof['boundary_minute'] for c in r['members']}
    def one(c):
        package=dict(code=c,events=[],fundamental=[],lock=[],quarantine=[])
        if c in bounds:package['quarantine'].append('BOUNDARY_MINUTE')
        def add(section,title,url,when):
            try:
                file=pdf_file(url,root,prior,cache)
                package[section].append(dict(**file,title=title,url=url,publish_time=when))
            except (requests.RequestException,ValueError,OSError) as exc:
                package['quarantine'].append(section+'_'+type(exc).__name__)
        for r in rows:
            if c in r['members']:add('events',r['title'],HOST+r['path'],r['published_at'])
        pinned=cache.parent/'verified_income.json'
        approved=load(pinned).get(c) if pinned.exists() else None
        if approved and w.target==date(2026,12,15):
            assert approved['publish_time']<w.start.isoformat()
            package['fundamental'].append(approved)
            return package
        try:history=prior_rows(c,w,root,prior)
        except (requests.RequestException,ValueError,AssertionError):history=None
        if history is None:
            package['quarantine'].append('NO_PRIOR_INVENTORY')
            return package
        # Prior fundamental snapshot and lock registry are not event embeddings.
        for section,rx in [('fundamental','中期業績|半年度業績|第三季度報告|第三季度業績|九月.*季度業績|季度及中期|第二季度及|第三季業績|第三季盈利公布|第三季度.*業績|半年.*業績|中期.*業績'),('lock','配發結果')]:
            hits=[r for r in history if re.search(rx,r['title']) and not re.search(
                '通知|通函|召開|董事會會議|簡報|推介|發佈會|股東會|說明會|更正|海外監管公告.*A股',r['title'])]
            for r in sorted(hits,key=lambda x:x['date'],reverse=True)[:1]:
                add(section,r['title'],r['url'],r['date']+'+08:00')
        return package
    with ThreadPoolExecutor(max_workers=3) as pool:files=list(pool.map(one,sorted(selected)))
    print('titles',len(rows),'selected',len(files),'events',sum(len(x['events']) for x in files),
          'fundamental',sum(len(x['fundamental']) for x in files),flush=True)
    dump(out/'staged.json',dict(start=w.start.isoformat(),cutoff=w.cutoff.isoformat(),files=files,stored=now().isoformat()))
