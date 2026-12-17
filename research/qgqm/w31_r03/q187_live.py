"""Observation replay. No selection export to a broker, no independent signals or shorter warmup."""
import numpy as np
import pandas as pd
import q187_engine as e
import q187_guard as g
import q187_pool as p
import q187_distill as d
from q187_paths import OUT_DIR

def tail_lookup(feat,candidates):
    keys={(x["code"],str(feat["dates_s"][x["kk_idx"]])):(x["i"],x["kk_idx"])
          for x in candidates if x["kk_idx"]>=0}
    df=d._stream_distill_keys_186(set(keys),*d.load_backup_file_map()) if keys else pd.DataFrame()
    records=[]
    for row in df.to_dict('records'):
        ci,di=keys[row["ts_code"],str(row["trade_date"])]
        records.append(dict(row,ci=ci,di=di))
    return e.FastLookup186(pd.DataFrame(records) if records else pd.DataFrame(columns=["ci","di"]))

def observe(feat,pools,ledger,indices):
    te=e.temp186.AllMarketTemperamentEngine(feat['raw_mats'],ledger)
    cands=e.build_cands_186(feat,pools,te,ledger=ledger,start_date=str(feat["dates_s"][min(indices)]))
    selected=[x for t in indices for x in cands[t]]
    lut=tail_lookup(feat,selected)
    return [(x,e.is_tail_sneak_186(lut,x['i'],x['kk_idx'])) for x in selected]

def rebuild(stop):
    selector,sha={'20261216':(g.SELECTOR_PARQUET,g.EXPECTED_SELECTOR_SHA256),
                  '20261217':(g.SELECTOR_20261217,g.EXPECTED_SELECTOR_20261217_SHA256)}[stop]
    assert g.sha256_file(selector)==sha
    mats=p.rawp.assemble_selector(selector,stop)
    assert mats["dates"][-1]==stop
    ledger=e.adj186.AdjLedger(panel_asof_int=int(stop))
    assert ledger.panel_asof_int==int(stop)
    feat=p.rawp.compute_causal_features_from_raw_panel(mats,ledger)
    return feat,p.compute_pools_186(feat,skip_185_ref=True),ledger

def run():
    g.enforce_guard(True,True,True)
    feat,pools,ledger=rebuild("20261217")
    t=len(feat["dates_s"])-1
    result=observe(feat,pools,ledger,[t])
    out=pd.DataFrame(dict(ts_code=feat['codes_s'],eligible=pools['pool_186_clean'][t],
                      bars_seen=feat['raw_mats']['bars_seen'][t],e_mkt=feat['e_mkt_raw'][t],
                      weekly_bear=feat['raw_mats']['weekly_bear'][t],pit=feat['pit_pass_strict'][t]))
    out['tail_veto']=out.ts_code.map({x['code']:flag for x,flag in result})
    out.to_csv(OUT_DIR/"QGQM_187_OBSERVATION.csv",index=False)
    print(len(out),len(result),sum(not v for x,v in result))

if __name__=='__main__':
    run()
