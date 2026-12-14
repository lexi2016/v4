"""Revalidate a strictly bounded, hash-known 2026 segment. No full-population history."""
from audit_card import *
from bounded import request,check,HK,datetime
from urllib.parse import urlsplit,parse_qs

def matched(k,m):
    check(k,START,END)
    p=prior[k]
    cap=int(float(p['bars']))
    assert p['QFQ'] in ('EXPLICIT','DAY_IDENTITY') and 60<=cap<=180 and p['first']>='2026-03-01'
    assert cap==min(180,int(registry[k]['max_sessions_2026'])) and p['missing']=='0.0'
    param=f'hk{k},day,{START},{END},{cap},qfq'
    req=requests.Request('GET','https://web.ifzq.gtimg.cn/appstock/app/hkfqkline/get',params={'param':param}).prepare()
    assert parse_qs(urlsplit(req.url).query)=={'param':[f'hk{k},day,2026-01-01,2026-12-11,{cap},qfq']}
    m.update(code=k,requested_at=datetime.now(HK).isoformat(),start_date=START,end_date=END,request=req.url,limit=cap)
    with requests.Session() as s:r=s.send(req,timeout=12,allow_redirects=False)
    m.update(http=r.status_code,sha256=hashlib.sha256(r.content).hexdigest())
    r.raise_for_status()
    d=r.json()['data']['hk'+k]
    rows=[x[:6] for x in d[p['adjustment_key']]]
    dates=[x[0] for x in rows]
    h=hashlib.sha256(json.dumps(rows,separators=(',',':')).encode()).hexdigest()
    m.update(count=len(rows),first=dates[0],last=dates[-1],projection=h,same=h==p['sha256'],
             outside=sum(not START<=t<=END for t in dates),n2025=sum(t.startswith('2025') for t in dates))
    if m['outside']:raise RuntimeError('out-of-bound payload')
    if not m['same'] or len(rows)!=cap or dates!=days[-cap:]:raise ValueError('source differs')
    a=np.array([x[1:] for x in rows],float)
    if abs(a[-1,1]-float(CODES[k]['d1_close_hkd']))>.00051:raise ValueError('D1 mismatch')
    return dates,a[:,[0,2,3,1,4]].T
def main():
    file=Path('segments.jsonl')
    done={json.loads(r)['code'] for r in file.read_text().splitlines()} if file.exists() else set()
    for row in map(json.loads,Path('audit.jsonl').read_text().splitlines()):
        k=row['code'];p=prior[k]
        if k in done or not p['mode'] or row['status']=='OBSERVATION' and k not in ['03310','00668','02768','01511','03355','01879']:continue
        out=dict(code=k,prior=p['QFQ'],status='UNKNOWN')
        meta={}
        try:
            ds,bars=matched(k,meta)
            calculate(k,out,ds,bars,np.ones(len(ds)),dict(events=[]),short=True)
            for key in ['identity_cause','action_prior','nonidentity_prior']:out.pop(key,None)
        except (ValueError,TypeError,KeyError,IndexError,requests.RequestException) as ex:
            out.update(error=type(ex).__name__+': '+str(ex)[:105])
        finally:
            with open('segment_wire.jsonl','a') as h:h.write(json.dumps(meta)+'\n')
        with file.open('a') as h:h.write(json.dumps(out,ensure_ascii=False)+'\n')
        if k in ('03310','00668','02768','01511','03355','01879'):print(k,out['status'],out.get('J'),flush=True)
        time.sleep(.4)
if __name__=='__main__':main()
