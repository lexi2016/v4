"""Decompose P1 versus R09G on the identical matched H20 tape."""
from replay import *
x=inputs()
out=[]
for w in windows:
    d,t=simulate(x,w,'B_only')
    for arm in ('A','B','U'):
        alt,b=simulate(x,w,arm)
        assert t.index.equals(b.index)
        diff=b.pnl-t.pnl
        closed=t.exit.ne('')
        big=t.gross.ge(.3-1e-12)
        split={'bull':big,'other_win':closed&~big&t.pnl.ge(0),'loss':closed&t.pnl.lt(0),'open':~closed}
        assert sum(v.astype(int) for v in split.values()).eq(1).all()
        rec=dict(window=w,arm=arm,delta_pp=100*diff.sum(),**{k+'_pp':100*diff[v].sum() for k,v in split.items()},
                 stale_pp=100*diff[t.stale.gt(0)].sum(),stale=int(t.stale.sum()),min_scale=alt.scale.min())
        assert abs(rec['delta_pp']-sum(rec[k+'_pp'] for k in split))<1e-10
        out.append(rec)
z=pd.DataFrame(out)
m=pd.read_csv('metrics.csv')
chk=z.merge(m,on=['window','arm'],validate='1:1')
assert len(chk)==6 and abs(chk.delta_pp_x-chk.delta_pp_y).max()<1e-10
print(z.round(6).to_string(index=False))
z.to_csv('residual.csv',index=False)
