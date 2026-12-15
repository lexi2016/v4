"""Full historical identity and timing check against the separate W11 H20 receipt."""
from matched import *
from replay import inputs,days,windows
x=inputs()
root=one('V4_W11_R08_DUALCORE_*')
refs=read(pin(root/'R08_RECEIPT.json','1f755dc2e688f87ea2079a97a6a98b8743e81ce61e32f85b183d9b6d4b5deeb5'))['artifacts']
for w,(start,stop) in windows.items():
    p=root/(w+'_tickets.csv')
    t=pd.read_csv(pin(p,refs[p.name]['sha256']),float_precision='round_trip').query("h==20 and bp==75 and arm=='Base'")
    s=x[x.date.between(start,stop)].rename(columns={'date':'signal'})
    q=t.merge(s[KEY+['buy','end','gross']],on=KEY,validate='1:1',suffixes=('_owner','_r01'))
    offset=days.index('2019-01-02')
    assert len(q)==len(t) and (q.buy_r01==q.buy_owner+offset).all()
    a=q[q.status.eq('DONE')]
    assert (a.end_r01==a.end_owner+offset).all()
    err=(a.net-((1+a.gross)*.99625/1.00375-1)).abs()
    print(w,'paired',len(q),'closed',len(a),'max_net_error',err.max())
    assert err.notna().all() and err.max()<1e-10
