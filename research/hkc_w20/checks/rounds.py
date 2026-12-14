"""Summarise existing DEV outputs. No quote-reader imports or strategy reruns."""
import pandas as pd
from pathlib import Path
import sys,hashlib,json

def main(out,roots):
    rows=[];detail=[];pins={}
    for i,root in enumerate(roots,1):
        path=root/'dev/stats'
        def table(name):
            p=path/(name+'.csv')
            pins[f'R0{i}/'+p.name]=hashlib.sha256(p.read_bytes()).hexdigest()
            return pd.read_csv(p)
        m,d,f,p,h=map(table,['master','daily','fills','positions','holm'])
        assert d.date.between('2018-01-01','2021-12-31').all() and f.code.str.startswith('HK.').all()
        for r in m[m.ticks==5].itertuples():
            def group(x):return x[(x.tag==r.tag)&(x.ticks==5)]
            day,tr,lot=map(group,[d,f,p])
            assert len(day)==903 and not day.residual.any()
            pnl=(lot.sale+lot.mv-lot.cost-lot.carry).groupby(lot.code).sum().sort_values(ascending=False)
            assert pnl.sum()==day.nav.iloc[-1]-100000000
            turn=tr.gross.sum()*.5/day.nav.mean()*365.25/1457
            first=m[(m.ticks==1)&(m.tag==r.tag)].iloc[0]
            if hasattr(r,'turnover'):assert abs(r.turnover-turn)<1e-9
            rows.append(dict(run='R0'+str(i),tag=r.tag,T1=first.total,T5=r.total,DD5=r.mdd,turn5=turn,
               exposure5=(day.mv/day.nav).mean(),idle5=(day.held==0).mean(),buys5=(tr.side=='B').sum(),
               fills5=len(tr),closed5=r.closed,win5=r.win_rate,payoff5=r.payoff,
               ex1=r.total-pnl.iloc[0]/1e8,ex3=r.total-pnl.head(3).sum()/1e8,
               top3=' '.join(pnl.head(3).index),holm=h.set_index('tag').holm.get(r.tag)))
            if r.tag in ['COMBO','WIDE','DELAY','CAP20']:
                risk=group(table('risk'))
                req=group(table('requests'))
                detail.append(dict(tag=r.tag,mean_n=day.held.mean(),per_position=(day.mv/day.nav).sum()/day.held.sum(),
                  scale_mean=risk.multiplier.mean(),scale_lt1=(risk.multiplier<1).sum(),room_zero=(risk.room==0).sum(),
                  mean_buy_hkd=tr[tr.side=='B'].gross.mean()/100,requests=req.reason.value_counts().to_dict(),
                  sell_reasons=tr[tr.side=='S'].reason.value_counts().to_dict()))
    pd.DataFrame(rows).to_csv(out/'rounds.csv',index=False,float_format='%.9f')
    pd.DataFrame(detail).to_csv(out/'exposure.csv',index=False)
    (out/'source_hashes.json').write_text(json.dumps(pins,indent=2))
if __name__=='__main__':
    if not __debug__:raise RuntimeError('checks required')
    main(Path(sys.argv[1]),list(map(Path,sys.argv[2:])))
