from QGQM_171_reader import *
import ctypes as ct
from scipy.stats import rankdata
from concurrent.futures import ThreadPoolExecutor
from numpy.lib.stride_tricks import sliding_window_view
import warnings
warnings.filterwarnings('ignore',message='All-NaN slice encountered')
warnings.filterwarnings('ignore',message='Mean of empty slice')
def huber(inputs,start,stop,jobs=6):
    so=ct.CDLL(str(T/'private/huber.dylib'))
    so.run.argtypes=[ct.c_int]*5+[np.ctypeslib.ndpointer(dtype='float64',flags='C_CONTIGUOUS')]*5
    so.run.restype=None
    x=[np.ascontiguousarray(a.T,dtype='float64') for a in inputs]
    n,d=x[0].shape
    assert all(a.shape==(n,d) for a in x) and 120<=start<stop<=d
    out=np.full((n,stop-start),np.nan)
    so.run(n,d,start,stop,jobs,*x,out)
    return out.T.copy()

# Reuse the frozen 169 cross-sectional estimator and reference IRLS for canary.
def huber_spline(y, s_target, s_other, state, mask):
    take = np.where(
        mask & np.isfinite(y) & np.isfinite(s_target) & np.isfinite(s_other) & np.isfinite(state)
    )[0]
    n_blocks = (len(y) + 19) // 20
    if len(take) < 20:
        return np.nan, np.zeros(n_blocks), len(take), 0, 0, False
    st = state[take] - np.mean(state[take])
    x = np.column_stack([np.ones(len(take)), s_target[take], s_other[take], st])
    if np.linalg.matrix_rank(x) < 4:
        return np.nan, np.zeros(n_blocks), len(take), 0, 0, False
    v = y[take]
    b = np.linalg.lstsq(x, v, rcond=None)[0]
    conv = False
    for _ in range(200):
        e = v - x @ b
        cutoff = 1.345 * max(1e-9, 1.4826 * np.median(np.abs(e - np.median(e))))
        w = np.sqrt(np.minimum(1.0, cutoff / np.maximum(np.abs(e), 1e-15)))
        new = np.linalg.lstsq(w[:, None] * x, v * w, rcond=None)[0]
        if np.max(np.abs(new - b)) < 1e-8:
            b = new
            conv = True
            break
        b = new
    e = v - x @ b
    cutoff = 1.345 * max(1e-9, 1.4826 * np.median(np.abs(e - np.median(e))))
    ok = np.abs(e) <= cutoff
    rank_ok = np.linalg.matrix_rank(x[ok]) if ok.sum() >= 4 else 0
    good = conv and (rank_ok == 4)
    if not good:
        return np.nan, np.zeros(n_blocks), len(take), int((s_target[take] > 0).sum()), 0, False
    bread = x[ok].T @ x[ok]
    influence = (np.linalg.pinv(bread)[1] @ x.T) * np.clip(e, -cutoff, cutoff)
    block = np.bincount(take // 20, weights=influence, minlength=n_blocks)
    k_blk = len(np.unique(take // 20))
    n_pos = int((s_target[take] > 0).sum())
    return float(b[1]), block * np.sqrt(k_blk / max(1, k_blk - 1)), len(take), n_pos, k_blk, bool(good)


def shrink(res, se, g, valid):
    n = len(res)
    tau = np.zeros(n)
    w = np.zeros(n)
    for j in range(6):
        a = (g == j) & valid
        if a.sum() < 2:
            continue
        tau[a] = max(0.0, float(res[a].var(ddof=1) - np.mean(se[a] ** 2)))
        if tau[a][0] > 0:
            w[a] = tau[a] / (tau[a] + se[a] ** 2)
    return tau, w


def rnk(y):
    return ((rankdata(y, axis=0) - 0.5) / len(y) - 0.5) * np.sqrt(12.0)


def residual_fast(y, infl, X, valid):
    """Exact algebraic equivalent of M @ y and M @ infl without forming NxN matrix."""
    n = len(y)
    Z = np.column_stack([np.ones(n), X])
    Zv = Z[valid]
    yv = y[valid]
    iv = infl[valid]
    beta_y = np.linalg.lstsq(Zv, yv, rcond=None)[0]
    rv = yv - Zv @ beta_y
    r = np.zeros(n)
    r[valid] = rv
    beta_i = np.linalg.lstsq(Zv, iv, rcond=None)[0]
    ir = iv - Zv @ beta_i
    se = np.zeros(n)
    se[valid] = np.linalg.norm(ir, axis=1)
    return r, se


def build_strata(tr_med, log_mv, codes, valid):
    """6 strata: tercile of median_tr x half of log_mv within tercile (on valid pool)."""
    idx = np.where(valid)[0]
    g = np.full(len(codes), -1, dtype=int)
    order = sorted(idx, key=lambda i: (tr_med[i], log_mv[i], codes[i]))
    parts = np.array_split(np.array(order, dtype=int), 3)
    for j, part in enumerate(parts):
        sub = sorted(part.tolist(), key=lambda i: (log_mv[i], codes[i]))
        half = len(sub) // 2
        for pos, i in enumerate(sub):
            g[i] = 2 * j + (0 if pos < half else 1)
    return g


def project_fast(raw, infl, X, codes, tr_med, log_mv, valid, static=False):
    r, se = residual_fast(raw, infl, X, valid)
    g = build_strata(tr_med, log_mv, codes, valid)
    tau, w = shrink(r, se, g, valid)
    coord = np.full(len(raw), np.nan)
    if valid.any():
        if static:
            coord[valid] = rnk(r[valid])
        else:
            scale = max(1e-12, float(r[valid].std()))
            coord[valid] = r[valid] * w[valid] / scale
    return coord, w, r, se, tau

def test():
    rng=np.random.default_rng(171)
    a,b,c=rng.normal(size=(3,130,4))
    a[:,0]=0
    b[:22,1]=np.nan
    result=huber([a,b,c,np.ones_like(a)],120,130,2)
    ex=np.array([[huber_spline(b[j:j+120,i],np.maximum(-a[j:j+120,i],0),np.maximum(a[j:j+120,i],0),c[j:j+120,i],np.ones(120,bool))[0] for i in range(4)] for j in range(10)])
    assert np.allclose(result,ex,equal_nan=True,atol=1e-9,rtol=0)
    print('40 canaries',np.nanmax(abs(result-ex)),flush=True)

def weekly(v):
    x=v.loc[(v.volume>0)&(v.close>0),['ts_code','trade_date','close']].sort_values(['ts_code','trade_date'])
    x['week']=pd.to_datetime(x.trade_date,format='%Y%m%d').dt.to_period('W-FRI').astype('int64')
    g=x.drop_duplicates(['ts_code','week'],keep='last')[['ts_code','week','close']].copy()
    g['weeks']=g.groupby('ts_code',sort=False).cumcount()+1
    for n in (20,55,144,233):
        g['ma'+str(n)]=g.groupby('ts_code',sort=False).close.transform(lambda s:s.shift().rolling(n-1).sum())
    day=x.loc[x.trade_date>='20240101'].merge(g.drop(columns='close'),on=['ts_code','week'],validate='m:1')
    ma20,ma55,ma144,ma233=[(day['ma'+str(k)]+day.close)/k for k in (20,55,144,233)]
    day['bear']=np.where(day.weeks>=233,(ma55<ma144)&(ma144<ma233),(day.weeks>=55)&(ma20<ma55))
    return day[['ts_code','trade_date','weeks','bear']]

def market(v):
    x=v.loc[(v.volume>0)&(v.amount>0)&(v.close>0)&(v.open>0)&(v.low>0)&(v.high>=v.low)].sort_values(['ts_code','trade_date']).copy()
    # Timed rolling features use only completed bars of this stock.
    g=x.groupby('ts_code',sort=False)
    pc=x.pre_close.where(x.pre_close>0)
    x['r']=x.close/pc-1
    x['tr']=np.maximum.reduce([x.high-x.low,abs(x.high-pc),abs(x.low-pc)])/pc
    x['gap']=x.open/pc-1
    x['lim']=np.where(x.ts_code.str.startswith(('300','301','688','689')),.20,.10)
    x['shape']=((x.high-x.low)>1e-6*x.close)&(x.r.abs()<x.lim-.005)
    x['wick']=1-(x.open-x.close).abs()/(x.high-x.low+1e-8)
    x['flip']=np.sign(x.close-x.open)
    x['flip']=x['flip'].ne(g['flip'].shift()).astype(float)
    x['positive']=x.volume.where(x.close>x.open,0.)
    x['negative']=x.volume.where(x.close<x.open,0.)
    def roll(k,n,fn='mean',minimum=None,lag=0):
        z=g[k].rolling(n,min_periods=minimum)
        s=getattr(z,fn)().droplevel(0)
        return s.groupby(x.ts_code,sort=False).shift(lag) if lag else s
    v20=roll('volume',20,lag=1)
    x['cent']=roll('wick',10)*roll('flip',9)
    x['yy']=roll('positive',20,'sum')/roll('negative',20,'sum').replace(0,np.nan)
    x['s1']=((x.volume>=2*v20)&(x.close>=.85*roll('high',60,'max',1))&((x.close<x.open)|(((x.high-np.maximum(x.open,x.close))/(x.high-x.low).clip(lower=1e-8)>=.5)&(x.pct_chg<=2)))).astype(float).where(v20.notna())
    x['recent']=roll('s1',3,'max')
    x['norm']=x.gap.clip(-.22,.22).where(x['shape'])/(roll('tr',20,'median',10,1)+.0001)
    x['lg']=np.log1p(x.r.clip(lower=-.95))
    x['state']=np.expm1(roll('lg',20,'sum',5,1))
    x['body']=((x.close-x.open)/(x.high-x.low+1e-8)).where(x['shape'])
    x['mv']=x.close*x.float_share_10k.where(x.float_share_10k>0)*1e4
    x['turn']=x.turnover_rate_pct.where(x.turnover_rate_pct>0)
    x['eligible']=(x.is_st_snapshot.eq(0)&(x.amount>=45e6)&x.r.notna())
    x['common0']=((x.zge_white_line>=x.zge_yellow_line)&(x.close>=.995*x.zge_yellow_line)&(x.J<=55)&(x.recent==0)&(x.is_limit_down_est==0))
    return x

def matrices(x,dates,codes):
    di=np.searchsorted(dates,x.trade_date.to_numpy())
    ci=np.searchsorted(codes,x.ts_code.to_numpy())
    def pivot(k):
        m=np.full((len(dates),len(codes)),np.nan)
        m[di,ci]=x[k].to_numpy(dtype=float)
        return m
    d={k:pivot(k) for k in 'r state norm body eligible cent amount tr close mv turn'.split()}
    r=d['r']
    n=np.isfinite(r).sum(1)[:,None]
    d['loo']=np.where(n>=30,(np.nansum(r,axis=1)[:,None]-np.nan_to_num(r))/(n-np.isfinite(r)).clip(1),np.nan)
    for k in ['norm','body']:d[k]-=np.nanmedian(d[k],axis=1)[:,None]
    d['target']=np.vstack([d['norm'][1:],np.full(len(codes),np.nan)])
    return d

def bp(d,j,codes_arr):
    sl=slice(j-250,j+1)
    body=d['body'][sl]
    ok=np.isfinite(body)
    n=ok.sum(0)
    total=np.nansum(body,axis=0)
    raw_bp=total/n.clip(1)
    leave=[]
    for k in range(0,251,20):
        leave.append((total-np.nansum(body[k:k+20],axis=0))/(n-ok[k:k+20].sum(0)).clip(1))
    leave=np.array(leave)
    infl_bp=(leave-leave.mean(0)).T*np.sqrt(12/13)
    med_amt,med_tr,med_cl,med_mv,med_turn=[np.nanmedian(d[k][sl],axis=0) for k in ['amount','tr','close','mv','turn']]
    log_amt=np.log(med_amt)
    log_tick=np.log(med_cl/.01)
    n_stocks=len(codes_arr)
    r_w=d['r'][sl]
    ret20_lag1=d['state'][:j+1]
    mv_miss = ~np.isfinite(med_mv) | (med_mv <= 0)
    log_mv_raw = np.log(np.where(~mv_miss, med_mv, np.nan))
    log_mv = np.where(np.isfinite(log_mv_raw), log_mv_raw, np.nanmedian(log_mv_raw))
    turn_miss = ~np.isfinite(med_turn) | (med_turn <= 0)
    log_turn_raw = np.log(np.where(~turn_miss, med_turn, np.nan))
    log_turn = np.where(np.isfinite(log_turn_raw), log_turn_raw, np.nanmedian(log_turn_raw))

    gem = np.array([1.0 if c[:3] in ("300", "301") else 0.0 for c in codes_arr])
    star = np.array([1.0 if c[:3] in ("688", "689") else 0.0 for c in codes_arr])
    sz_main = np.array([1.0 if c[:3] in ("000", "001", "002", "003") else 0.0 for c in codes_arr])

    mkt_ret_w = np.nanmean(r_w, axis=1)
    q20_mkt = np.nanquantile(mkt_ret_w, 0.20)
    calm_idx = np.where(np.isfinite(mkt_ret_w) & (mkt_ret_w >= q20_mkt))[0][-60:]
    r_calm = r_w[calm_idx]
    ok_pc = np.isfinite(r_calm).sum(axis=0) >= 20
    y_pc = np.zeros_like(r_calm)
    if ok_pc.any():
        rc_ok = r_calm[:, ok_pc]
        rc_dm = np.nan_to_num(rc_ok - np.nanmean(rc_ok, axis=0))
        y_pc[:, ok_pc] = rc_dm / np.linalg.norm(rc_dm, axis=0).clip(1e-12)
    U = np.linalg.eigh(y_pc @ y_pc.T)[1][:, -3:][:, ::-1]
    pcs = np.abs(y_pc.T @ U)
    for k_pc in range(3):
        pcs[~ok_pc, k_pc] = np.nanmedian(pcs[ok_pc, k_pc])

    valid_c = np.isfinite(r_calm)
    cnt_c = valid_c.sum(axis=1, keepdims=True)
    sum_c = np.nansum(r_calm, axis=1, keepdims=True)
    m_loo_c = np.where(cnt_c > 1, (sum_c - np.where(valid_c, r_calm, 0.0)) / np.maximum(cnt_c - valid_c, 1), np.nan)
    beta_arr = np.full(n_stocks, np.nan)
    for j in np.where(ok_pc)[0]:
        ok_j = valid_c[:, j] & np.isfinite(m_loo_c[:, j])
        if ok_j.sum() >= 20:
            b = m_loo_c[ok_j, j] - np.mean(m_loo_c[ok_j, j])
            den = float(b @ b)
            if den > 0:
                beta_arr[j] = float(b @ r_calm[ok_j, j]) / den
    beta_arr = np.where(np.isfinite(beta_arr), beta_arr, np.nanmedian(beta_arr))

    ret20_d = ret20_lag1[-1].copy()
    for back in range(2, 6):
        miss_r20 = ~np.isfinite(ret20_d)
        if not miss_r20.any():
            break
        ret20_d[miss_r20] = ret20_lag1[-back, miss_r20]
    ret20_d = np.where(np.isfinite(ret20_d), ret20_d, np.nanmedian(ret20_d))

    z_cols = [log_amt, med_tr, log_tick, log_mv]
    if mv_miss.any():
        z_cols.append(mv_miss.astype(float))
    z_cols.append(log_turn)
    if turn_miss.any():
        z_cols.append(turn_miss.astype(float))
    z_cols.extend([gem, star, sz_main, pcs[:, 0], pcs[:, 1], pcs[:, 2], beta_arr, ret20_d])
    X_ctrl = np.column_stack(z_cols)
    valid=(n>=120)&np.isfinite(X_ctrl).all(1)
    z,w,*_=project_fast(raw_bp,infl_bp,X_ctrl,codes_arr,med_tr,log_mv,valid,True)
    return z*w

def calc(x,dates,codes,jobs=5,one=False):
    d=matrices(x,dates,codes)
    start=np.where(np.nansum(d['eligible'],axis=1)>0)[0][0]
    end=len(dates)
    if one:start=end-1
    assert start>=251
    ins=[d[k] for k in ('loo','target','state','eligible')]
    import time
    t=time.monotonic()
    z=huber(ins,start,end,jobs)
    assert (z==0).sum()<.1*np.isfinite(z).sum()
    print('R2',z.shape,np.isfinite(z).sum(),'zeros',int((z==0).sum()),time.monotonic()-t,flush=True)
    with ThreadPoolExecutor(jobs) as pool:
        body=np.array(list(pool.map(lambda j:bp(d,j,codes),range(start,end))))
    near=np.nanquantile(d['cent'][start:],.85,axis=1)
    print('BP',np.isfinite(body).sum(),time.monotonic()-t,flush=True)
    return start,z,body,near

def cutoff(vec):
    ix=np.where(np.isfinite(vec))[0]
    ids=ix[np.argsort(vec[ix])]
    n=len(ids)
    out=np.full((2,len(vec)),np.nan)
    if n<3:return out
    for j,q in enumerate([1/3,2/3]):
        at=(n-2)*q
        i=int(at);r=np.arange(n)
        out[j,ids]=(1-at+i)*vec[ids[i+(r<=i)]]+(at-i)*vec[ids[i+1+(r<=i+1)]]
    return out

def prepare():
    test()
    pre=json.loads((T/(P+'preflight.json')).read_text())
    assert .95<=pre['all_median']<=1.05 and .95<=pre['qualified_median']<=1.05
    assert pre['reader']==digest(rp.__file__)
    v=source('ts_code trade_date volume close'.split(),start='20190101')
    w=weekly(v)
    del v
    print('weekly',w.shape,flush=True)
    cols='ts_code trade_date open high low close pre_close volume amount pct_chg turnover_rate_pct float_share_10k is_st_snapshot is_limit_down_est J'.split()+native
    v=source(cols,start='20230101')
    dates=np.sort(v.trade_date.unique())
    end=np.searchsorted(dates,'20261030',side='right')
    assert len(dates)-end==10 and dates[end-1]=='20261030'
    x=market(v[v.trade_date<='20261030'])
    c=np.sort(x.ts_code.unique())
    x=x.merge(w,on=['ts_code','trade_date'],how='left',validate='1:1')
    del w
    x['bear']=x.bear.astype('boolean')
    x['common0']=x.common0&x.bear.eq(False)
    assert x.loc[x.eligible,'weeks'].notna().all()
    print('input',len(x),x.loc[x.eligible,'trade_date'].min(),len(c),flush=True)
    # Synthetic canaries followed by one actual cut, before full evaluation.
    days=dates[:end]
    k=np.searchsorted(days,'20241231',side='right')
    tests=[]
    def prefix(k):
        sub=x.loc[x.trade_date<=days[k-1]].copy()
        a,z,b,n=calc(sub,days[:k].copy(),c,2,True)
        return k-1,z[0],b[0],n[0]
    tests.append(prefix(k))
    start,z,body,near=calc(x,days,c)
    for date in ['20250630','20260930']:tests.append(prefix(np.searchsorted(days,date,side='right')))
    proof=[]
    for k,r,b,n in tests:
        for item,u,vv in [('R2',r,z[k-start]),('BP',b,body[k-start]),('cent85',np.array([n]),np.array([near[k-start]]))]:
            same=np.array_equal(u,vv,equal_nan=True)
            proof.append(dict(date=days[k],feature=item,n=np.isfinite(u).sum(),max_abs_err=np.nanmax(abs(u-vv)),equal=same))
    pd.DataFrame(proof).to_csv(T/(P+'prefix_invariance.csv'),index=False)
    assert all(r['equal'] for r in proof),proof
    roster=json.loads(Path('QGQM_171_exclusions.json').read_text())
    clean=~np.isin(c,roster['kb']+roster['val'])
    assert len(set(roster['kb']+roster['val']))==54
    out=[]
    regime=x.groupby('trade_date').r.mean().rolling(20).mean()
    for name,ok in [('ALL',np.ones(len(c),bool)),('CLEAN',clean)]:
        q=x[x.eligible&x.ts_code.isin(c[ok])].copy()
        q=q.sort_values(['trade_date','amount','ts_code'],ascending=[True,False,True])
        q['rank_amt']=q.groupby('trade_date').cumcount()+1
        q=q[q[native[:4]].eq(1).any(axis=1)].copy()
        i=np.searchsorted(days,q.trade_date.values)-start
        j=np.searchsorted(c,q.ts_code.values)
        levels=np.array([cutoff(np.where(ok,r,np.nan)) for r in z])
        q['r2']=z[i,j];q['bp']=body[i,j]
        q['q33']=levels[i,0,j];q['q67']=levels[i,1,j]
        q['common']=q.common0&(q.cent<near[i])
        q['group']=name;q['regime']=np.where(q.trade_date.map(regime)>=0,'up','down')
        out.append(q[['ts_code','trade_date','group','regime','rank_amt','weeks','common','r2','bp','yy','q33','q67']+native[:4]])
    a=pd.concat(out,ignore_index=True)
    a.to_csv(T/'private/signals.csv',index=False)
    (T/(P+'signal_audit.json')).write_text(json.dumps(dict(first=days[start],last=days[-1],dates=len(z),n=int(np.isfinite(z).sum()),zero=int((z==0).sum()),missing=int(x.eligible.sum()-np.isfinite(z).sum()),full_excluded=len(roster['kb']+roster['val']),unit=pre['qualified_median']),indent=2))
    print('signals',a.shape,flush=True)
if __name__=='__main__':prepare()
