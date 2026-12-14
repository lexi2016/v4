"""Compare a frozen manual page against retrieved evidence after inference."""
import csv,json,sys
from pathlib import Path
if not __debug__:raise RuntimeError("validation requires assertions")
root=Path(sys.argv[1])
r=json.loads((root/'result.json').read_bytes())
hits=r['hits']
match=hits[r['ranking']['03310']['lock'][0]['index']]
items=match['facts']['rows']
assert len(items)==2
checks=[('page',7,match['page']),('subtotal',18692800,match['facts']['subtotal'])]
for i,(who,count) in enumerate([('Digital Vista',16818800),('SpreadCom',1874000)]):
    for k,ref in dict(holder=who,shares=count,last='2026-11-26',unrestricted_calendar_date='2026-11-27').items():
        checks.append((f'row{i+1}_{k}',ref,items[i][k]))
with (root/'manual.csv').open('w') as h:
    w=csv.writer(h)
    w.writerow(['field','reference','observed','equal','manual_seconds','parse_seconds_both_03310_pdfs'])
    for k,ref,got in checks:w.writerow([k,ref,got,ref==got,'UNKNOWN',r['parse_s']['03310']])
assert all(a==b for _,a,b in checks)
with (root/'six.csv').open('w') as h:
    w=csv.writer(h)
    w.writerow('code pdfs cornerstone_page holders shares last calendar_next profit_basis amount_magnitude unit profit_page placing_or_rights regulatory_inquiry ipo_review_fragments parse_seconds'.split())
    for code,seconds in r['parse_s'].items():
        block=[a for a in hits if a['code']==code]
        lock=next(a for a in block if 'rows' in a['facts'])
        f=lock['facts']
        assert len({i['last'] for i in f['rows']})==1
        profit=next(a for a in block if '中期' in a['title'] and 'amount' in a['facts'])
        def status(topic):return 'REVIEW' if any(a['topic']==topic for a in block) else 'UNKNOWN'
        w.writerow([code,sum(a['code']==code for a in r['documents']),lock['page'],len(f['rows']),f['subtotal'],
                    f['rows'][0]['last'],f['rows'][0]['unrestricted_calendar_date'],
                    *[profit['facts'][k] for k in ('basis','amount','unit')],profit['page'],
                    status('placing'),status('regulator'),sum(a['topic']=='ipo_review' for a in block),seconds])
print('03310 p7 checks',len(checks),'PASS')
