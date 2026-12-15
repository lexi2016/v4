"""Recover only completed signal outputs after the interpreter's denied .pyc probe."""
from guard import Z,SRC,write,sha,datetime,json,pd
pins={'counts.csv':'7a3d8f5b4aa3b91eaf9ac3e12472a328cadf86bbf211084f944ff5b889d82071',
      'frozen.csv':'78d92f0ab3a3468d3bee2928987a87ac433f3982086da0900eba42f6a81c45a9',
      'live.csv':'143d431087053723f94d46bcb868113396f1dd5b7947010230ae4029a6ca4cbe'}
assert all(sha(Z/k)==v for k,v in pins.items())
log=json.loads((Z/'audit_select055_486.json').read_text())
assert log['denied']==['market.cpython-314.pyc'] and len(log['files'])==4
f=pd.read_csv(Z/'frozen.csv')
p=pd.read_csv(Z/'prefix.csv')
pd.testing.assert_frame_equal(p[p['rank']<=10].reset_index(drop=True),f[f.day<=20260807].reset_index(drop=True))
assert len(f[f.day==20261215].query('layer==2'))==20
write('seal.json',dict(at=datetime.now().astimezone().isoformat(),plan=sha(SRC/'PLAN.md'),prefix=len(p),files=pins,
    source={k:sha(SRC/k) for k in ['market.py','guard.py','select055.py','seal055.py']},inputs=log['files'],
    evidence='same outputs recovered after denied cache probe, prefix equality and 3 hashes verified'))
print(sha(Z/'seal.json'))
