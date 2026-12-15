"""Read-only marginal failure attribution. Never used by the four screens."""
import pandas as pd
import numpy as np
from binding import CASES, DATES, PACK, ROOT, quotes, save
from patterns import original, previous_white, repair, b_diagnosis


def inspect(day):
    ns=original(day)
    a,_,manifest = ns["source"](DATES[0])
    a=ns["regime"](ns["prev10"](manifest),ns["volmerge"](a,DATES[0]))
    if day==DATES[1]:
        new,_,manifest=ns["source"](day)
        a=ns["regime"](a,ns["volmerge"](new,day))
    dates=sorted(d for d in PACK if d<=day)
    derived=pd.read_csv(ROOT["X"]/f"BCD-{day}.csv",index_col="code")
    astra=pd.read_csv(ROOT["X"]/f"A-{day}.csv",index_col="code")
    shortlist=a[a.index.isin(derived.index)&(a.r20<0)&(a.W<=a.close)&(a.close<a.Y)]
    pool=set(shortlist.index)|set(CASES)|set(astra.index[astra.A])
    whites=previous_white(manifest,dates[-6:-1],pool)
    raw=pd.concat([quotes(d,pool).drop(columns="name") for d in dates])
    ns["packages"]=lambda universe:raw.itertuples(index=False,name=None)
    stock=ns["enrich"](pool)
    near=[]
    features={}
    for code in sorted(pool):
        if code not in a.index:
            continue
        r=a.loc[code]
        x=stock[code]
        ok,key,gap,diag=repair(r,x,whites,dates)
        if code in shortlist.index:
            assert (ok is True)==derived.at[code,"D"]
            if diag=="白线没上拐":
                near.append(code)
        if code in CASES or (code in astra.index and astra.at[code,"A"]):
            t=x.loc[x.day==key]
            z=x.tail(10)
            features[code]=dict(name=r["name"],W=r.W,Y=r.Y,vr5=r.vr5,vr20=r.vr20,
                body=r.body,amp=r.amplitude_pct,r20=r.r20,r60=r.r60,
                B_why=b_diagnosis(r,x,[]) if code in derived.index else "不在BCD基础池",
                S1days=z.day[z.s1].tolist(),limitdays=z.day[z.limit].tolist(),
                D_key=key,D_why=diag,dist=gap,
                key_return=float(t.ret.iloc[0]) if len(t) else None,
                key_vr=float(t.vr.iloc[0]) if len(t) else None)
    return dict(day=day,only_white_slope_missing=near,features=features)


if __name__=="__main__":
    for d in DATES:
        report=inspect(d)
        print(d,len(report["only_white_slope_missing"]),flush=True)
        save(ROOT["X"]/f"notes-{d}.json",report)
