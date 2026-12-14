import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).absolute().parent))
from sample import *
from on_ready import on_ready
projection=json.loads((root/'evidence/D/projection.receipt.json').read_bytes())
proof=dict(market='A',signal=day,target=t,scope='OFFLINE_REPLAY',calendar=cal.sha256,generation=projection['generation'],
           paired=projection['market_info']['universe_quote_rows'],excluded=projection['factor_exclusions'])
model_pins={k:v['source_sha256']for k,v in batch['groups'].items() if v['count'] is not None}
out=Path.cwd()/'five/验收'
def call(p):return on_ready(cal,p,roots,pins,receipt,out,model_pins)
for patch in (dict(market='HK'),dict(scope='NATURAL'),dict(target=day),dict(signal='2026-12-13'),dict(generation='0'*64),dict(paired=0)):
 try:call(proof|patch)
 except ValueError:pass
 else:raise AssertionError(patch)
state,path=call(proof)
assert state in ('VERIFIED_OFFLINE','REUSED_OFFLINE')
assert call(proof)==('REUSED_OFFLINE',path)
print(state,path.name,'repeat verified, 6 negative cases denied')
