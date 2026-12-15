"""Compute A in memory. No universe list or market filter from a blind test."""
import gc
import math
import sys
import types
from bisect import insort
from collections import Counter
from itertools import groupby
from statistics import median

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from binding import ROOT, CASES, PACK, DATES, checked, digest, definitions, quotes, save

PINS = {
    "common": ("fae4c2ca90bf60286606e051ea303caaf4a394d2747c71350cb8bafa51463fe4", "dna segment stock below"),
    "base": ("57914e1e72b67f69df89c0b33141adfd677dd77dd634c6787e6bc1d2cf09e288", "features events"),
    "select": ("6c79b4dafad6a8e8f92989b58375a558972bfee712175b70c7a19651ed1ce002", "score candidates selections")
}
KEYS = ["trade_date", "ts_code"]
FIELDS = "raw_open raw_high raw_low raw_close volume amount qfq_relative_factor trade_status st_flag".split()


def formulas(env):
    for name, (sig, names) in PINS.items():
        text = checked(ROOT["A"] / (name + ".txt"), sig).decode()
        if name == "base":
            assert text.count("(z.rs>=.75)&regime") == 1
            text = text.replace("(z.rs>=.75)&regime", "(z.rs>=.75)")
        definitions(text, names.split(), env)


class ByStock:
    def __init__(self, arrays, codes, days):
        self.arrays, self.codes, self.days = arrays, codes, days

    def groupby(self, col):
        assert col == "ts_code"
        for j, code in enumerate(self.codes):
            yield code, pd.DataFrame(dict(trade_date=self.days, **dict(zip(FIELDS, self.arrays[:, j]))))


def history(asof, sample=False):
    import json
    reader_dir = ROOT["ST"].parent / "src"
    assert digest(reader_dir/"reader.py") == "9768de7f793116ac712e88bbdd30e18eff875aee9decde989bb2d00fffca1899"
    sys.path.insert(0, str(reader_dir))
    import reader
    cfg = reader.contract()
    days = [d for d in cfg["calendar"] if "20220101" <= d <= asof]
    assert days[-1] == DATES[0]
    if asof == DATES[1]:
        days.append(asof)
    manifest = json.loads(checked(ROOT["PK"]/"PK20Y_PROP_QFQ_POOL_MANIFEST.json",
        "b3900c17d07b52c9e71868a907d424c485792ef026dd8ae2be46771e9639512b"))
    p = ROOT["PK"]/"PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet"
    assert digest(p) == manifest["files"][p.name]["sha256"]
    pf = pq.ParquetFile(p)
    assert pf.num_row_groups == 26
    tail = {d: quotes(d) for d in days if d > "20261204"}
    names = tail[asof].set_index("code").name
    codes = set(names.index)
    for y in range(2022, 2027):
        path = reader.checked(reader.DATA / f"status/{y}.parquet")
        codes.update(pq.read_table(path, columns=["ts_code"])["ts_code"].unique().to_pylist())
    codes = sorted(c for c in codes if 0 <= reader.board(c) <= 3)
    if sample:
        codes = sorted(set(codes[::45]) | set(CASES))
    cube = np.full((len(FIELDS),len(codes),len(days)),np.nan)
    ci, di = pd.Index(codes), pd.Index(days)
    audit = {"PK":manifest["files"][p.name]["sha256"],"years":{}, "extension":{}}
    for y in range(2022, 2027):
        path = reader.DATA / f"status/{y}.parquet"
        sub = reader.table(path, KEYS+FIELDS[-2:],str(y)+"0101",min(asof,str(y)+"1231"),None)
        groups = [16+2*(y-2022),16+2*(y-2022)+1]
        part = pf.read_row_groups(groups, columns=KEYS+FIELDS[:7], use_threads=False).to_pandas()
        part.trade_date = pd.to_datetime(part.trade_date).dt.strftime("%Y%m%d")
        for a, start, stop in [(sub,7,9),(part,0,7)]:
            assert not a.duplicated(KEYS).any() and a.trade_date.str.startswith(str(y)).all()
            i,j = ci.get_indexer(a.ts_code),di.get_indexer(a.trade_date)
            ok = i >= 0
            assert j.min() >= 0
            for k in range(start,stop):
                cube[k,i[ok],j[ok]] = a[FIELDS[k]].to_numpy(dtype=float,na_value=np.nan)[ok]
            if start == 0:
                audit["years"][str(y)] = [int(ok.sum()), int((~ok).sum()),
                    int(np.isnan(cube[7,i[ok],j[ok]]).sum()),cfg["pins"][str(path)][1]]
        del a,sub,part,i,j,ok
    for d, rows in tail.items():
        k = days.index(d)
        data = rows.loc[rows.code.isin(codes)].set_index("code")
        i = ci.get_indexer(data.index)
        past = cube[3,i,:k]
        last = k-1-np.argmax(np.isfinite(past[:,::-1]),axis=1)
        ratio = cube[3,i,last]/data.prev.to_numpy()
        fac = np.where(np.isfinite(ratio),cube[6,i,last]*ratio,1.)
        for j, col in enumerate("o h l c v m".split()):
            cube[j,i,k] = data[col]
        cube[6,i,k] = fac
        if d == DATES[1]:
            cube[7,i,k] = 1.
            cube[8,i,k] = data.name.str.upper().str.contains("ST|退").where(data.name.ne("")).to_numpy(float,na_value=np.nan)
        audit["extension"][d] = [len(i), int((abs(ratio-1)>1e-5).sum()), int(np.isnan(cube[7,i,k]).sum()), PACK[d]]
    gc.collect()
    return cube, codes, days, names, audit


