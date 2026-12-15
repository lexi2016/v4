"""Read-only official observation, independent of scheduled jobs."""
import sys
import pandas as pd
from rank046 import ROOT,one,Z,digest,sources,read,save,csv
from archetype_data import PATTERN

def reconcile():
    f=one(ROOT['F'],'HTFZ_LIVE_WATCHLIST_*.csv')
    assert digest(f)=='c94e47b1e2ca9c75609b0d329c84069c8acb5d48b5e2e415e93c2258b57fc821'
    a=pd.read_csv(f)
    assert len(a)==a.代码.nunique()==10 and a.观察日.eq('2026-12-15').all()
    _,pin,_=sources()
    src=pin('/ops/research_panel_top200.py')
    pin('/ops/_a_share_daily_sync_parts/official_daily_package.py')
    sys.path.insert(0,str(src.parents[1]))
    from ops.research_panel_top200 import official_quotes
    ref=ROOT['P']/'receipts/a_sync_authority/official_daily/20261215/input.json'
    info=read(ref)
    assert info['previous_session']=='20261214'
    q,owner=official_quotes(dict(path=str(ref),sha256=digest(ref)),20261215)
    x=pd.DataFrame(q.values())
    x=x[x.symbol.str.fullmatch(PATTERN)&x.eligible_for_daily_gain_rank].sort_values(
        ['change_pct','symbol'],ascending=[False,True])
    x['board_rank']=range(1,len(x)+1)
    w=a[['排名','代码','名称','收盘价','破T0低点预警']].merge(x,on=None,left_on='代码',
        right_on='symbol',how='left',validate='1:1')
    w['gross']=100*(w.close/w.open-1)
    w['net75']=(w.gross-.75).mask(w.high.eq(w.low)&w.close.gt(w.prev_close))
    w['net60']=w.net75+.15
    w['break_close']=w.close<w['破T0低点预警']
    y=w[['排名','代码','名称','收盘价','prev_close','open','low','close','change_pct',
         'board_rank','gross','net75','net60','破T0低点预警','break_close']]
    csv(y,'today')
    save(Z/'today.json',dict(frozen=digest(f),input=digest(ref),package=info['package']['sha256'],
        reader=digest(src),universe=len(x),rows=len(y),file=digest(Z/'today.csv')))
    print(y.to_string(index=False))
    print(y[['change_pct','gross','net75','net60']].mean())
if __name__=='__main__':
    reconcile()
