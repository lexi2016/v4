"""Read separate HK owner's research evidence, reporting aggregate status only."""
import os,json,collections,re,hashlib
from pathlib import Path
r=Path(os.environ['R'])
p=r/'HKC_W20_R06_20261214/flow/20261214_result'
q=r/'HKC_W20_R07_20261214/delivery'
records={}
def read(path,lines=False):
 assert path.resolve(strict=True)==path and not path.is_symlink()
 raw=path.read_bytes()
 records[path.name]=hashlib.sha256(raw).hexdigest()
 return [json.loads(x) for x in raw.splitlines()] if lines else json.loads(raw)
day='2026-12-14'
hub=read(Path(os.environ['HUB'])/'01_ACTIVE_DELIVERABLES/TOP200_TASK_HKC_20261214.json')
assert hub['owner']=='HKC' and hub['trade_date']==day and hub['scope']=='STATUS_ONLY_NO_LIVE_ACTION' and hub['hk_uploads_count']==0
card=read(p/'card.json')
assert card['day']==day==card['universe_date'] and card['kind']=='RETROSPECTIVE_ONLY'
for v in (hub,card):
 assert v['orders_sent'] is v['production_allowed'] is False and v['FIT']==0 and v['RESEARCH_ONLY'] is True
seed=read(p/'next_seed.json')
assert seed['source_day']==day and seed['mode']=='RECHECK_ONLY_NO_BYPASS'
cases=read(q/'HKC_W20_R07_20261214.v4.jsonl',True)
for rows in [card['watch'],seed['rows'],cases]:
 assert len(rows)==len({i['code'] for i in rows}) and all(re.fullmatch(r'HK\.[0-9]{5}',i['code']) for i in rows)
assert len(cases)==len({i['case_id'] for i in cases})==20 and all(i['trade_date']==day and i['lesson_tag'] and i['evidence'] and i['funnel_result']for i in cases)
print(json.dumps(dict(market='HK',day=day,lesson_rows=len(cases),lessons=collections.Counter(i['lesson_tag'] for i in cases),
 watch_rows=len(card['watch']),watch_scope=card['kind'],next_recheck=len(seed['rows']),recheck_scope=seed['mode'],hub=[v['status'] for v in hub['tasks']],
 raw_rows_exported=0,sha256=records,auto_preopen='NOT_PROVEN',status='PARTIAL'),ensure_ascii=False,indent=2))
