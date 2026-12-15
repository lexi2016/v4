"""Export offline research tables. No live path, service, or scheduler writes."""
from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd

from binding import DATES, ROOT, CASES, read, save, digest
from evaluate import frames, outcome, stats, X, ARCHIVE, BOARD

COLUMNS = dict(name="名称", group="分组", close="收盘",ret="次日涨跌%",pos="次日榜名次",
               RS_pct="RS分位%", A_T0="A关键日",ASTRA="ASTRA",A_threshold="A门槛",
               B_rank="B序",B_score="B评分",B_key="B关键日",C_order="C序",ref="参照启动日",
               p="价格相关",v="量相关",D_order="D序",dist="距黄线ATR",D_key="D形态日",
               W="白线",oldW="昨白线",Y="黄线",r20="20日涨跌%",r60="60日涨跌%",
               vr5="VR5",vr20="VR20",amp="振幅%",body="实体%",risk_S1="10日S1",risk_steps="10日阶梯风险",
               B_why="B未过项",D_why="D未过项",unverified="未覆盖或缺证")
LABELS={"A":"A 双解锁","B10":"B 前十","B":"B 全部","C":"C 量价相似","D":"D 低位修复",
        "price_only":"仅价格相似","primary":"去重主表","full":"含 B 全部去重"}


def labels(row):
    return " · ".join(z for ok,z in [(row.A,"A"),(row.B10,"B前十"),(row.B and not row.B10,"B候补"),
        (row.C,"C"),(row.D,"D"),(row.price_only,"仅价")] if ok) or "未选"


def enrich(f,day):
    notes=read(X/f"notes-{day}.json")
    for code,extra in notes["features"].items():
        for k in set(extra).intersection(COLUMNS):
            if code in f.index and pd.isna(f.at[code,k]) and extra[k] is not None:
                f.at[code,k]=extra[k]
    f["RS_pct"]=100*f.RS
    f["group"]=f.apply(labels,axis=1)
    f["unverified"]=f.apply(lambda r:"/".join(k for k in "ABCD" if not r[k+"_valid"]),axis=1)
    f["A_threshold"]=f.A_threshold.where(f.ASTRA.notna())
    for k in ["risk_S1","risk_steps"]:
        f[k]=f[k].map({True:"有",False:"无"})
    for k in ["B_why","D_why"]:
        f[k]=f[k].str.replace("boards","连续涨停",regex=False).str.replace("steps","阶梯下跌",regex=False)
    cols=[k for k in COLUMNS if k in f]
    for k in ["pos","B_rank","C_order","D_order"]:
        if k in cols:
            f[k]=f[k].astype("Int64")
    display=f[cols].rename(columns=COLUMNS).round(6)
    display.index.name="代码"
    display.insert(0,"信号日",day)
    return display


def write_csv(frame,path):
    assert frame.index.is_unique and frame.index.name=="代码"
    frame.to_csv(path,encoding="utf-8-sig",mode="x")
    check=pd.read_csv(path,index_col=0)
    assert list(check.index)==list(frame.index) and len(check)==len(frame)


def export(folder):
    pools=frames()
    first=pools[DATES[0]]
    old=outcome(first)
    tab=stats(first)
    payload={}
    audit={}
    assert int(first.all_valid.sum())==3303 and first.primary.sum()==280 and int(first.loc[first.primary,"hit"].sum())==20
    for day,f in pools.items():
        data=enrich(f,day)
        pick=f.loc[f.full].sort_values(["A","B_rank","C_order","D_order","code"],
                ascending=[False,True,True,True,True]).index
        write_csv(data.loc[pick].rename_axis('代码'),folder/f"HTFZ_040_ABCD_{day}.csv")
        idx=pick.union(f.index[f.price_only|f.index.isin(CASES)],sort=False)
        payload[day]=json.loads(data.loc[idx].rename_axis('代码').reset_index().to_json(orient="records"))
        assert all("代码" in row for row in payload[day])
        audit[day]={k:int(f[k].sum()) for k in LABELS}
        audit[day]["A_replay"]=read(X/f"A-{day}.json")
        audit[day]["BCD_replay"]=read(X/f"BCD-{day}.json")
        audit[day]["valid_after_coverage"]={k:int(f[k].sum()) for k in ["A_valid","B_valid","C_valid","D_valid","all_valid"]}
        audit[day]["coverage_sha256"]=digest(X/f"complete-{day}.json")
        audit[day]["diagnostics_sha256"]=digest(X/f"notes-{day}.json")
        audit[day]["only_white"]=len(read(X/f"notes-{day}.json")["only_white_slope_missing"])
    compare=old[["12/14榜单名次","名称","12/14涨幅%","原表归因","截至12/11分类","截至12/11价格相关",
                 "截至12/11量相关","含12/14分类","含12/14价格相关","含12/14量相关","备注"]].copy()
    compare["12/11回放"]=first.group.reindex(old.index).fillna("未覆盖")
    compare["12/11未覆盖或缺证"]=first.unverified.reindex(old.index).fillna("A/B/C/D")
    compare["12/11 B未过项（有记录时）"]=first.B_why
    compare=compare.sort_values("12/14榜单名次")
    write_csv(compare,folder/"HTFZ_040_TOP200_20261214.csv")
    payload["board"]=json.loads(compare.reset_index().to_json(orient="records"))
    payload["stats"]=json.loads(tab.to_json(orient="records"))
    payload["labels"]=LABELS
    payload["cases"]=CASES[:2]
    html=Path(__file__).with_name("report.html").read_text()
    body=json.dumps(payload,ensure_ascii=False,allow_nan=False).replace("<",r"\u003c")
    with (folder/"HTFZ_040_REVIEW.html").open("x") as file:
        file.write(html.replace("%%DATA%%",body))
    proof=dict(signal_files_sha256=digest(X/"SIGNALS.sha256"),prior_shape_sha256=ARCHIVE,
        board_sha256=BOARD,dates=audit,stats=payload["stats"],RESEARCH_ONLY=True,
        production_allowed=False,orders_sent=False,buy_gate_updated=False,FIT=0,
        pit_certified=False,blind_test=False,ports_8873_18874=0,
        status="OFFLINE_RECONSTRUCTION",latest_signal_day=DATES[1],observation_20261215="NOT_RUN",
        hashes={p.name:[p.stat().st_size,digest(p)] for p in folder.glob("HTFZ_040*")})
    save(folder/"HTFZ_040_RECEIPT.json",proof)


if __name__=="__main__":
    folder=X/sys.argv[1]
    assert folder.resolve().parent==X and not folder.exists()
    folder.mkdir()
    export(folder)
