"""One-shot artifact writer dry run on synthetic arrays only, never on research data."""
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

import act134b as runner
import reporting as out
from inputs import digest, read_json
from policy import B1, PFT, TC, Context
from selftest import synthetic_market
from settlement import OPEN


def main():
    with TemporaryDirectory(prefix="SYNTHETIC_ONLY_",dir=Path(__file__).parent) as tmp:
        root = Path(tmp)
        market = synthetic_market(days=360)
        market.axis = pd.bdate_range("2022-01-03",periods=361)
        market.sessions = market.axis[1:]
        # Continuous quote proxies with non-constant rolling cash/Sharpe paths.
        for sym in range(len(market.codes)):
            ret = .0014*np.sin(np.arange(len(market.axis))/10+sym*.7)+.0003
            market.cube[sym,:,0:4] = np.cumprod(1+ret)[:,None]
        raw = np.repeat(np.tile([1,2,3,4,5,4],3),20)
        stage = 2
        states = np.full((len(raw),len(market.codes)),OPEN,dtype=np.int8)
        x = np.r_[0,np.linspace(.7,1.,len(raw)-1)]
        pool = pd.DataFrame({
            "pool_ew_return":.0004+.002*np.sin(np.arange(len(raw))/11),
            "pool_ew_valid_names":len(market.codes),
            "sigma_20":.2, "sigma_med_252":.2, "s_t":x,
        }, index=market.sessions)
        pool["pool_ew_index"] = (1+pool.pool_ew_return).cumprod()
        books = {key:{day:(np.roll(np.arange(14),j),np.arange(14,0,-1).astype(float))
                       for day,state in enumerate(raw) if key != TC or state == 4}
                 for key,j in ((B1,0),(PFT,2),(TC,4))}
        ctx = Context(market,raw,raw,pool,SimpleNamespace(entry=states,exit=states),
                      books,stage,{}, {})
        runner.WORK = root
        runner.STARTED = root/"STAGE2_START_SYNTHETIC.json"
        runner.RESULT = root/"STAGE2_RESULT_SYNTHETIC.json"
        runner.FREEZE = root/"FREEZE_SYNTHETIC.json"
        runner.FREEZE.write_text("{}")
        names = ("SCORES","SUMMARY","CURVES","CORRELATION")
        for key in names:
            dest = root/getattr(out,key).name
            setattr(out,key,dest)
            setattr(runner,key,dest)
        runner.ARTIFACTS = (runner.FREEZE, *(getattr(runner,k) for k in names))
        out.WORK = root
        runner.sources = lambda _: {}
        runner.prepare = lambda *_: ctx
        runner.code_hashes = lambda: {"fake": "bound_for_synthetic"}
        fixed = {"selected_switches":{"b1_standalone_s_t":True,"v4_r1_exemption":False},
                 "runner_sha256":runner.code_hashes(),
                 "stage2_window":[str(market.sessions[0].date()),str(market.sessions[-1].date())]}
        freeze = {"frozen_dict_sha256_before_stage2": "synthetic",
                  "post_2021_rows_read_in_stage1":0,"purge_gap_trading_days":10}
        runner.authenticate_blind_release = lambda: (freeze,fixed,"synthetic")
        for dest in out.stage1_table_paths():
            pd.DataFrame([{"stage_window":"SYNTHETIC_DEV","trade_date":"2021-12-31"}]).to_csv(dest,index=False)
        runner.stage2(Counter())
        doc = read_json(runner.RESULT)
        for p in runner.ARTIFACTS:
            assert doc["files"][p.name]["sha256"] == digest(p) and p.stat().st_size > 0
        scores = pq.ParquetFile(out.SCORES)
        assert scores.metadata.num_rows == len(raw)*len(market.codes)
        assert scores.schema_arrow.names == ["trade_date","ts_code","raw_score","rank_in_pool","top5_flag","model_tag"]
        curve = pd.read_csv(out.CURVES,low_memory=False)
        active = curve[["slot_%02d"%i for i in range(1,11)]].notna().sum(axis=1)
        selected = curve.arm.str.startswith("V4_",na=False)
        assert active.max() == 10 and active[selected].eq(curve.loc[selected,"positions"]).all()
        formats = curve.trade_date.astype(str).str.len().value_counts().to_dict()
        assert pd.to_datetime(curve.trade_date, format="mixed").notna().all()
        print("SYNTHETIC_STAGE2_OUTPUT_PREFLIGHT_PASS", doc["stage2_cases_completed"],
              scores.metadata.num_rows, formats)


if __name__ == "__main__":
    main()
