"""Independent reader assembly vs historical sidecar, including nonempty dates."""
import json
import numpy as np
import pandas as pd
import q187_live as live
from q187_paths import OUT_DIR
from q187_engine import FastLookup186, is_tail_sneak_186, build_cands_186, temp186
from q187_distill import CACHE_SUMMARY_PQ
import q187_pool as pool

def verify():
    h=pool.rawp.load_unfiltered_panel_186()
    obs,op,ledger=live.rebuild("20261216")
    m=obs['raw_mats']
    for k in ['dates','codes']:
        assert np.array_equal(h[k],m[k]),k
    for k in ['amount','amt20','bars_seen','weekly_bear','active','volume','is_st_snapshot','sig_indices']:
        assert np.array_equal(h[k],m[k],equal_nan=True),k
    hf=pool.rawp.compute_causal_features_from_raw_panel(h,ledger)
    hp=pool.compute_pools_186(hf,skip_185_ref=True)
    for field in ['e_mkt_raw','e_clean_raw','pit_pass_strict','keyk_idx_186','overlap5_186']:
        assert np.array_equal(hf[field],obs[field],equal_nan=True),field
    for k in ['pool_186_clean','relax_pit_only','no_melt']:
        assert np.array_equal(hp[k],op[k]),k
    t,c=np.where(hp['pool_186_clean'] & (hf['dates_s']>='20170103')[:,None])
    assert len(t)>0
    days=sorted(set(map(int,t)))
    tr=live.observe(obs,op,ledger,days)
    cands=build_cands_186(hf,hp,temp186.AllMarketTemperamentEngine(h,ledger),ledger=ledger)
    lookup=FastLookup186(pd.read_parquet(CACHE_SUMMARY_PQ))
    target=[(x,is_tail_sneak_186(lookup,x['i'],x['kk_idx'])) for day in days for x in cands[day]]
    assert tr==target and len(tr)==len(t)
    historical={'status':'PASS','universe':len(h['codes']),'dates':len(h['dates']),
                'stock_days':int(h['active'].size),'active':int(h['active'].sum()),
                'nonempty_days':len(days),'strict_candidates':len(t),'tail_and_route_mismatches':0,
                'eligibility_mismatches':0,'technical_candidates':int(hp['relax_pit_only'].sum()+len(t))}
    print(historical,flush=True)
    return historical

if __name__=='__main__':
    checks=verify()
    live.run()
    checks["observation_1217_rows"]=len(pd.read_csv(OUT_DIR/'QGQM_187_OBSERVATION.csv'))
    (OUT_DIR/'private/parity.json').write_text(json.dumps(checks,indent=2))
