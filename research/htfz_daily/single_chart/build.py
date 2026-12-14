"""Emit two offline files. All price and signal data are embedded only in the local delivery."""
import os,json,hashlib
from pathlib import Path
import pandas as pd
from scan import inputs,adjust,features,ledger,anchors
root=Path(__file__).parent
out=Path(os.environ['W'])
raw,events,days,audit=inputs()
x=features(adjust(raw,events))
tab=ledger(x,days)
assert len(x)==7511 and len(tab)==27 and tab['异动K'].nunique()==15
tab['备注']='单股票价回放；A2未计算；ST未核项仅为量价触发；最高为毛涨幅，收盘净收益买45卖30bp'
tab['日线序号']=list(x.index[x.hit])
tab['日历序号']=list(x.loc[x.hit,'i'])
keys='day qo qh ql qc v W Y c ret vr5 vr amp body dy r60 m20 key s1 T why keywhy st hit gap'.split()
def rows(df):return json.loads(df.to_json(orient='records',double_precision=7,force_ascii=False))
markers=[dict(i=int(r.日线序号),route='B') for r in tab.itertuples()]
payload=dict(keys=keys,data=json.loads(x[keys].to_json(orient='values',double_precision=7,force_ascii=False)),
             records=rows(tab),anchors=anchors,audit=audit,markers=markers)
html=(root/'view.html').read_text().replace('/*SCRIPT*/',(root/'view.js').read_text())
html=html.replace('__PAYLOAD__',json.dumps(payload,ensure_ascii=False,separators=(',',':'),allow_nan=False).replace('</','<\\/'))
assert len(html.encode())<9000000
for name,content in [('HTFZ_039_000547_FULL_HISTORY_SIGNALS.html',html.encode()),('HTFZ_039_000547_SIGNALS.csv',tab.drop(columns=['日线序号','日历序号']).to_csv(index=False,float_format='%.6f',lineterminator='\r\n').encode('utf-8-sig'))]:
    (out/name).write_bytes(content)
    print(name,len(content),hashlib.sha256(content).hexdigest())
(out/'audit.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2))
