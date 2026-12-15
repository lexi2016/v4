from pathlib import Path
import datetime,csv,io,os,json,hashlib
h=lambda b:hashlib.sha256(b).hexdigest()
d=Path('late/evidence')
coverage=(d/'小时研究282个代码逐项核对.csv').read_bytes()
assert h(coverage)=='6b85c841643f0942faa36490e868b887e4da411e7b178f9b85d81e49e4ddfb3e'
evidence={row[0]:row[1:3] for row in list(csv.reader(io.StringIO(coverage.decode('utf-8-sig'))))[1:]}
roster=(d/'正式采集340只.txt').read_bytes()
assert h(roster)=='d60a60e4dc83a399e2e6f98869cf336d8eb1c2237cc19e843535cd0ab8353d48'
roster=set(roster.decode().splitlines())
s=Path(os.environ['L'])/'state/stage/receipts/20261215'
w=io.StringIO(newline='');writer=csv.writer(w);writer.writerow(['时段','排名','代码','08:30关联证据数','09:00关联证据数','阶段回执研究批次','阶段回执关联数','操作级别','正式资格','阶段研究加分','阶段原回执SHA256'])
counts={};all_codes=set()
for stage,hashprefix in [('STAGE_0930_0935','97119502cc2025d3'),('STAGE_0935_0940','05212984a52d81ed'),('STAGE_0940_0945','e9c781d4f6744321')]:
 b=(s/stage/'receipt.json').read_bytes();a=json.loads(b)
 assert h(b).startswith(hashprefix) and a['dispatch_mode']=='NATURAL' and a['trade_date']=='20261215' and a['stage_id']==stage
 assert a['candidate_current_sha256']=='d788713d4877f14b35194ce6510eab1077cbb23f185bffcfd5be1c59b188929e'
 m=a['markets']['A_SHARE'];assert m['requested_rows']==m['source_rows']==340 and len(m['rows'])==m['selected_rows']==10
 rows=m['rows'];assert len({x['code'] for x in rows})==10
 for x in rows:
  k=x['code'].split('.')[1];assert k in roster and x['formal_eligible'] is False and x['action_level']=='WATCH_ONLY'
  all_codes.add(k);count=evidence.get(k,['0','0'])
  writer.writerow([stage,x['rank'],x['code'],*count,x['latest_research_slot'],x['research_delta_hits'],x['action_level'],x['formal_eligible'],x['research_bonus'],h(b)])
 print(stage,'linked 0900',sum(x['latest_research_slot']=='0900' and bool(x['research_delta_hits']) for x in rows),'no bonus',sum(x['research_bonus'] is None for x in rows))
out=d/'三阶段研究证据与原始结果.csv'
if not out.exists():
 with out.open('xb') as f:f.write(w.getvalue().encode('utf-8-sig'))
assert out.read_text(encoding='utf-8-sig').splitlines()==w.getvalue().splitlines()
print('unique',len(all_codes),'bytes',out.stat().st_size,h(out.read_bytes()))
