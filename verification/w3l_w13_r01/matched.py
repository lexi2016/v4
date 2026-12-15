"""Match a frozen pair to the owner's H20 ticket export. Never infer a fill from a card."""
from core import *
KEY=['signal','leg','code']
def matched(slate,tickets,through):
    if not slate['mode'].eq('NATURAL').all() or not slate.cost_bp.eq(75).all() or not slate.horizon.eq(20).all():
        raise ValueError('drill or incompatible slate')
    left=slate[['d1','day','code','leg','original','shadow']].rename(columns={'d1':'signal'})
    if not (left.signal<left.day).all() or not left.original.eq(1).all() or not left.shadow.gt(0).all():
        raise ValueError('bad pair')
    right=tickets.query("h==20 and bp==75 and arm=='Base' and leg in ['B','O']")
    z=left.merge(right[KEY+'i buy due end status net level'.split()],on=KEY,how='left',validate='1:1')
    done=z.status.eq('DONE') & z.end.le(through)
    if (done&(~z.buy.gt(z.i)|~z.due.eq(z.buy+19)|~z.end.ge(z.due)|~np.isfinite(z.net))).any():
        raise ValueError('invalid chronology or missing outcome')
    z['state']=np.where(done,'MATURE','PENDING_H20')
    z['unit_net']=z.net.where(done)
    z['original_unit_pnl']=z.unit_net*z.original
    z['shadow_unit_pnl']=z.unit_net*z.shadow
    z['effect']=z.shadow_unit_pnl-z.original_unit_pnl
    return z[KEY+['state','level','unit_net','original_unit_pnl','shadow_unit_pnl','effect']]
def audit():
    from replay import inputs,days,windows,simulate
    root=one('V4_W11_R08_DUALCORE_*')
    refs=read(pin(root/'R08_RECEIPT.json','1f755dc2e688f87ea2079a97a6a98b8743e81ce61e32f85b183d9b6d4b5deeb5'))['artifacts']
    x=inputs()
    for w,(start,stop) in windows.items():
        path=root/(w+'_tickets.csv')
        t=pd.read_csv(pin(path,refs[path.name]['sha256']),float_precision='round_trip')
        s=x[x.date.between(start,stop)].copy()
        s['shadow']=budget(s)
        s['day']=(s.i+1).map(dict(enumerate(days)))
        s=s.rename(columns={'date':'d1'}).assign(horizon=20,cost_bp=75,original=1.,mode='NATURAL')
        end=days.index(stop)-days.index('2019-01-02')
        z=matched(s,t,end)
        mature=z[z.state=='MATURE']
        assert len(mature)==(3555 if w=='HIST' else 590)
        _,a=simulate(x,w,'Base')
        net=a.loc[a.exit.ne(''),'pnl']/a.loc[a.exit.ne(''),'paid']
        err=np.max(abs(np.sort(net)-np.sort(mature.unit_net)))
        assert err<1e-10 and z.loc[z.state!='MATURE','unit_net'].isna().all()
        assert matched(s,t,0).unit_net.isna().all()
        try:matched(s.assign(mode='RECOVERY'),t,end)
        except ValueError:pass
        else:raise AssertionError('drill accepted')
        print(w,'historical contract test only',len(s),len(mature),err,'open/unfilled',len(z)-len(mature))
if __name__=='__main__':audit()
