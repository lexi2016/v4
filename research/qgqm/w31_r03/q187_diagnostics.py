"""Ex-post evidence only. No outputs are used by the strategy."""
import json
import numpy as np
import pandas as pd
from q187_paths import OUT_DIR, BASE
P='QGQM_187_'
def write(df,name):
    df.to_csv(OUT_DIR/(P+name+'.csv'),index=False)

def impact(f,p,old,metrics):
    # Historical comparison only. Never feed legacy financial values to 187 decisions.
    from q187_pool import rawp
    import q183_pit
    d,c=f['dates_s'],f['codes_s']
    fin,red=rawp.pit179.load_frozen_pit_financials()
    prior=q183_pit.build_pit_fin_matrix_strict(d,c,fin,red)[0]
    now=f['pit_pass_strict']
    assert not np.any(now & ~prior)
    gate=p['pool_186_clean'] | p['relax_pit_only']
    rows,counts=[],[]
    mask=(d>='20170103')[:,None]
    for t,i in zip(*np.where(gate & mask)):
        rows.append([d[t],c[i],bool(prior[t,i]),bool(now[t,i]),bool(p['pool_186_clean'][t,i])])
    panel=pd.DataFrame(rows,columns=['sig_date','ts_code','legacy_pit','strict_pit','eligible'])
    write(panel,'CFO_SIGNALS')
    old=old[~old.arm.str.startswith('B0')].copy()
    di=np.searchsorted(d,old.sig_date.astype(str).to_numpy())
    ci=np.searchsorted(c,old.ts_code.to_numpy())
    assert np.array_equal(d[di],old.sig_date.astype(str)) and np.array_equal(c[ci],old.ts_code)
    assert prior[di,ci].all()
    old['isolated_cfo']=~now[di,ci]
    old['passes_new_nonfinancial']=gate[di,ci]
    write(old[['window','arm','ts_code','sig_date','entry_date','isolated_cfo','passes_new_nonfinancial']],'CFO_TRADES')
    from q187_engine import EXAM_WINDOWS
    for win,start,end in EXAM_WINDOWS:
        subset=panel[panel.sig_date.between(start,end)]
        for arm in metrics.arm.unique()[1:]:
            sub=old[(old.window==win)&(old.arm==arm)]
            counts.append(dict(window=win,arm=arm,pre_cfo_signals=subset.legacy_pit.sum(),post_signals=subset.eligible.sum(),
                 isolated_signals=(subset.legacy_pit & ~subset.strict_pit).sum(),legacy_trades=len(sub),
                 isolated_legacy_trades=sub.isolated_cfo.sum(),isolated_only=(sub.isolated_cfo & sub.passes_new_nonfinancial).sum()))
    write(pd.DataFrame(counts),'CFO_IMPACT')
    return dict(sources=fin.cfo_src.value_counts().to_dict(),missing_independent_cfo=int(fin.cfo_src.eq("CASHFLOW").sum()),
                gate_flips=int((prior!=now).sum()))

