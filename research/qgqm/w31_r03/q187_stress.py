"""Non-vacuous engineering fixture only. Never returned to evaluation or ranking."""
import numpy as np
import q187_engine as e
import q187_distill as d

def replay(feat,pools,te,ledger,cut,maps):
    dates=feat["dates_s"]
    start=cut-90
    candidates=e.build_cands_186(feat,pools,te,ledger=ledger,pool_key="relax_pit_only",start_date=str(dates[start]))
    keys=set()
    for s in range(start,cut):
        for x in candidates[s]:
            keys.add((x["code"],str(dates[x["kk_idx"]])))
            end=d.causal_exit_horizon(x["i"],s,feat["raw_mats"]["active"][:cut+1],feat["raw_d"]["r_raw"],
                                      feat["lim_eff_186"],feat["raw_d"]["op"],feat["raw_d"]["pc"])
            keys.update((x["code"],str(dates[t])) for t in range(s-12,end+1))
    assert keys and max(dt for tc,dt in keys)<=dates[cut]
    df=d.apply_strict_vwap_186(d._stream_distill_keys_186(keys,*maps))
    mats=dict(feat["raw_mats"],lim_eff=feat['lim_eff_186'])
    re=d.enrich_causal_with_ledger_186(df,mats,ledger,np.zeros_like(mats['active'],bool))
    look=e.FastLookup186(re)
    runs=[]
    for temp,gap in ((False,True),(True,True),(True,False)):
        r=e.run_arm_window_186("TEST","TEST",str(dates[start]),str(dates[cut]),feat,look,ledger,
                          feat["prev_bar"],candidates,use_temperament_route=temp,apply_gap_cap=gap,
                          record_details=True,ld_rate_arr=pools["LDRate_186"])
        runs.append((r['daily_rets'],r['trades']))
    return keys,re.sort_values(['ts_code','trade_date']).drop(columns=['ci']).reset_index(drop=True),runs

def compare(full,truncated,cut,maps):
    import pandas as pd
    k,a,ref=replay(*full,cut,maps)
    kt,b,sub=replay(*truncated,cut,maps)
    assert k==kt
    pd.testing.assert_frame_equal(a,b,check_exact=True)
    totals=[]
    for (r,t),(r2,t2) in zip(ref,sub):
        assert np.array_equal(r,r2) and t==t2
        totals.append(len(t))
    assert sum(totals)>0
    return dict(test_only_relax_pit_keys=len(k),matched_minute_rows=len(a),trade_comparisons=totals)
