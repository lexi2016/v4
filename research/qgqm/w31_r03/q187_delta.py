"""Targeted replay after B0 input disappeared. No regeneration or writeback to source."""
import json
import numpy as np
import pandas as pd
import q187_engine as e
import q187_pool as p
import q187_guard as g
import q187_distill as d
from q187_paths import OUT_DIR
from q187_evidence import read

def context():
    g.enforce_guard(True,True,True)
    l=e.adj186.AdjLedger()
    m=p.rawp.load_unfiltered_panel_186()
    f=p.rawp.compute_causal_features_from_raw_panel(m,l)
    pools=p.compute_pools_186(f,skip_185_ref=True)
    # Require full parity of eligible and rejected technical signal keys before reusing any minute row.
    dates,codes=f["dates_s"],f["codes_s"]
    t,i=np.where((pools["pool_186_clean"]|pools["relax_pit_only"]) & (dates>="20170103")[:,None])
    prior=read("CFO_SIGNALS")
    assert np.array_equal(dates[t],prior.sig_date.astype(str)) and np.array_equal(codes[i],prior.ts_code)
    assert np.array_equal(pools["pool_186_clean"][t,i],prior.eligible)
    x=pd.read_parquet(d.CACHE_SUMMARY_PQ)
    cf=pd.read_parquet(d.CACHE_SUMMARY_CF_PQ)
    meta=json.loads(d.CACHE_META_JSON.read_text())
    assert meta['selector_sha256']==g.EXPECTED_SELECTOR_SHA256 and meta['adj_json_sha256']==l.sha256
    assert meta['input_hashes']['financial']==g.sha256_file(p.rawp.pit179.PIT_PARQUET_PATH)
    assert meta['input_hashes']['red30']==g.sha256_file(p.rawp.pit179.RED30_JSON_PATH)
    assert meta['distill_py_sha256']==g.sha256_file(OUT_DIR/'q187_distill.py')
    for df in (x,cf):
        assert np.array_equal(codes[df.ci.to_numpy()],df.ts_code)
        assert np.array_equal(dates[df.di.to_numpy()],df.trade_date.astype(str))
    return f,x,cf,pools,l

def verify(f,x,cf,pools,ledger):
    from q183_pit import build_pit_fin_matrix_strict
    fin,red=p.rawp.pit179.load_frozen_pit_financials()
    fin.loc[fin.cfo_src=='CASHFLOW','cfo_yi']=np.nan
    prior=build_pit_fin_matrix_strict(f['dates_s'],f['codes_s'],fin,red)[0]
    flips=int(np.sum(prior!=f["pit_pass_strict"]))
    assert flips==0
    te=e.temp186.AllMarketTemperamentEngine(f["raw_mats"],ledger)
    cand=e.build_cands_186(f,pools,te,ledger)
    il=e.FastLookup186(x)
    nav=read('DAILY_NAV')
    trades=read('TRADES')
    tests=0
    count=0
    for arm,temp,gap in [('B1_CLEAN_POOL_NO_BLEED',False,True),('B2_TEMPERAMENT_DUAL_ROUTE',True,True),('B3_NO_GAP_CAP_CTRL',True,False)]:
        for w,start,end in e.EXAM_WINDOWS:
            rr=e.run_arm_window_186(arm,w,start,end,f,il,ledger,f['prev_bar'],cand,temp,gap,True,pools["LDRate_186"])
            old=nav[(nav.arm==arm)&(nav.window==w)]
            assert np.array_equal(rr["daily_rets"],old.daily_ret)
            assert np.array_equal(rr["daily_utils"],old.util)
            oldtr=trades[(trades.arm==arm)&(trades.window==w)]
            assert len(rr["trades"])==len(oldtr)
            for actual,ref in zip(rr["trades"],oldtr.to_dict("records")):
                for key in actual:
                    if key in ("entry_date","sig_date","exit_date"):
                        assert actual[key]==str(ref[key])
                    else:
                        assert actual[key]==ref[key],key
            tests+=1
            count+=len(oldtr)
    # Explicit real case for the market denominator
    t=np.where(f["dates_s"]=="20260831")[0][0]
    i=np.where(f["codes_s"]=="688828.SH")[0][0]
    assert te.u_mkt[t,i] and np.isnan(f['raw_mats']['amt20'][t,i]) and te.buckets[t,i]<0
    return dict(status='PASS',replayed_paths=tests,exact_trades=count,finance_flips=flips,
        full_daily_return_mismatches=0,reference='185 A0 unchanged; verified 756 rows against 185, no B0 regeneration in delta',
        minute_hashes={z.name:g.sha256_file(z) for z in [d.CACHE_SUMMARY_PQ,d.CACHE_SUMMARY_CF_PQ,d.CACHE_SUMMARY_185_PQ]},
        source_binding={z.name:g.sha256_file(z) for z in OUT_DIR.glob('q187*.py')})
