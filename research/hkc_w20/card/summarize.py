"""Offline checks, no network. Use a single source window per security."""
from pathlib import Path
from collections import Counter
import hashlib,json,csv,os
import pandas as pd
def load(f):
    return [json.loads(x) for x in Path(f+'.jsonl').read_text().splitlines()]
def bycode(name):
    rows=load(name)
    m={x['code']:x for x in rows}
    assert len(m)==len(rows)
    return m
def save(p,doc):
    Path(p).write_text(json.dumps(doc,indent=2,ensure_ascii=False))
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
primary=bycode('audit')
short=bycode('segments')
docs=bycode('notices')
raw1=bycode('wire')
raw2=bycode('segment_wire')
assert len(primary)==100 and len(short)==73 and all(x['same'] for x in raw2.values())
assert set(docs)=={k for k,r in primary.items() if r['prior']=='DAY_IDENTITY'} and len(docs)==59
old=Path(os.environ['W'])/'card/top100.csv'
assert digest(old)=='4f51d5c3a487eb14f6882bed470bad437f5e0eb0ad5446ec561f89ac2e02363d'
prior={x['code'][3:]:x for x in csv.DictReader(old.open(encoding='utf-8-sig'))}
assert list(primary)==list(prior)
seen=Counter()
table=[]
for k,r in primary.items():
    a=prior[k]
    selected=short.get(k,r)
    m=raw2.get(k,raw1[k])
    assert (a['rank'],a['name'],a['official'])==(r['rank'],r['name'],r['veto'])
    typ='R01_HASH_MATCH' if k in short else 'ADJ_D1' if 'bars' in r else 'NONE'
    x=dict(rank=r['rank'],code='HK.'+k,name=r['name'],official=a['official'],official_url=a['links'],
           lock_or_notice=a['lock_or_notice'],listing=r['listing'],expected=r['cap'],
           primary_n=r.get('bars'),primary_invalid=r.get('invalid'),primary_error=r.get('error',''),
           source=typ,prior_basis=r['prior'],response_sha=m.get('sha256',''),raw_id=m.get('projection',''))
    x.update({key:val for key,val in selected.items() if key not in ('code','rank','cap','identity_cause','nonidentity_prior','action_prior')})
    x['pass250']=False
    if k in docs:
        assert 'error' not in docs[k] and r['identity_cause']=='NO_EVENT_OBSERVED'
        x['action_review']={'06872':'NO_FINAL_DIVIDEND','06067':'EX_DATE_TBA','02476':'EX_DATE_TBA'}.get(k,'NO_MATCHING_TITLE')
        if x['action_review']=='NO_MATCHING_TITLE':assert not docs[k]['hits']
        x['factor_status']='NO_ADJUSTMENT_OBSERVED_NOT_CERTIFIED'
        x['title_count']=docs[k]['n']
    if k in ('03355','01879'):x['hold_flag']='高位严禁追高'
    seen[x['status']]+=1
    table.append(x)
out=pd.DataFrame(table)
out.to_csv('top100_r02.csv',index=False,encoding='utf-8-sig')
out[out.prior_basis=='DAY_IDENTITY'].to_csv('identity59.csv',index=False,encoding='utf-8-sig')
assert len(out)==100 and sum(out.official!='')==13
eq=[]
for col in out:
    if not col.endswith('_diff'):continue
    name=col[:-5]
    eq.append(dict(indicator=name,observations=int(out[name+'_n'].sum()),differences=int(out[col].sum()),
                   mismatched_names=int((out[col]>0).sum()),max_abs_error=out[name+'_err'].max() if name+'_err' in out else None))
pd.DataFrame(eq).to_csv('equivalence.csv',index=False)
sources=['requests','probe','check','check2','issue','guarded_sample','wire','segment_wire']
audit=[]
for name in sources:
    for r in load(name):
        if not r.get('request') and not r.get('url'):continue
        assert r['start_date']=='2026-01-01' and r['end_date']=='2026-12-11'
        assert r.get('outside',0)==0 and r.get('n2025',0)==0
        if 'first' in r:assert r['start_date']<=r['first']<=r['last']<=r['end_date']
        r['log']=name
        r['class']='DATED' if 'first' in r else 'NO_SERIES_00668' if r.get('code')=='00668' and r.get('http')==200 else 'CONNECTION_FAILED'
        audit.append(r)
assert all(x['class']!='CONNECTION_FAILED' or 'eastmoney' in str(x) for x in audit)
save('boundary.json',dict(scope='R02 only. HK dated K-line rows and action dates, not opaque HTTP metadata or system telemetry.',
    dated_response_rows=sum(r.get('count',r.get('n',0)) for r in audit),
    count=len(audit),request_classes=dict(Counter(x['class'] for x in audit)),start_date='2026-01-01',end_date='2026-12-11',
    dated_2025_rows=0,dated_2025_response_bytes=0,out_of_window_rows=0,discarded_2025_rows=0,
    futu_history_calls=0,quota_used=0,sha256={n:digest(n+'.jsonl') for n in sources},
    complete_250=0,max_possible=234,primary_coverage=sum(x.get('bars',0)>0 for x in primary.values()),
    primary_invalid_series=sum(x.get('invalid',0)>0 for x in primary.values()),
    full_calendar_valid=sum(x.get('bars')==int(x['cap'] or 0) and x.get('invalid')==0 for x in primary.values()),
    rows=dict(seen),matched_segments=len(short),official_vetoes=13,HKEX_title_reviews=len(docs),
    top100_sha256=digest('top100_r02.csv')))
print(seen,Counter(x['class'] for x in audit))