def replay(asof, sample=False):
    assert asof in DATES
    cube,codes,days,names,audit = history(asof,sample)
    print("bound", len(codes), len(days), audit, flush=True)
    ro,rh,rl,rc,v,m,fac,status,st = cube
    valid = ((status==1)&(np.minimum.reduce([ro,rl,v,m,fac])>0)
             &(rh>=np.maximum(rc,ro))&(rl<=np.minimum(rc,ro)))
    env = dict(globals(), N=len(days), dates=np.array(days), days=days,
        dates64=pd.to_datetime(days,format="%Y%m%d").to_numpy(), allref=codes,
        cc=np.where(valid,rc*fac,np.nan), normal=st==0, amounts=np.where(valid,m,np.nan),
        px=ByStock(cube,codes,days))
    formulas(env)
    make_stock = env["stock"]
    def projected(code, block, cut):
        z = make_stock(code, block, cut)
        for k in "status st upper lower cents raw fac opknown buy sell nr nr20 hh gap s1".split():
            delattr(z,k)
        return z
    env["stock"] = projected
    n = len(days)
    ss,rank_n,md_n,regime = env["features"](n)
    start = next(j for j,d in enumerate(days) if d.startswith("2026"))
    assert rank_n[-1] >= 50
    items,seed = env["selections"](ss,start,n)
    selected = {x["code"]:x for x in items if x["k"]==n-1}
    hist = [s[3][1] for s in seed]+[x["scores"][1] for x in items if x["k"]<n-1]
    th = median(hist)
    records = []
    for code,z in ss.items():
        eligible = bool(z.safe[-1] and np.isfinite(z.rs[-1]))
        if not eligible and code not in CASES:
            continue
        x = selected.get(code)
        if x:
            assert x["prior"]==len(hist) and th==x["thresholds"][1] and eligible
        prior = np.flatnonzero(z.fires[0,-6:-1])
        records.append(dict(code=code, name=names.get(code,""), close=rc[codes.index(code),-1],
            A_valid=eligible, RS=z.rs[-1], recent_T0=",".join(days[n-6+j] for j in prior),
            A_T0=days[x["t"]] if x else "", ASTRA=x["scores"][1] if x else np.nan,
            A_threshold=th, A=bool(x and x["astra"])))
    out=pd.DataFrame(records)
    audit.update(day=asof, sessions=n, seed=len(seed), prior=len(hist), threshold=th,
        rankN=int(rank_n[-1]), eligible=int(out.A_valid.sum()), C1=len(selected),
        A=int(out.A.sum()), inner_original_regime=bool(regime[-1]), first=days[0],
        asof_names=len(names), prior_end=days[n-2])
    print(audit, out[out.A|out.code.isin(CASES)].head(20).to_string(index=False), flush=True)
    if not sample:
        out.to_csv(ROOT["X"]/f"A-{asof}.csv", index=False,mode="x")
        save(ROOT["X"]/f"A-{asof}.json",audit)


if __name__ == "__main__":
    replay(sys.argv[1],"--sample" in sys.argv)
