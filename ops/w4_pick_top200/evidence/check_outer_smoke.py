"""Independent physically pure smoke coverage on both approved universes."""
from datetime import date
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/"research"))
from run_w4 import frozen_top200_modules,read_manifest,IS_MANIFEST
from w4_core import residual_momentum

data=read_manifest(IS_MANIFEST,expected_end="2021-12-31")
stage0, tm, labs, _=frozen_top200_modules()
_,mods=tm.frozen_modules()
route=pd.read_csv(data["calendar"],dtype={"trade_date":str})
axis=route.trade_date.to_numpy(dtype="datetime64[D]")
i=int(np.searchsorted(axis,np.datetime64("2008-01-02")))
mature=i+9+21
names=["SH_SZ_FULL_A_SIGNED_20Y","COMMON_POOL_SIGNED_20Y"]
cut=str(axis[mature])
f=[("trade_date","<=",date.fromisoformat(cut))]
q=pq.read_table(data["quotes"],columns=list(stage0.PRICE_COLUMNS),filters=f).to_pandas()
p=pq.read_table(data["pool"],columns=["trade_date","ts_code"],filters=f).to_pandas()
tape,flags=tm.align_frames(q,p,axis[:mature+1],route.market_regime.to_numpy()[:mature+1],mods,Path(data["pool"]).parent)
confirmed=flags.confirmed_bar
close=np.where(confirmed,tape.close,np.nan)
amount=np.where(confirmed&(tape.amount>0),tape.amount,np.nan)
returns=np.full_like(close,np.nan)
returns[1:]=close[1:]/close[:-1]-1
rex=residual_momentum(returns,tape.common_pool_ew_return,exclude_latest=5,min_pairs=40)
ra=residual_momentum(returns,tape.common_pool_ew_return,min_pairs=45)
records=[]
for name,mask in zip(names,(confirmed,tape.common_pool),strict=True):
    days=[]
    for d in range(i,i+10):
        universe=mask[d] & confirmed[d]
        boards=labs.boards_for_signal(d,len(axis[:mature+1]),tape.codes,mask,tape.open,tape.high,tape.close,flags)
        usable=sum(int((b.observed & universe).sum()) for b in boards.values())
        denominator=int(universe.sum())*len(boards)
        ret60=returns[d-59:d+1]
        a60=amount[d-59:d+1]
        enough_asym=(np.sum((ret60>0)&np.isfinite(a60),axis=0)>=10)&(np.sum((ret60<0)&np.isfinite(a60),axis=0)>=10)
        feature=np.isfinite(ra[d])&np.isfinite(rex[d])&enough_asym&(confirmed[:d+1].sum(axis=0)>=250)
        u,e=d+1,d+21
        exit_ok=confirmed[e]&~flags.close_blocked[e]&~flags.close_unknown[e]
        buy_ok=confirmed[u]&~flags.open_blocked[u]&~flags.open_unknown[u]
        days.append({"date":str(axis[d]),"effective_board_keys":usable,"expected_board_keys":denominator,
                     "all_boards_present":all(b.ranked_seats for b in boards.values()),
                     "expected_factor_rows":int(universe.sum()),"joint_factor_rows":int((feature&universe).sum()),
                     "joint_factor_h20_rows":int((feature&universe&exit_ok&buy_ok).sum())})
    valid=sum(x["effective_board_keys"] for x in days)
    total=sum(x["expected_board_keys"] for x in days)
    day_quality={"universe":name,"ratio":valid/total,"counts":[valid,total],
                 "all_boards_present":all(d["all_boards_present"] for d in days),"sessions":days}
    records.append(day_quality)
status=all(r["ratio"]>=.8 and r["all_boards_present"] for r in records)
pa={"status":"PASS" if status else "FAIL_CLOSED","smoke_days":10,
    "effective_denominator_rate":min(r["ratio"] for r in records), "label_read_max":cut,
    "IS_post_2021_quote_and_footer_bytes":0, "universes":records}
(root/"evidence/W4_TWO_UNIVERSE_SMOKE_WITNESS.json").write_text(json.dumps(pa,indent=2,ensure_ascii=False)+'\n')
print(json.dumps({k:v for k,v in pa.items() if k!="universes"}))
print([(r["universe"],r["ratio"]) for r in records])
raise SystemExit(0 if status else 1)
