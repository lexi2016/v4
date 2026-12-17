"""Read the immutable opening observation and reuse the existing score for review only."""
from pathlib import Path
import os,sys,json,hashlib,datetime
sys.path.insert(0,os.environ['S'])
from stage_center.candidate_input import read_candidate_input
from contracts.a_share_instruments import a_share_instrument_rejection
from infrastructure.a_auction_final import read_final_auction
from stage_center.selection import select_a_0925_auction
def sha(raw):return hashlib.sha256(raw).hexdigest()
base=Path(os.environ['L'])/'state';dest=Path(os.environ['B'])/'evidence'
day='20261217'
candidate=read_candidate_input(base/'data',day)
owner=read_final_auction(base/'data/stage_inputs',candidate)
print('owner',owner['status'],owner['batch_sha256'],owner['owner_committed_at'])
assert owner['receipt_sha256']=='3ae673a6281a0e13e8bcc7eefb8cc004876388b1010ccd7d5a9694f3c4671a83'
src=owner['batch'];assert src['source_authority']=='FUTU_WAITING_OPEN_TWO_PRINTS'
requested=[c for c in candidate.codes if not a_share_instrument_rejection(c)]
valid=[x for x in src['rows'] if x['code'] in requested]
rows=[dict(code=x['code'],name=x['name'],stock_name=x['name'],time=x['snapshot_ts_bjt'],amount=x['auction_amount_rmb'],open_price=x['auction_price_0925'],last_price=x['auction_price_0925'],prev_close_price=x['preclose'],volume=x['auction_volume_shares'],trade_date=day) for x in valid]
assert len(requested)==278 and len(rows)==212 and all(x['time'].startswith('2026-12-17T09:25:') for x in rows)
missing=[c for c in requested if c not in {r['code'] for r in rows}]
assert len(missing)==66
res=select_a_0925_auction(rows,day,owner['batch_sha256'],source_status='PARTIAL_WITH_ROWS',requested_rows=len(requested),missing_symbols=missing,cannot_confirm=['LATE_REVIEW_ONLY','NO_EXPLICIT_FINAL_MARKER'],source_evidence=['FUTU_WAITING_OPEN_TWO_PRINTS'])
print(type(res),list(res.keys()),len(res.get('rows',[])),str(res.get('rows',[])[:1])[:670])
orig=base/'stage/receipts'/day/'STAGE_0925/receipt.json'
d=json.loads(orig.read_bytes())
assert d['trade_date']==day and d['dispatch_mode']=='NATURAL' and d['markets']['A_SHARE']['selected_rows']==0
assert 'AUCTION_STAGE_ROOT_OR_SCOPE_UNBOUND' in d['markets']['A_SHARE']['cannot_confirm']
source={x['code']:x for x in valid}
assert res['selected_rows']==10 and len(res['rows'])==10 and not any(res[k] for k in ['production_allowed','buy_gate_updated','orders_sent'])
items=[]
for rank,r in enumerate(res['rows'],1):
 x=source[r['code']]
 assert r['formal_eligible'] is False
 items.append(dict(rank=rank,symbol=x['ts_code'],name=x['name'],score=r['score'],price=x['auction_price_0925'],gap=r['current_change_pct'],amount=x['auction_amount_rmb'],observed_at=x['snapshot_ts_bjt']))
out=dict(schema='v4.a_opening_review.v1',stage='STAGE_0925',day=day,market='A',kind='LATE_REVIEW_ONLY',RESEARCH_ONLY=True,orders_sent=False,production_allowed=False,buy_gate_updated=False,stage_selection_eligible=False,owner_sha256=owner['receipt_sha256'],batch_sha256=owner['batch_sha256'],roster_sha256=candidate.current_sha256,dispatch_sha256=sha(orig.read_bytes()),algorithm_sha256=res['algorithm_sha256'],provider=src['source_authority'],original=len(candidate.codes),eligible_family_count=len(requested),observed=len(rows),missing=len(missing),rows=items,calculated_at=datetime.datetime.now().astimezone().isoformat())
raw=(json.dumps(out,ensure_ascii=False,sort_keys=True,separators=(',',':'))+'\n').encode()
with (dest/'observation.json').open('xb') as f:f.write(raw)
print(sha(raw),[(i['symbol'],i['name'],i['score']) for i in items])
