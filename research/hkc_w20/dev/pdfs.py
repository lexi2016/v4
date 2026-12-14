import csv,sys,re,hashlib,subprocess,concurrent.futures,json,requests
from pathlib import Path
from decimal import Decimal
root=Path.cwd()
data=Path(sys.argv[1])
assert hashlib.sha256(data.read_bytes()).hexdigest()=='33e347f93c075be1c9a0dd63afc1dd5e79539a30bcba6806a4c16857c7000eed'
rows=[x for x in csv.DictReader(data.open()) if x['tag']=='F1' and x['decision']=='FAIL']
docs={r['doc_id']:r for r in rows}
assert len(rows)==31 and len(docs)==26
def fetch(item):
    k,r=item
    url=r['source_url']
    assert re.fullmatch(r'https://www1.hkexnews.hk/listedco/listconews/sehk/20(?:1[7-9]|2[01])/\d{4}/[\w.-]+\.pdf',url)
    assert r['publication_ts_HKT'][:10]<=r['available_trade_date']<=r['date']<='2021-12-31'
    pdf=root/(k+'.pdf')
    t=root/(k+'.txt')
    try:
        if not pdf.exists():
            x=requests.get(url,timeout=25,allow_redirects=False)
            assert x.status_code==200 and x.content.startswith(b'%PDF'),x.status_code
            pdf.write_bytes(x.content)
        if not t.exists():subprocess.run([sys.argv[2],str(pdf),str(t)],check=True,timeout=35,capture_output=True)
        print(k,t.stat().st_size,flush=True)
    except (requests.RequestException,AssertionError,subprocess.SubprocessError) as ex:
        print('FAILED',k,str(ex)[:160],flush=True)
with concurrent.futures.ThreadPoolExecutor(3) as pool:
    list(pool.map(fetch,list(docs.items())[:1 if sys.argv[3]=='one' else None]))