def export(runs,f,p,ledger,ref,execution,metrics,arms):
    import q187_engine as e
    nav=[]
    for (arm,win),rr in runs.items():
        dr=rr['daily_rets']
        nav.append(pd.DataFrame(dict(window=win,arm=arm,trade_date=rr['daily_dates'],daily_ret=dr,
                                    nav=np.cumprod(1+dr),util=rr['daily_utils'])))
    write(pd.concat(nav),'DAILY_NAV')
    old=pd.read_csv(BASE/'QGQM_186_TRADES.csv')
    new=pd.read_csv(OUT_DIR/(P+'TRADES.csv'),float_precision='round_trip')
    details=impact(f,p,old,metrics)
    prev=pd.read_csv(BASE/'QGQM_186_METRICS.csv')
    comp=prev.merge(metrics,on=['window','arm'],suffixes=('_186','_187'),validate='1:1')
    assert len(comp)==len(prev)==len(metrics)
    for col in ['ann_ret_pct','sharpe','max_dd_pct','trades']:
        comp['delta_'+col]=comp[col+'_187']-comp[col+'_186']
    write(comp,'COMPARISON')
    dates,codes=f['dates_s'],f['codes_s']
    caps={w:end for w,start,end in e.EXAM_WINDOWS}
    chase,exits=[],[]
    keys=['ts_code','trade_date']
    def index(x):
        return x.assign(trade_date=x.trade_date.astype(str)).set_index(keys,verify_integrity=True)
    ref=index(ref)
    for version,tr,lookup in [(186,old,index(pd.read_parquet(BASE/'private/cache/intraday_summary_186.parquet'))),
                               (187,new,index(execution))]:
        for r in tr.itertuples(index=False):
            b0=r.arm==arms[0]
            lut=ref if b0 else lookup
            row=lut.loc[(r.ts_code,str(r.entry_date))]
            op=float(row.px_open) if row.hhmm_first<=931 else np.nan
            v=float(row.vwap_0946)
            fill=v if r.entry_route.endswith('0946') else float(row.vwap_1031)
            assert abs(round(fill,3)-r.entry_px)<1e-8
            if version==187 and not b0:
                assert abs(fill-r.entry_exact)<1e-10
            common=dict(version=version,window=r.window,arm=r.arm,ts_code=r.ts_code,sig_date=r.sig_date,
                        entry_date=r.entry_date,entry_route=r.entry_route)
            chase.append(dict(common,first_hhmm=int(row.hhmm_first),open_0930=op,vwap_0946=v,fill=fill,
                         open_to_0946_bp=(v/op-1)*10000,after_0946_bp=(fill/v-1)*10000,
                         after_0946_open_basis_bp=(fill-v)/op*10000,total_bp=(fill/op-1)*10000))
            idx=int(np.searchsorted(dates,str(r.exit_date)))
            ci=int(np.searchsorted(codes,r.ts_code))
            assert dates[idx]==str(r.exit_date) and codes[ci]==r.ts_code
            stop=r.reason in ('MTM_END','DIDI_1455_PENDING_END')
            px=r.exit_exact if version==187 and not b0 else r.exit_px
            reason='MARK' if stop else 'END_OF_WINDOW'
            nd=None
            op2=adj=np.nan
            if not stop and idx+1<len(dates) and dates[idx+1]<=caps[r.window]:
                nd=str(dates[idx+1])
                op2=float(f['raw_d']['op'][idx+1,ci])
                adj=px
                for a,b,_ in ledger.today_events(r.ts_code,int(nd)):
                    adj=adj*a+b
                reason='OK' if np.isfinite(op2) and op2>0 and adj>0 else 'NO_OPEN'
            exits.append(dict(common,exit_date=r.exit_date,reason=r.reason,exit_px=px,next_date=nd,
                         exit_next_basis=adj,next_open=op2,gap_status=reason,ret_pct=r.ret_pct,hold=r.hold,
                         exit_minus_next_open_bp=(adj/op2-1)*10000 if reason=='OK' else np.nan))
    c=pd.DataFrame(chase)
    x=pd.DataFrame(exits)
    assert len(c)==len(x)==len(old)+len(new)
    write(c,'CHASE_TAX')
    write(x,'EXIT_DETAIL')
    attr=x.groupby(['version','window','arm','reason'],sort=False).agg(trades=('hold','size'),
        mean_ret_pct=('ret_pct','mean'),sum_ret_pct=('ret_pct','sum'),avg_hold=('hold','mean'),
        win_pct=('ret_pct',lambda r:100*(r>0).mean()),next_open_n=('exit_minus_next_open_bp','count'),
        exit_minus_next_open_bp=('exit_minus_next_open_bp','mean')).reset_index()
    write(attr,'EXIT_ATTRIBUTION')
    (OUT_DIR/(P+'FINANCE.json')).write_text(json.dumps(details,indent=2))
