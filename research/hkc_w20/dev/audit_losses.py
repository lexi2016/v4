"""Manually reviewed owner-loss locations. Python splitlines includes PDF form feeds."""
from decimal import Decimal
from pathlib import Path
from hashlib import sha256
import csv,sys,re
path=Path(sys.argv[1])
assert sha256(path.read_bytes()).hexdigest()=='33e347f93c075be1c9a0dd63afc1dd5e79539a30bcba6806a4c16857c7000eed'
rows=[r for r in csv.DictReader(path.open()) if r['tag']=='F1' and r['decision']=='FAIL']
observed={
3245021:(1359,655832),3327784:(104,84104),3435472:(57,1743895),3498934:(27,67764),
3501993:(124,81949),3579645:(336,272502),3595841:(57,27346),9199114:(58,454101),
9208149:(57,96912),9393539:(23,3295874),9401725:(462,430654),9402181:(1297,543672),
9406158:(362,213586),9408616:(22,45434),9415778:(21,65562),9418552:(52,8542),
9610464:(443,948478),9661398:(1312,1156622),9675555:(601,697821),9679299:(1863,998421),
9682983:(486,646272),9683321:(1363,1665639),9743762:(50,4006),9884027:(22,1733311),
9895746:(263,557713),9913818:(788,8204606)}
out=[]
for r in rows:
    k=int(r['doc_id'])
    n,x=observed[k]
    text=Path(str(k)+'.txt').read_text()
    lines=text.splitlines()
    evidence=''.join(lines[n-3:n]).replace(' ','')
    assert any(s in evidence for s in ['權益','股東','擁有人','所有者']), (k,evidence)
    assert f'({x:,})' in lines[n-1] or f'-{x:,}' in lines[n-1],(k,lines[n-1])
    unit=1000000 if k in (9418552,9743762) else 1000
    fx='USD' if k in (3595841,9208149,9415778) else 'HKD' if k==9884027 else 'CNY'
    assert {'USD':'美元','HKD':'港元','CNY':'人民幣'}[fx] in re.sub(r'\s','',text)
    src=Decimal(r['profit_attributable_to_owners'])
    assert src<0 and r['publication_ts_HKT'][:10]<=r['available_trade_date']<=r['date']<='2021-12-31'
    record={j:r[j] for j in ['signal','code','date','period_end','publication_ts_HKT','doc_id','source_url','currency','profit_attributable_to_owners']}
    record.update(pdf_sha256=sha256(Path(str(k)+'.pdf').read_bytes()).hexdigest(),line=n,
      pdf_currency=fx,scale=unit,pdf_owner_profit=-unit*x,sign='NEGATIVE_MATCH',
      numeric='MATCH' if src==-unit*x else 'FX_OR_SCALE_UNVERIFIED',vendor_to_pdf_ratio=float(-src/(unit*x)),
      same_currency_label=fx==r['currency'])
    out.append(record)
assert len(rows)==31 and len(set(x['doc_id'] for x in out))==26
with open('../loss_audit.csv','w') as f:
    w=csv.DictWriter(f,fieldnames=out[0]);w.writeheader();w.writerows(out)
print('31/31 negative. numeric matches',sum(r['numeric']=='MATCH' for r in out))
