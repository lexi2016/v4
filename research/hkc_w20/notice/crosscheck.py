"""Separate PDFMiner layout path. Compare all six page subtotals to R03 and R04."""
import os,json,csv,sys,re,hashlib
from pathlib import Path
import pdfplumber
from datetime import date
def run(prior,folder):
    data=json.loads((folder/'index.json').read_bytes())
    out=[]
    for old in csv.DictReader((prior/'final/six.csv').open()):
        code=old['code']
        r=next(x for x in data['rows'] if x['code']==code and x['topic']=='lock')
        p=prior/'pdf'/r['url'].split('/')[-1]
        assert hashlib.sha256(p.read_bytes()).hexdigest()==r['sha']
        i=r['page']
        with pdfplumber.open(p,pages=[i]) as pdf:
            text=pdf.pages[0].extract_text().split('基石投資者',1)[-1].split('附註：')[0]
        section=re.split('總計|合計|小計|現有股東（|首次公開發售前投資者',text)[0]
        counts=re.findall(r'([0-9]{1,3}(?:,[0-9]{3})+)[^%\n]*%',section)
        stamps=re.findall(r'(20\d\d)年\s*(\d+)月\s*(\d+)日',section)
        dates=[(int(n.replace(',','')),str(date(*map(int,t)))) for n,t in zip(counts,stamps)]
        assert len(counts)==len(stamps) and len(set(stamps))==1
        other=[(x['shares'],x['last']) for x in r['facts']['page_only']]
        total=sum(x[0] for x in dates)
        match=(sorted(other)==sorted(dates) and {t[1] for t in dates}=={old['last']} and
               (i,len(dates),total)==tuple(int(old[k]) for k in ('cornerstone_page','holders','shares')))
        print(code,i,len(dates),total,match)
        if not match:print('diff',set(other)-set(dates),set(dates)-set(other))
        out.append(dict(code=code,page=i,n=len(dates),shares=total,last=old['last'],match=match,url=r['url'],sha=r['sha']))
    with (folder/'cornerstone.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=list(out[0]))
        writer.writeheader();writer.writerows(out)
    assert len(out)==6 and all(x['match'] for x in out)
if __name__=='__main__':
    if not __debug__:raise RuntimeError('assertions required')
    run(*map(Path,sys.argv[1:]))
