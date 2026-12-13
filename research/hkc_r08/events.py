from news import *
from v5_hk_catalyst import inspect_originals,_title_rules
from v5_hk_catalyst_sources import deduplicate
all_news={};events={};proof={};unverified=[]
for c in codes:
    pair=[Path(f'evidence/news/{c}_{l}.json') for l in ['EN','ZH']]
    if not all(p.is_file() for p in pair):
        unverified.append(c);continue
    a,b=map(doc,pair)
    assert a['cutoff']==b['cutoff']=='2026-12-14T02:11:00+08:00'
    for x in [a,b]:
        assert x['code']==c
        for y in x['items']:
            assert c in y['members'] and '2026-12-11T16:00:00+08:00'<y['published_at']<a['cutoff']
            y['stock_codes']=tuple(y['stock_codes'])
    groups=deduplicate(a['items'],b['items'])
    all_news[c]=[dict(title=g[0]['title'],time=g[0]['published_at'],url=HK+g[0]['path']) for g in groups]
    if not any(_title_rules(g) for g in groups):continue
    value,audit=inspect_originals(groups,Path(os.environ['U'])/'v5_pdf_extract',None)
    events[c]=value.get(c,[]);proof[c]=audit
    if any(x['gaps'] for x in audit):unverified.append(c)
    print(c,[x['signal'] for x in events[c]], [x['disposition'] for x in audit],flush=True)
save('evidence/events.json',dict(news=all_news,events=events,audit=proof,unknown=unverified))
print(len(all_news),sum(map(len,all_news.values())),unverified)
