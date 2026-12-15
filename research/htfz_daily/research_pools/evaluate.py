"""Post-freeze cohort comparison. No next-day fields enter signal generation."""
import io
import json
import numpy as np
import pandas as pd

from binding import ROOT, CASES, DATES, checked, digest, quotes, read, save

ARCHIVE="fedccc2a4e5b66fa740a9cab88e62b9f9b0f4771944731715396a6fb94e0814a"
BOARD="825200bfdf9bab6fa0646aaada879452211beefad1aa785bd27ebe9deda9628e"
X=ROOT["X"]


def frames():
    for line in (X/"SIGNALS.sha256").read_text().splitlines():
        sha, fn=line.split()
        assert digest(X/fn)==sha
    result={}
    for day in DATES:
        a=pd.read_csv(X/f"A-{day}.csv",index_col="code",dtype={"A_T0":str})
        b=pd.read_csv(X/f"BCD-{day}.csv",index_col="code",dtype={"ref":str,"D_key":str,"B_key":str})
        assert a.index.is_unique and b.index.is_unique
        f=b.join(a,how="outer",rsuffix="_a")
        f["name"]=f.name.fillna(f.name_a)
        f["close"]=f.close.fillna(f.close_a)
        for k in ("A","B","B10","C","D","price_only","A_valid","B_valid","C_valid","D_valid"):
            f[k]=f[k].eq(True)
        # Independent coverage audit only constrains comparison sets.
        for route,excluded in read(X/f"complete-{day}.json").items():
            assert not f.loc[excluded,route].any()
            f.loc[excluded,route+"_valid"]=False
        assert (f.B10<=f.B).all() and f.B10.sum()==10
        f["primary"]=f.A|f.B10|f.C|f.D
        f["full"]=f.A|f.B|f.C|f.D
        f["all_valid"]=f.A_valid&f.B_valid&f.C_valid&f.D_valid
        f["C_order"]=f.loc[f.C].sort_values(["p","v","ref","code"],ascending=[False,False,False,True]).assign(num=lambda x:np.arange(len(x))+1).num
        f["D_order"]=f.loc[f.D].sort_values(["dist","code"]).assign(num=lambda x:np.arange(len(x))+1).num
        result[day]=f
    return result


def outcome(f):
    board=json.loads(checked(ROOT["T"]/"TOP200_CROSS_LINE_BOARD_20261214.json",BOARD))
    ranks={x["code"]:x["rank"] for x in board["top200_five_buckets"]["rows"]}
    old=pd.read_csv(io.BytesIO(checked(ROOT["O"]/"HTFZ_TOP200_20261214_形态全表.csv",ARCHIVE)),index_col="代码")
    assert len(ranks)==len(old)==200 and old.index.is_unique
    assert all(ranks[c[:6]]==v for c,v in old["12/14榜单名次"].items())
    inter=old.join(f.loc[f.C_valid],how="inner")
    assert (inter.C==inter["截至12/11分类"].eq("量价相似")).all()
    assert (inter.price_only==inter["截至12/11分类"].eq("价格相似")).all()
    matched=inter[inter.C|inter.price_only]
    assert np.allclose(matched.p,matched["截至12/11价格相关"],atol=1e-6,rtol=0)
    assert np.allclose(matched.v,matched["截至12/11量相关"],atol=1e-6,rtol=0)
    x=quotes(DATES[1]).set_index("code")
    f["ret"]=100*(x.c/x.prev-1)
    f["pos"]=f.index.map(old["12/14榜单名次"])
    f["hit"]=f.pos.notna()
    assert f.loc[f.hit,"ret"].notna().all()
    print("compare",len(inter),len(matched))
    return old


def stats(f):
    rows=[]
    for k,valid in [("A","A_valid"),("B10","B_valid"),("B","B_valid"),("C","C_valid"),("D","D_valid"),
                    ("price_only","C_valid"),("primary","all_valid"),("full","all_valid")]:
        flag=f[k]
        for label,mask in [("选中",flag & f[valid]),("同口径未选",~flag & f[valid])]:
            sample=f[mask]
            y=sample.ret.dropna()
            rows.append(dict(route=k,group=label,n=len(sample),priced=len(y),up=int(y.gt(0).sum()),
                 nonpositive=int(y.le(0).sum()),mean=y.mean(),median=y.median(),
                 hit=int(sample.hit.sum()),in_board=int((f[valid]&f.hit).sum()),
                 common_n=int((flag&f[valid]).sum()),common_hit=int((flag&f[valid]&f.hit).sum())))
        assert k in ("primary","full") or not (flag&~f[valid]).any()
    return pd.DataFrame(rows)


if __name__=="__main__":
    pools=frames()
    f=pools[DATES[0]]
    old=outcome(f)
    print(stats(f).to_string(index=False))
    print(f.loc[f.full&f.hit,["name","A","B","B_rank","C","D","pos","ret"]].sort_values("pos").to_string())
    print(f.loc[f.A,["name","ret"]])
    for d,g in pools.items():
        print(d,int(g.primary.sum()),int(g.full.sum()),int(g.all_valid.sum()))
