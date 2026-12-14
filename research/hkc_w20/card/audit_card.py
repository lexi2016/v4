"""R02 isolated audit. Store only projected metrics, no daily bars."""
import sys,os,json,csv,time,hashlib,requests
from pathlib import Path
import pandas as pd
import numpy as np
from bounded import CODES, get, START, END
from equivalence import compare
sys.path[:0]=[os.environ['Q'],os.environ['CLOCK']]
import card_rules,clocks
rules=card_rules.bind(Path(os.environ['Z'])/'rules.py')
root=Path(os.environ['W'])
calendar=(Path(os.environ['H'])/'app/hkex_sessions_2026_2027.json').read_bytes()
assert hashlib.sha256(calendar).hexdigest()=='2f6dc7cb1907dcd8a88352a637253d16bde0e5c33be6eb26fc3bd684823811fb'
days=[d for d in json.loads(calendar)['session_dates'] if START<=d<=END]
assert len(days)==234
def load(p,pin):
    raw=p.read_bytes()
    assert hashlib.sha256(raw).hexdigest()==pin
    return {x['code'][3:]:x for x in csv.DictReader(raw.decode('utf-8-sig').splitlines())}
prior=load(root/'card/top100.csv','4f51d5c3a487eb14f6882bed470bad437f5e0eb0ad5446ec561f89ac2e02363d')
registry=load(Path(os.environ['A'])/'card/top100.csv','fac57e6afa9bc33377089d2fc1142b3a4353caba3c37fec6199f78fb48c8620b')
assert list(prior)==list(CODES) and set(registry)==set(CODES)
def calculate(code,out,ds,bars,ratio,meta,short=False):
    expected=[d for d in days if d>=registry[code]['listing_date']]
    if short:expected=expected[-180:]
    if any(d not in days for d in ds):raise ValueError('non-session')
    if ds[0]<expected[0]:raise ValueError('pre-listing')
    prior0=prior[code]['first']
    events=[x for x in meta['events'] if x[1]>=prior0]
    changed=sum(abs(r-1)>1e-5 for d,r in zip(ds,ratio) if d>=prior0)
    out.update(bars=len(ds),first=ds[0],last=ds[-1],missing=len(set(expected)-set(ds)),
               nonidentity_prior=int(changed),action_prior=str(events),
               identity_cause=('CORPORATE_ACTION_OR_FACTOR_CONFLICT' if events or changed else
                  'NO_EVENT_OBSERVED' if ds==expected and ds[0]<=prior0 else 'UNKNOWN') if prior[code]['QFQ']=='DAY_IDENTITY' else 'NA')
    o,h,l,c,v=bars
    valid=np.isfinite(bars).all(axis=0)&(bars>0).all(axis=0)&(l<=np.minimum(o,c)+1e-5)&(h>=np.maximum(o,c)-1e-5)
    out.update(invalid=int(sum(~valid)))
    if not valid.all() or ds!=expected or len(ds)<60:raise ValueError('insufficient continuous data')
    old,new,eq=compare(bars,rules)
    for k,n,err,diff in eq:
        out[k+'_n']=n
        out[k+'_diff']=err
        if diff is not None:out[k+'_err']=diff
    w=old['white'][-1]
    check=card_rules.features(rules,bars,verified_qfq=True,complete_since_listing=registry[code]['listing_date']>=START and ds[0]==registry[code]['listing_date'],veto=False)
    path=np.ones((len(ds),1),bool)
    path[1:,0]=(abs(c[1:]/c[:-1]-1)<.30)&(abs(o[1:]/c[:-1]-1)<.30)
    slow,fast=(clocks.sortino(c[:,None],path,t) for t in (60,15))
    colors=clocks.masks(slow,fast)[1][:,0]
    for i in (len(ds)//2,len(ds)-5,len(ds)-1):
        assert np.array_equal(clocks.masks(slow[:i],fast[:i])[1][:,0],colors[:i])
    out.update(status='OBSERVATION',close=c[-1],white=w,yellow=check['yellow'],J=check['J'],DIF=check['DIF'],
               mode=check['mode'],clock='黄绿橙红'[colors[-1]] if colors[-1]>=0 else 'UNKNOWN',
               low=l[-1],vol_ratio=v[-1]/v[-2],vol_vs_ma5=v[-1]/np.mean(v[-5:]),
               dist_white=c[-1]/w-1,white_touch=bool(l[-1]<=w*1.015 and c[-1]>=w*.985),
               shrink=bool(v[-1]<=.82*v[-2] or v[-1]<=.85*np.mean(v[-5:])),hk048_B3=check['B3'],
               ref_B3=bool(new['b3'][-1]) if len(ds)>=114 else None,
               s1_recent=bool(new['s1'][-5:].any()),clock_prefix_tests=3)
    if code=='03310':
        i=ds.index('2026-11-27')
        windows={}
        for name,sl in [('pre',slice(i-10,i)),('post',slice(i,None)),('last5',slice(-5,None))]:
            windows[name]=dict(start=ds[sl][0],end=ds[sl][-1],n=len(c[sl]),close=c[sl][-1],
                              low=min(l[sl]),high=max(h[sl]),volume_sum=sum(v[sl]),median=np.median(v[sl]),avg=np.mean(v[sl]))
        windows.update(event_return=c[i]/c[i-1]-1,post_return=c[-1]/c[i-1]-1,
            event_volume=v[i],post_vol_vs_before=np.mean(v[i:])/np.mean(v[i-10:i]),
            turnover_to_unlock=sum(v[i:])/18692800,lowest_vs_before=min(l[i:])/c[i-1]-1)
        Path('3310.json').write_text(json.dumps(windows,indent=2))

def main():
    path=Path('audit.jsonl')
    existing={json.loads(r)['code'] for r in path.read_text().splitlines()} if path.exists() else set()
    for k,r in CODES.items():
        if k in existing:continue
        out=dict(rank=r['rank'],code=k,name=r['name'],prior=prior[k]['QFQ'],veto=prior[k]['official'],
                 listing=registry[k]['listing_date'],cap=registry[k]['max_sessions_2026'],status='UNKNOWN',identity_cause='UNKNOWN')
        meta=dict(code=k)
        try:
            if k=='02963':raise ValueError('temporary code; SFC exclusion')
            ds,bars,factors=get(k,meta)
            calculate(k,out,ds,bars,factors,meta)
        except (requests.RequestException,ValueError,TypeError,KeyError,IndexError) as ex:
            out['error']=type(ex).__name__+': '+str(ex)[:105]
        finally:
            with open('wire.jsonl','a') as fh:fh.write(json.dumps(meta)+'\n')
        with path.open('a') as fh:fh.write(json.dumps(out,ensure_ascii=False)+'\n')
        if len(path.read_text().splitlines())%10==0:print(r['rank'],out['status'],flush=True)
        time.sleep(.35)
    rows=[json.loads(r) for r in path.read_text().splitlines()]
    assert len(rows)==len({x['code'] for x in rows})==100
    pd.DataFrame(rows).to_csv('top100.csv',index=False,encoding='utf-8-sig')
if __name__=='__main__':main()
