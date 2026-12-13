from news import *
import subprocess,tempfile
from dateutil.relativedelta import relativedelta
def read_pdf(path):
    assert re.fullmatch(r'/listedco/listconews/sehk/\d{4}/\d{4}/[0-9a-zA-Z_-]+\.pdf',path,re.I)
    b=get(HK+path)
    assert b.startswith(b'%PDF-') and len(b)<24000000
    with tempfile.TemporaryDirectory(dir='evidence') as tmp:
        file=Path(tmp)/'doc.pdf';txt=Path(tmp)/'text'
        file.write_bytes(b)
        subprocess.run([str(Path(os.environ['U'])/'v5_pdf_extract'),str(file),str(txt)],check=True,timeout=35,capture_output=True)
        return ' '.join(txt.read_text().split()),sha(b)
def one(c):
    date=dt.date.fromisoformat(ipo[c])
    out=Path('evidence/locks')/(c+'.json')
    if out.exists():return
    raw,records=query(c,'EN',(date-dt.timedelta(days=10)).strftime('%Y%m%d'),date.strftime('%Y%m%d'))
    items=[r for r in records if c in re.split('<br ?/?>',r['STOCK_CODE']) and re.search('allotment|allocation results|offer price and results',r['TITLE'],re.I)]
    data=dict(code=c,ipo=str(date),anniversary=selected[c],index_sha=sha(raw),records=[r['TITLE'] for r in records][:10],pdfs=[])
    for r in items:
        path=r['FILE_LINK'];text,digest=read_pdf(path)
        excerpts=[text[max(0,m.start()-70):m.end()+240] for m in re.finditer(r'lock[ -]?up|(?:1[3-9]|2[0-9]) December 2026|December (?:1[3-9]|2[0-9]), 2026',text,re.I)]
        data['pdfs'].append(dict(url=HK+path,sha=digest,release=r['DATE_TIME'],title=r['TITLE'],lead=text[:390],excerpts=excerpts[:25]))
    save(out,data);print(c,len(items),len(data['pdfs'][0]['excerpts']) if items else data['records'][:2],flush=True)
ipo=doc(Path('evidence/ipo.json')); selected={}
for c in codes:
    if c not in ipo:continue
    for n in [6,12]:
        day=dt.date.fromisoformat(ipo[c])+relativedelta(months=n)
        if '2026-12-14'<=str(day)<='2026-12-28':selected[c]=[n,str(day)]
if __name__=='__main__':
    for c in (list(selected)[:1] if sys.argv[1]=='test' else selected):
        try:one(c)
        except requests.HTTPError as exc:
            print(c,exc,flush=True)
            if exc.response.status_code in [403,429]:break
        except (requests.RequestException,ValueError,AssertionError,subprocess.SubprocessError) as exc:print(c,str(exc)[:130],flush=True)
