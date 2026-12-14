"""Offline issuer-bound HKEX evidence builder. Indexes leads, never trade signals."""
if not __debug__:raise RuntimeError('checks require normal Python mode')
import sys,time,json,re,resource
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from common import local_search as core
from offline import model_from,checked,ISSUE_SHA
from expand import RULES,source,locate,choose,EXTRA
from acquire import HOST,FOCUS,digest,membership
from extract import locks,BASIS,MONEY
from datetime import date

QUERY=dict(lock='基石首次公開發售禁售承諾最後一天',placing='配售價折讓供股認購價',
 warning='盈利警告預計虧損',auditor='核數師辭任',regulator='聯交所監管問詢函',
 buyback='購回報告購回股份數目交易日',index='納入恒生科技指數成份股',
 order='自願公告商業化訂單合同金額',positive='正面盈利預告溢利增長',
 financial='本公司股東應佔溢利期內虧損原始貨幣',event='政府補助稅收補貼',
 other='公告',memo='解禁能否判定已清倉')
BUY=r'(?P<year>2026)年(?P<month>\d+)月(?P<day>\d+)日在交易所(?P<shares>[\d,]+)股'
PROFIT=r'(?P<basis>歸屬於上市公司股東的淨利潤|本公司(?:股東|擁有人)應佔(?:期內)?(?:利潤|虧損|溢利)|期內(?:虧損|利潤|溢利))(?:(?:（|\()?(?:'+MONEY+r')(?:）|\))?)?(?P<negative>[-（(]?)(?P<value>\d{1,3}(?:,\d{3})+)'
PAT=dict(RULES,buyback=BUY,financial=PROFIT,lock='禁售承諾|禁售期',event='[0-9.]+億元',other='公告')
def docs(root,prior,pool,codes):
    baseline=json.loads(checked(Path(__file__).with_name('batch.json')))
    for code in sorted(codes):
        assert re.fullmatch('[0-9]{5}',code)
        data=checked(source(root,prior,code))
        if code in FOCUS:assert digest(data)==baseline[code+'.json']
        obj=json.loads(data)
        assert obj['code']==code
        chosen=choose(obj['rows'])
        if code in FOCUS:
            urls={r['url'] for r in chosen}
            for r in obj['rows']:
                if r['url'] not in urls and 'pdf/'+r['url'].split('/')[-1] in baseline:
                    chosen.append(dict(**r,types=['placing' if '配售' in r['title'] else 'financial']))
        for r in chosen:
            assert r['code']==code and '2026-01-01'<=r['date']<'2026-12-14T08:30:00'
            assert re.fullmatch(re.escape(HOST)+r'/listedco/listconews/sehk/2026/\d{4}/2026\d+_c\.pdf',r['url'])
            path=locate(root,prior,r['url'].split('/')[-1])
            raw=checked(core.safe(path))
            assert raw.startswith(b'%PDF') and len(raw)<40000000
            if 'pdf/'+path.name in baseline:assert digest(raw)==baseline['pdf/'+path.name]
            yield path,dict(**r,sha=digest(raw),title_sha=digest(data),size=len(raw))

def extract(path,doc):
    found={}
    first=''
    for i,text in core.pages(path,60 if 'lock' in doc['types'] else 20):
        flat=re.sub(r'\s+','',text)
        if i==1:first=flat
        for topic in doc['types']:
            if found.get(topic,{}).get('facts'):continue
            fragment=core.window(flat,PAT[topic])
            if not fragment:continue
            facts={}
            if topic=='lock':
                rows=locks(text)
                if rows:facts=dict(page_only=rows)
            elif topic=='financial':
                facts=core.fields(flat,{'profit':PROFIT,'unit':'(?P<unit>'+MONEY+')'})
            elif topic=='buyback':
                facts=core.fields(flat,{'trade':BUY})
            elif topic=='event':
                facts=core.fields(flat,{'amount':r'(?P<amount>[0-9.]+)億元'})
            elif topic=='placing':
                facts=core.fields(flat,{'discount':r'折讓約(?P<pct>[0-9.]+)%'})
            if topic not in found or facts:
                found[topic]=dict(page=i,text=fragment,facts=facts)
        if i>=5 and set(doc['types'])=={'buyback'} and found:break
    for topic in doc['types']:
        fallback=dict(page=1,text=first[140:240] or first[:100],facts={})
        item=found.get(topic,fallback)
        yield dict(**doc,topic=topic,matched=topic in found,page=item['page'],facts=item['facts'],
                   text=doc['title'][:60]+' '+item['text'])

def run(root,prior,pool,manifest,slot):
    t=time.monotonic()
    codes=(membership(pool)-{'02963'})|set(EXTRA)|set(checked(root/'extra.txt').decode().split())
    if slot.startswith('canary'):codes={'09678','02333','01879'}
    assert root.name=='HKC' and prior.name=='bge' and codes<=set(json.loads(checked(root/'map.json'))['mapping'])
    out=core.namespace(root.parent,'HKC','HK',slot)
    rows=[];sources=[]
    for path,doc in docs(root,prior,pool,codes):
        sources.append(doc)
        rows.extend(extract(path,doc))
    assert {r['code'] for r in rows}==codes
    memo=checked(Path(__file__).with_name('errors.json'))
    assert digest(memo)==ISSUE_SHA
    rows.extend(dict(code='KB',topic='memo',**r) for r in json.loads(memo))
    for r in rows:r.update(project='HKC',market='HK')
    (out/'pins.json').write_text(json.dumps(sources,ensure_ascii=False))
    parsed=time.monotonic()
    print('parsed',len(rows),len(codes),parsed-t,flush=True)
    model,revision=model_from(manifest)
    ready=time.monotonic()
    sha=core.index(out,rows,model,revision,QUERY)
    stats=dict(issuers=len(codes),documents=len(sources),unique_pdf=len({d['sha'] for d in sources}),
               rows=len(rows),revision=revision,parse_s=parsed-t,model_s=ready-parsed,
               encode_search_s=time.monotonic()-ready,total_s=time.monotonic()-t,
               peak_rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,sha=sha)
    (out/'stats.json').write_text(json.dumps(stats,indent=2))
    print(stats)
if __name__=='__main__':run(*map(Path,sys.argv[1:5]),sys.argv[5])
