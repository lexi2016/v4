"""Single preregistered ACT-127 development screen, with no live or order entry."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from statistics import NormalDist
import subprocess
import sys
from time import monotonic
import warnings

import numpy as np
from scipy.stats import rankdata

from research.qgqm_act126 import qgqm_v2_p0_top5_screen as base

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
CTRL = ROOT / "controller"
TEMP = ROOT / "temp_cache"
PRE = CTRL / "writer_preregistered.json"
OUT = CTRL / "writer_evidence.json"
PRIOR_RECEIPT = base.ARCHIVE / "ACT126_QGQM_V2_P0_TOP5_SCREEN_20261204/controller/writer_evidence.json"
PRIOR_SHA = "737ca62bd4fb6ae9aae2725bb5bfb617ebc7e444fe8b646c71589d4003ca0a94"
PRIMARY = ("VWAP_TAIL_ASYM", "LMSW_C2_AMT")
EXPLORATORY = ("EB_LIMIT_MEM", "EB_LIMIT_MEM_ST_4_5_SENSITIVITY")
WORKERS = min(12, max(1, (os.cpu_count() or 4) - 4))
Q = base.Q
RULES = {
    "task": "ACT-127", "development": [base.FIRST, base.LAST],
    "evaluation": [base.FIRST_EVAL, base.LAST], "historical_feature_window": "[d-271,d-20], no values outside",
    "hypotheses": list(PRIMARY), "exploratory_only": list(EXPLORATORY), "grid_sweep": False,
    "VWAP": "TDX raw yuan prices, yuan amount and shares; valid candle H>L and raw L<=A/V<=H; each of 12 consecutive 21-session blocks first fits OLS with intercept of (C-A/V)/(H-L) on (C-O)/(H-L) across all valid raw pairs, including final t=d-20 without consulting next-open outcomes; then Spearman on finite paired residual versus next adjusted open/current adjusted close with t+1 <= d-20; min 10 valid pairs, at least 8 blocks, equal means, last block only 20 candidate pairs, positive rank sign",
    "LMSW": "positive amount only, complete previous 60 exchange positions contained in each window; finite adjacent trusted closes; exclude either side's nontrading, first day after a missing return or board-approximate limit close; next-day excess return versus intercept, current excess and current excess x log(amount detrend); same-day full-pool EW adjusted return; current and next H>L path marks required",
    "Huber": {"k": 1.345, "MAD_consistency": 0.6744897501960817,
              "scale": "median absolute residual about zero re-estimated per step",
              "max_steps": 50, "relative_max_coefficient_tolerance": 1e-8,
              "minimum_pairs": 100, "degenerate": "singular or unconverged unavailable",
              "within_variance": "squared-influence Huber sandwich and intercept/x1/x2 bread"},
    "EB": ["Step 1 estimate stock mean or Huber c2 and within-stock variance",
           "Step 2 within same date and frozen LOW_AMOUNT binary flag x exact board, n>=3, estimate mean and nonnegative sample variance minus mean measurement variance",
           "Step 3 linear posterior mu + between/(between+noise)*(estimate-mu); zero total variance contracts to prior"],
    "EB_limit": "not one-price; adjusted high/prior adjusted close >=9.5% or 19.5% date-effective frozen V1 board approximation, all-board 4.5% nominal ST sensitivity separately, no historical PIT ST asserted; fully observed next five sessions stock compounded return less full-pool compounded return; earlier price must be in-window; at least 3 events",
    "orthogonality": "exact ACT126 PRESS LOO (both raw and 1-h-weighted correlations); default 1e-10 enforced as frozen even though exact PRESS need not be unweighted orthogonal; ACT114 D3 and D8 correlations, frozen D3 median absolute veto 0.80; cross-candidate same-day pairwise correlations",
    "identity_persistence_support": "exact ACT126 code, frozen LOW_AMOUNT event union primary and both event types + LOW_AMOUNT auxiliary, 20-day joint path strata, 199 blocked draws, all four fixed censor levels",
    "placebos": "VWAP leads versus b_t mean alone, log amount mean alone, and conditional PRESS on both; LMSW versus c1 alone, log amount mean alone, and conditional PRESS on both. Body mean requires 80 valid days, log amount means 100 valid days. Primary residuals use own eligible support; gate4 additionally repeats with common support across all nuisance variants and same draws.",
    "multiplicity": "BH 0.05, BY 0.05, eBH exact ACT126 calibrator e=100*I(p<=.01) under marginal superuniformity; fixed family of 2 and cumulative 7 excluding EB limit; exact ACT126 primary identity p definition",
    "SPA": "ACT126 20-position noncircular block and 1999 draws against matched frozen V1; cumulative common complete paired outcome dates, two and seven families; DSR both N_eff=7/8 on same common dates and per-trial block Sharpe dispersion from the seven observed candidates",
    "verdict": "require all seven gates for advancement, ACT126 >=2 failures is eliminated, otherwise no advance; trigger conditional paper-account diagnostic only when a primary passes gates 1–5; close DNA mining when neither advances and outcomes defined sufficiently to assess the preregistered tests",
    "production_allowed": False, "orders_sent": False, "FIT_CUMULATIVE": 291,
}
NATIVE = r"""
#include <algorithm>
#include <array>
#include <cmath>
#include <limits>

constexpr double NA = std::numeric_limits<double>::quiet_NaN();
constexpr double K = 1.345;
constexpr int WIDTH = 252;
using Triple = std::array<double, 3>;
using Matrix = std::array<Triple, 3>;

double median(double *x, int n) {
    double *mid = x + n / 2;
    std::nth_element(x, mid, x + n);
    if (n % 2) return *mid;
    return (*mid + *std::max_element(x, mid)) * .5;
}
void rank(const double *x, int n, double *r) {
    std::array<int, 21> ids;
    for (int i = 0; i < n; ++i) ids[i] = i;
    std::sort(ids.begin(), ids.begin()+n, [&](int a, int b) { return x[a] < x[b]; });
    for (int i = 0; i < n;) {
        int j = i + 1;
        while (j < n && x[ids[i]] == x[ids[j]]) ++j;
        for (int a = i; a < j; ++a) r[ids[a]] = (i + j - 1) * .5;
        i = j;
    }
}
double block(const double *tail, const double *body, const double *overnight, int paired_positions) {
    double t[21], b[21], y[21], xr[21], yr[21], dm=0, bm=0;
    int n=0;
    for (int i=0; i<21; ++i) {
        if (!std::isfinite(tail[i]) || !std::isfinite(body[i])) continue;
        t[n]=tail[i]; b[n]=body[i]; y[n]=i<paired_positions?overnight[i]:NA;
        dm+=t[n]; bm+=b[n]; ++n;
    }
    if (n<10) return NA;
    dm/=n; bm/=n;
    double cov=0, bv=0;
    for (int i=0; i<n; ++i) { b[i]-=bm; t[i]-=dm; cov+=b[i]*t[i]; bv+=b[i]*b[i]; }
    if (bv<=1e-16) return NA;
    double fit=cov/bv, ern=0, tn=0;
    for (int i=0; i<n; ++i) { double e=t[i]-fit*b[i]; ern+=e*e; tn+=t[i]*t[i]; t[i]=e; }
    if (ern<=1e-24*std::max(1.,tn)) return NA;
    int pairs=0;
    for (int i=0; i<n; ++i) {
        if (!std::isfinite(y[i])) continue;
        t[pairs]=t[i]; y[pairs]=y[i]; ++pairs;
    }
    n=pairs;
    if (n<10) return NA;
    rank(t,n,xr); rank(y,n,yr);
    double cv=0, vx=0, vy=0, mean=(n-1)*.5;
    for (int i=0; i<n; ++i) { double a=xr[i]-mean, b=yr[i]-mean; cv+=a*b; vx+=a*a; vy+=b*b; }
    return vx>0 && vy>0 ? cv/std::sqrt(vx*vy) : NA;
}
bool solve(Matrix a, Triple b, Triple &x) {
    double largest=std::max({a[0][0],a[1][1],a[2][2]});
    for (int j=0;j<3;++j) {
        int best=j;
        for (int i=j+1;i<3;++i) if (std::abs(a[i][j])>std::abs(a[best][j])) best=i;
        if (std::abs(a[best][j])<=largest*1e-12) return false;
        std::swap(a[j],a[best]); std::swap(b[j],b[best]);
        for(int i=j+1;i<3;++i) {
            double f=a[i][j]/a[j][j];
            for(int k=j+1;k<3;++k) a[i][k]-=f*a[j][k];
            b[i]-=f*b[j];
        }
    }
    for (int j=2;j>=0;--j) {
        double q=b[j];
        for(int i=j+1;i<3;++i) q-=a[j][i]*x[i];
        x[j]=q/a[j][j];
    }
    return true;
}

struct Regression { double c1,c2,var,samples; };
Regression huber(const double *r, const double *v, const double *y) {
    double a[WIDTH],b[WIDTH],q[WIDTH], scratch[WIDTH],res[WIDTH],w[WIDTH];
    int n=0;
    for(int i=60;i<WIDTH-1;++i) {
        if(!std::isfinite(r[i]) || !std::isfinite(y[i]) || !std::isfinite(v[i])) continue;
        a[n]=r[i]*100.; b[n]=a[n]*v[i]; q[n]=y[i]*100.; w[n]=1.; ++n;
    }
    if(n<100) return {NA,NA,NA,double(n)};
    Triple beta{}, prev{};
    double scale=NA;
    for(int step=0;step<=50;++step) {
        Matrix g{}; Triple h{};
        for(int i=0;i<n;++i) {
            Triple x{1.,a[i],b[i]};
            for(int j=0;j<3;++j) {
                const double wx=w[i]*x[j];
                h[j]+=wx*q[i];
                for(int k=0;k<3;++k) g[j][k]+=wx*x[k];
            }
        }
        if(!solve(g,h,beta)) return {NA,NA,NA,double(n)};
        for(int i=0;i<n;++i) {
            res[i]=q[i]-beta[0]-a[i]*beta[1]-b[i]*beta[2];
            scratch[i]=std::abs(res[i]);
        }
        scale=median(scratch,n)/0.6744897501960817;
        if(scale<=1e-12) return {NA,NA,NA,double(n)};
        if(step && std::max({std::abs(beta[0]-prev[0]),std::abs(beta[1]-prev[1]),std::abs(beta[2]-prev[2])})
                   <=1e-8*(1+std::max({std::abs(prev[0]),std::abs(prev[1]),std::abs(prev[2])}))) break;
        if(step==50) return {NA,NA,NA,double(n)};
        for(int i=0;i<n;++i) w[i]=std::min(1.,K*scale/std::max(std::abs(res[i]),1e-30));
        prev=beta;
    }
    Matrix bread{};
    for(int i=0;i<n;++i) {
        if(std::abs(res[i])>K*scale) continue;
        Triple x{1.,a[i],b[i]};
        for(int j=0;j<3;++j) for(int k=0;k<3;++k) bread[j][k]+=x[j]*x[k];
    }
    Triple influence{};
    if(!solve(bread,Triple{0.,0.,1.},influence)) return {NA,NA,NA,double(n)};
    double var=0.;
    for(int i=0;i<n;++i) {
        double f=(influence[0]+a[i]*influence[1]+b[i]*influence[2])*
                 std::clamp(res[i],-K*scale,K*scale);
        var+=f*f;
    }
    return {beta[1],beta[2],var*n/(n-3),double(n)};
}

extern "C" void build(const int count, const int nd, const int first,
    const double* tail, const double* body, const double* overnight,
    const double* r, const double* volume, const double* y, const double* funds,
    const double* event, const double* event_st, const double* forward, double* out) {
    double whole[1400], terminal[1400];
    if(count>1400) return;
    for(int i=0;i+20<count;++i) {
        whole[i]=block(tail+i,body+i,overnight+i,21);
        terminal[i]=block(tail+i,body+i,overnight+i,20);
    }
    for(int k=0;k<nd;++k) {
        const int start=first+k-271;
        double values[12]={NA,NA,NA,NA,NA,NA,NA,NA,NA,NA,NA,NA};
        if(start>=0 && start+WIDTH<=count) {
            double val=0; int n=0;
            for(int b=0;b<12;++b) {
                const int i=start+b*21;
                double x=b<11?whole[i]:terminal[i];
                if(std::isfinite(x)) { val+=x; ++n; }
            }
            if(n>=8) values[0]=val/n;
            double control_b=0,control_f=0; int nb=0,nf=0;
            for(int i=start;i<start+WIDTH;++i) {
                if(std::isfinite(body[i])) {control_b+=body[i];++nb;}
                if(std::isfinite(funds[i])) {control_f+=funds[i];++nf;}
            }
            if(nb>=80) values[1]=control_b/nb;
            if(nf>=100) values[2]=control_f/nf;
            Regression fit=huber(r+start,volume+start,y+start);
            values[3]=fit.c1; values[4]=fit.c2; values[5]=fit.var; values[6]=fit.samples;
            for (int s=0;s<2;++s) {
                const double* which=s?event_st:event;
                int n=0; double total=0., sq=0.;
                for(int i=start+1;i+5<start+WIDTH;++i) {
                    if(!(which[i]>0.) || !std::isfinite(forward[i])) continue;
                    const double val=forward[i]; ++n; total+=val; sq+=val*val;
                }
                const int col=7+s*2;
                if(n>=3) {
                    values[col]=total/n;
                    values[col+1]=std::max(0.,(sq-total*total/n)/(n*(n-1.)));
                }
            }
        }
        for(int i=0;i<12;++i) out[i*nd+k]=values[i];
    }
}
"""

def safe_ratio(a, b):
    return base.valid_divide(a, b)

def freeze_file(path, obj):
    base.prior.write(path, obj)

def compile_kernel():
    kernel = TEMP / "act127_feature_kernel.cc"
    library = TEMP / "act127_feature_kernel.dylib"
    kernel.write_text(NATIVE, encoding="utf-8")
    result = subprocess.run(["/usr/bin/clang++", "-std=c++17", "-O3", "-dynamiclib",
                             str(kernel), "-o", str(library)], check=True, capture_output=True, text=True)
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    lib = ctypes.CDLL(str(library))
    func = lib.build
    vector = np.ctypeslib.ndpointer(dtype=np.float64, flags="C_CONTIGUOUS")
    func.argtypes = [ctypes.c_int]*3 + [vector]*11
    func.restype = None
    return lib, func

class RawCapture(base.RawObserver):
    """Reuse signed reader and its archive/native merge; emit only derived in-memory raw paths."""
    def __init__(self, dates, ids):
        super().__init__(dates, ids)
        self.tail, self.body = (np.full(self.values.shape[1:], np.nan) for _ in range(2))
        self.vwap_bad = self.vwap_valid = self.one_price = 0

    @contextmanager
    def bound(self):
        local = base.prior.local_daily
        original = local._rehab_state

        def observed(code, sources, roots, ledger):
            result = original(code, sources, roots, ledger)
            if self.pending and result[0] is not None:
                rows = np.fromiter(self.pending, dtype=int, count=len(self.pending))
                cents = np.asarray(tuple(self.pending.values()), dtype=float)
                opening, high, low, close, amount, shares = cents.T
                candle = (low > 0) & (low <= np.minimum(opening, close)) & (np.maximum(opening, close) <= high) & (shares > 0)
                path = candle & (high > low)
                vwap = safe_ratio(100. * amount, shares)
                valid = path & np.isfinite(vwap) & (vwap >= low) & (vwap <= high)
                self.one_price += int((candle & (high == low)).sum())
                self.vwap_valid += int(valid.sum())
                self.vwap_bad += int((path & ~valid).sum())
                self.body[rows[path], self.col] = (close[path] - opening[path]) / (high[path] - low[path])
                self.tail[rows[valid], self.col] = (close[valid] - vwap[valid]) / (high[valid] - low[valid])
            return result

        local._rehab_state = observed
        try:
            with super().bound():
                yield
        finally:
            local._rehab_state = original

def authenticated_read():
    capture = []
    kind = base.RawObserver
    def factory(*args):
        observer = RawCapture(*args)
        capture.append(observer)
        return observer
    base.RawObserver = factory
    try:
        tape, opening, raw, first, oracle, ledger = base.read_historical()
    finally:
        base.RawObserver = kind
    observed, = capture
    return tape, opening, raw, first, oracle, ledger, observed

def board_limits(dates, ids):
    board=np.array([base.board_id(code) for code in ids])
    after=np.asarray(dates)>="2020-08-24"
    return np.where((board==3)[None,:] | ((board==2)[None,:] & after[:,None]), .195, .095)

def features(tape, captured, first, func):
    dates, symbols = tape.close.shape
    if dates > 1400:
        raise ValueError("SIGNED_DEVELOPMENT_AXIS_EXCEEDS_NATIVE_BOUND")
    bank = np.full((12, dates-first, symbols), np.nan)
    active = (tape.state == base.prior.TRADE) & np.isfinite(tape.amount) & (tape.amount > 0)
    valid_close = np.where(active, tape.close, np.nan)
    r = base.ratio_change(valid_close)
    enough = np.isfinite(r)
    market = safe_ratio(np.nansum(r, axis=1), enough.sum(axis=1))
    excess = r - market[:,None]
    limit = board_limits(tape.dates, tape.ids)
    suspect = enough & (np.abs(r) >= limit)
    path = active & np.isfinite(captured.body)
    reg = np.where(path & enough & ~suspect, excess, np.nan)
    log_amount = np.log(np.where(active, tape.amount*1000., np.nan))
    valid_amount = np.isfinite(log_amount)
    prefix = np.vstack((np.zeros(symbols), np.cumsum(np.where(valid_amount, log_amount, 0.), axis=0)))
    count = np.vstack((np.zeros(symbols, dtype=int), np.cumsum(valid_amount, axis=0)))
    vol = np.full_like(log_amount, np.nan)
    vol[60:] = np.where(count[60:-1] - count[:-61] == 60,
                        log_amount[60:] - (prefix[60:-1] - prefix[:-61])/60., np.nan)
    del prefix, count, valid_amount, excess
    overnight = np.full_like(valid_close, np.nan)
    overnight[:-1] = safe_ratio(np.where(active[1:], tape.opening[1:], np.nan), valid_close[:-1]) - 1.
    prior_close = np.vstack((np.full(symbols,np.nan), valid_close[:-1]))
    limit_high = safe_ratio(np.where(path,tape.high,np.nan), prior_close)-1.
    event = np.where(path & enough & (limit_high >= limit), 1., 0.)
    event_st = np.where(path & enough & (limit_high >= .045), 1., 0.)
    forward = np.full_like(valid_close, np.nan)
    stock_gross, market_gross = np.ones((dates-5, symbols)), np.ones(dates-5)
    for j in range(1,6):
        stock_gross *= 1. + r[j:dates-5+j]
        market_gross *= 1. + market[j:dates-5+j]
    forward[:-5] = stock_gross - market_gross[:,None]
    next_r = np.vstack((reg[1:], np.full(symbols,np.nan)))
    inbound = (np.where(active,captured.tail,np.nan), np.where(active,captured.body,np.nan), overnight, reg, vol, next_r,
               log_amount, event, event_st, forward)
    def batch(lo,hi):
        for i in range(lo,hi):
            x = [np.ascontiguousarray(w[:,i]) for w in inbound]
            out = np.empty((12, dates-first))
            func(dates, dates-first, first, *x, out)
            bank[:,:,i] = out
        return hi
    chunk=16
    slices=[(lo,min(lo+chunk,symbols)) for lo in range(0,symbols,chunk)]
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for i in range(0,len(slices),2*WORKERS):
            tasks=[pool.submit(batch,lo,hi) for lo,hi in slices[i:i+2*WORKERS]]
            for task in tasks:
                progressed=task.result()
            print(f"ACT127_NATIVE_FEATURES={progressed}/{symbols}", flush=True)
    assert progressed==symbols
    diagnostics={"VWAP_eligible_candles":captured.vwap_valid, "VWAP_outside_or_undefined":captured.vwap_bad,
        "one_price_candles_masked":captured.one_price, "LMSW_defined_adjacent_returns":int(enough.sum()),
        "LMSW_board_approx_close_exclusions":int(suspect.sum()),
        "LMSW_board_approx_close_exclusion_fraction":float(suspect.sum()/enough.sum()) if enough.any() else None,
        "resumption_boundary":"an adjacent pair is rejected if either return cannot be defined; both sides must have a non-one-price path",
        "market_available_daily_sessions":int(np.isfinite(market).sum()),
        "positive_amount_date_bounds_only":True, "real_market_rows_written":0,
        "feature_counts_by_input":[int(x) for x in np.isfinite(bank).sum(axis=(1,2))]}
    return bank, diagnostics

def empirical_bayes(x, noise, low, board):
    out=np.full_like(x,np.nan)
    for group in np.unique(board):
        for flag in (False,True):
            valid=(board==group)&(low==flag)&np.isfinite(x)&np.isfinite(noise)&(noise>=0)
            if valid.sum()<3:
                continue
            z,var=x[valid],noise[valid]
            center=z.mean()
            prior_variance=max(0.,z.var(ddof=1)-var.mean())
            weight=safe_ratio(prior_variance,prior_variance+var)
            out[valid]=center+np.nan_to_num(weight,nan=0.)*(z-center)
    return out

def project_baseline(tape, opening, raw, first, oracle):
    previous = base.extract_features(tape, raw, first)
    comparators=[]
    original=base.v114.project
    def observed(*args,**kwargs):
        data=original(*args,**kwargs)
        comparators.append(np.array(data.scores, copy=True))
        return data
    base.v114.project=observed
    try:
        z, pret, d2, strata, events, low, qa, d3, ao, contract = base.frozen_day(
            tape,opening,first,oracle,previous)
    finally:
        base.v114.project=original
    comp=np.stack(comparators,axis=1)
    if comp.shape != (2, len(strata), len(tape.ids)):
        raise ValueError(("FROZEN_D3_D8_AXIS_DRIFT",comp.shape))
    return z,pret,d2,strata,events,low,comp,contract

def summarize_correlations(pairs):
    val=[pair[0] for pair in pairs]
    return {"days":len(pairs), "matched_stock_sessions":sum(x[1] for x in pairs),
            "mean_signed":float(np.mean(val)) if val else None,
            "median_abs":float(np.median(np.abs(val))) if val else None,
            "max_abs":float(np.max(np.abs(val))) if val else None}

def residuals(bank, old, pret, d2, low, comparator, board):
    steps=len(pret)
    out=np.full((10,*pret.shape),np.nan)
    quality=[[] for _ in range(4)]
    controlled_qa=[[],[]]
    matrix_names=[*base.NAMES,*PRIMARY,*EXPLORATORY,*base.v114.TRAITS]
    accum={(i,j):[] for i in range(len(matrix_names)) for j in range(i+1,len(matrix_names))}
    eb_known=np.zeros(3,dtype=int)
    for t in range(steps):
        v,b,amount,c1,c2,noise,npairs,eb,v_eb,st,v_st,_=bank[:,t]
        adjusted=empirical_bayes(c2,noise,low[t],board)
        visit=empirical_bayes(eb,v_eb,low[t],board)
        sensitivity=empirical_bayes(st,v_st,low[t],board)
        eb_known+=np.isfinite((adjusted,visit,sensitivity)).sum(axis=1)
        p,a=pret[t],d2[t]
        for k,x in enumerate((v,adjusted,visit,sensitivity)):
            r, qa=base.loo(x,p,a)
            out[k,t]=r
            if qa is not None:
                quality[k].append(qa)
        out[4,t],_=base.loo(b,p,a)
        out[5,t],_=base.loo(amount,p,a)
        out[6,t],qa=base.loo(v,p,a,b,amount)
        if qa is not None:
            controlled_qa[0].append(qa)
        out[7,t],_=base.loo(c1,p,a)
        out[8,t],_=base.loo(amount,p,a)
        out[9,t],qa=base.loo(adjusted,p,a,c1,amount)
        if qa is not None:
            controlled_qa[1].append(qa)
        vectors=(*old[:5,t], *out[:4,t], *comparator[:,t])
        for i,j in accum:
            overlap=np.isfinite(vectors[i]) & np.isfinite(vectors[j])
            if overlap.sum()<3:
                continue
            c=base.pearson(vectors[i][overlap],vectors[j][overlap])
            if c is not None:
                accum[i,j].append((c,int(overlap.sum())))
    d3_index=matrix_names.index(base.v114.TRAITS[0])
    q=[base.ortho_report(quality[i],accum[5+i,d3_index]) for i in range(4)]
    full={matrix_names[i]:{matrix_names[j]:summarize_correlations(accum[min(i,j),max(i,j)])
        for j in range(len(matrix_names)) if j!=i} for i in range(len(matrix_names))}
    return out,q,[{f"regressor_{j+1}":summarize_correlations([(x["raw"][j],x["n"]) for x in audit if x["raw"][j] is not None])
                    for j in range(4)} for audit in controlled_qa],full,eb_known.tolist()

def evaluation_inputs(tape,opening,one_price,first,strata,events,low):
    yields,nofill,censors,payoff=base.outcome_panel(tape,opening,one_price,first)
    n=len(yields)
    low=low[:n]
    events=events[:n]
    cohorts=(low&(events>0),low&(events==1),low&(events==2),low)
    missing=len(strata)-n
    pad=lambda source,default: np.pad(source,((0,missing),(0,0)),constant_values=default)
    return yields,nofill,cohorts,(
        pad(yields,np.nan),tuple(pad(x,False) for x in censors),tuple(pad(x,False) for x in cohorts)),payoff

def reconstruct_prior(old, baseline, strata, yields, nofill, cohorts, identity_input, receipt):
    pret,d2=baseline
    fans=np.isfinite(old)&(strata>=0)
    aoi=fans[[3,5,6]].all(axis=0)
    prior_daily=[]
    prior_p=[]
    for j,name in enumerate(base.NAMES):
        support=aoi if j==3 else fans[j]
        r,_=base.identity_tests(old[j],support,strata,*identity_input,j)
        p=r[base.COHORTS[0]]["none"]["p_ID"]
        if p != receipt["candidates"][name]["primary_p_ID"]:
            raise ValueError(("ACT126_PRIMARY_P_PARITY_FAILURE",name,p))
        daily, metrics=base.day_outcomes(support[:len(yields)],old[j,:len(yields)],
            pret[:len(yields)],d2[:len(yields)],yields,nofill,cohorts[0])
        expected=receipt["candidates"][name]["matched_performance"]
        if not all((type(w) not in (float,int) and w==metrics[k]) or
                   (type(w) in (float,int) and metrics[k] is not None and
                    math.isclose(w,metrics[k],rel_tol=1e-10,abs_tol=1e-14)) for k,w in expected.items()):
            raise ValueError(("ACT126_MATCHED_PATH_PARITY_FAILURE",name))
        prior_daily.append(daily)
        prior_p.append(p)
    arr=np.column_stack(prior_daily)
    spa=base.consistent_spa(arr)
    for k in ("p_value","adjusted_candidate_p","shared_pair_days","bootstrap_start_matrix_sha256"):
        if spa[k] != receipt["SPA"][k]:
            raise ValueError(("ACT126_FAMILY_SPA_PARITY_FAILURE",k,spa[k],receipt["SPA"][k]))
    return prior_p,arr,{k:spa[k] for k in ("p_value","adjusted_candidate_p","shared_pair_days","bootstrap_start_matrix_sha256")}

def family(p):
    bh_q,bh_rej=base.bh(p)
    h=sum(1/j for j in range(1,len(p)+1))
    by_q=np.minimum(1.,bh_q*h)
    e,rej=base.e_bh(p)
    return {"p_values":list(p),"BH_q":bh_q.tolist(),"BY_q":by_q.tolist(),
            "BH_reject":bh_rej.tolist(),"BY_reject":(by_q<=Q).tolist(),
            "e_values":e.tolist(),"eBH_reject":rej.tolist(),"BY_harmonic":h,
            "attainable_min_p":1/(1+base.PERMS),
            "first_BY_threshold":Q/(len(p)*h),"first_eBH_threshold":len(p)/Q,
            "max_e_value_ACT126_calibrator":100.}

def alternate_dsr(data, effective):
    standard=base.dsr(data)
    actual=standard.get("fixed_trials")
    standard["observed_candidate_series"]=actual
    standard["effective_trials"] = effective
    if effective==actual or standard.get("trial_sharpe_sample_sd") is None:
        return standard
    n=standard["blocks_with_defined_shared_pairs"]
    normal,gamma=NormalDist(),.5772156649015329
    sd=standard["trial_sharpe_sample_sd"]
    expected=sd*((1-gamma)*normal.inv_cdf(1-1/effective)+gamma*normal.inv_cdf(1-1/(effective*math.e)))
    standard["deflated_benchmark_sharpe"]=expected
    for row in standard["per_candidate"]:
        s=row["block_sharpe"]
        if s is None:
            continue
        variance=1-row["skew"]*s+(row["pearson_kurtosis"]-1)*s*s/4
        row["DSR"]=normal.cdf((s-expected)*math.sqrt((n-1)/variance)) if variance>0 else None
    return standard

def gates(candidate, corrected=None, spa=None, j=None, dsr7=None, dsr8=None):
    qor, pers=candidate["orthogonality"],candidate["persistence"]["by_lag"]
    raw=qor["raw_PRESS_pearson"]+qor["leverage_weighted_pearson"]
    comparison=qor["D3_VOL_ASYM_ORTHO"]["median_abs_corr"]
    declared=all(x["max_abs"] is not None for x in raw) and comparison is not None
    orth=declared and max(x["max_abs"] for x in raw)<base.ORTH_TOL and comparison<base.D3_MAX
    self_known=all(x["own"] is not None for x in pers.values())
    persistence=self_known and all(x["own"]>0 and x["uplift"]>1e-14 and x["movable_stock_sessions"]>0 for x in pers.values())
    u=candidate["identity"][base.COHORTS[0]]
    test_known=all(x["T_true"] is not None for x in u.values())
    test=test_known and base.pass_identity(u["none"]) and all(base.positive(x) for x in u.values())
    core={"1_LOO_D3":base.go(orth,declared), "2_PERSISTENCE":base.go(persistence,self_known),
          "3_IDENTITY_CENSOR":base.go(test,test_known)}
    if j is None:
        return core | {k:"EXPLORATORY_ONLY" for k in (
            "4_LOW_AMOUNT_PLACEBO","5_FDR","6_SPA","7_DSR")}
    p=candidate["placebo"]
    c=[p[label][base.COHORTS[0]]["none"] for label in ("primary","nuisance_1","amount_only","conditional_on_both")]
    stand=candidate["identity"]["LOW_AMOUNT"]["none"]
    defined=stand["T_true"] is not None and all(x["T_true"] is not None for x in c)
    controls=(defined and base.pass_identity(stand) and base.pass_identity(c[0]) and base.pass_identity(c[3]) and
              c[3]["uplift_true_minus_median"]>max(x["uplift_true_minus_median"] for x in c[1:3])+1e-14)
    idx=j+len(base.NAMES)
    spa_valid=spa["p_value"] is not None and spa["lrv"][idx]>1e-24
    d7,d8=dsr7["per_candidate"][idx]["DSR"],dsr8["per_candidate"][idx]["DSR"]
    return core | {"4_LOW_AMOUNT_PLACEBO":base.go(controls,defined),
        "5_FDR":base.go(all(corrected[k][idx] for k in ("BY_reject","BH_reject","eBH_reject")),u["none"]["T_true"] is not None),
        "6_SPA":base.go(spa_valid and spa["p_value"]<=Q and spa["adjusted_candidate_p"][idx]<=Q,spa_valid),
        "7_DSR":base.go(d7 is not None and d8 is not None and min(d7,d8)>=base.DSR_CUTOFF,d7 is not None and d8 is not None)}

def screen(tape, opening, raw, first, oracle, io, captured, kernel, prior, identity, tests):
    new, stats=features(tape,captured,first,kernel)
    old,pret,d2,strata,events,low,comp,contract=project_baseline(tape,opening,raw,first,oracle)
    fit,quality,nuisance,matrix,ebn=residuals(new,old,pret,d2,low,comp,
                                             np.array([base.board_id(x) for x in tape.ids]))
    del new, comp
    yields,nofill,cohorts,identity_input,payoff=evaluation_inputs(
        tape,opening,raw[3],first,strata,events,low)
    old_p,old_returns,old_spa=reconstruct_prior(old,(pret,d2),strata,yields,nofill,cohorts,identity_input,prior)
    del old, raw
    supports=np.isfinite(fit)&(strata>=0)
    results={}
    daily=[]
    for i,name in enumerate((*PRIMARY,*EXPLORATORY)):
        eligible=supports[i]
        r,layout=base.identity_tests(fit[i],eligible,strata,*identity_input,i+len(base.NAMES))
        history=base.persistence(np.where(eligible,fit[i],np.nan),strata)
        ordinal=np.where(eligible,fit[i],np.nan)
        row={"scope":"PRIMARY" if i<2 else "EXPLORATORY_NOT_IN_FDR_OR_SPA_FAMILY",
             "orthogonality":quality[i],"identity":r,"exchangeability_layout":layout,
             "persistence":history,
             "known_feature_positions":int(np.isfinite(ordinal).sum())}
        if i<2:
            ids=(i,4+3*i,5+3*i,6+3*i)
            match=supports[list(ids)].all(axis=0)
            placebos={}
            expected=None
            for tag,ix in zip(("primary","nuisance_1","amount_only","conditional_on_both"),ids,strict=True):
                placebos[tag],matching=base.identity_tests(fit[ix],match,strata,*identity_input,i+len(base.NAMES))
                if expected is not None and expected!=matching:
                    raise ValueError("NUISANCE_COMMON_SUPPORT_DRIFT")
                expected=matching
            row["placebo"]=placebos
            row["placebo_common_support_positions"]=int(match.sum())
            row["conditional_PRESS"]=nuisance[i]
            series,paired=base.day_outcomes(eligible[:len(yields)],fit[i,:len(yields)],pret[:len(yields)],
                                           d2[:len(yields)],yields,nofill,cohorts[0])
            row["matched_performance"]=paired
            daily.append(series)
        else:
            row["ST_boundary"]="4.5% proxy applied without PIT ST labels; pre-2026-07-06 status unavailable"
        results[name]=row
        print(f"ACT127_IDENTITY_AND_PERSISTENCE={i+1}/4",flush=True)
    pt=[results[n]["identity"][base.COHORTS[0]]["none"]["p_ID"] for n in PRIMARY]
    current=np.column_stack(daily)
    cumulative=np.column_stack((old_returns,current))
    spa_current,spa=base.consistent_spa(current),base.consistent_spa(cumulative)
    eff7,eff8=alternate_dsr(cumulative,7),alternate_dsr(cumulative,8)
    corrected=family(old_p+pt)
    current_fdr=family(pt)
    passed_1_5=[]
    for i,name in enumerate((*PRIMARY,*EXPLORATORY)):
        item=results[name]
        gs=gates(item,corrected,spa,i if i<2 else None,eff7,eff8)
        hits=sum(x=="FAIL" for x in gs.values())
        if i<2:
            item["verdict"]=("ADVANCE_RESEARCH_ONLY" if set(gs.values())=={"PASS"} else
                             "ELIMINATED_TWO_STRIKES" if hits>=2 else "DO_NOT_ADVANCE")
            item.update(primary_p_ID=pt[i],
                        SPA_adjusted_p=spa["adjusted_candidate_p"][len(base.NAMES)+i],
                        DSR_N_eff_7=eff7["per_candidate"][len(base.NAMES)+i]["DSR"],
                        DSR_N_eff_8=eff8["per_candidate"][len(base.NAMES)+i]["DSR"])
            if all(v=="PASS" for v in list(gs.values())[:5]):
                passed_1_5.append(name)
        else:
            item["verdict"]=("EXPLORATORY_SENSITIVITY_ELIMINATED" if hits>=2 else
                             "EXPLORATORY_ONLY_NO_ADVANCEMENT")
        item.update(gates=gs,strikes=hits)
    advance=sum(results[name]["verdict"]=="ADVANCE_RESEARCH_ONLY" for name in PRIMARY)
    primary_gates=[results[name]["gates"] for name in PRIMARY]
    adjudicable=all(any(v=="FAIL" for v in g.values()) for g in primary_gates)
    adjudication=("ADVANCE_RESEARCH_ONLY" if advance else "NINE_COL_V2_DNA_MINING_CLOSED"
                  if adjudicable and not passed_1_5 else "CANNOT_CONFIRM_CLOSURE")
    if passed_1_5:
        raise ValueError(("GATES_1_TO_5_PASSED_AUTHORIZED_ACCOUNT_DIAGNOSTIC_REQUIRED",passed_1_5))
    print("ACT127_CUMULATIVE_MULTIPLICITY_AND_SPA_COMPLETE",flush=True)
    return {"status":"PASS_SCREEN_EXECUTED","task":"ACT-127",
            "adjudication":adjudication,"primary_advanced":advance,
            "paper_account_diagnostic":"NOT_TRIGGERED_ZERO_PRIMARY_PASS_1_TO_5",
            "source_identity":identity, "ACT126_evidence_sha256":PRIOR_SHA,
            "ACT126_prior_five_parity":{"primary_identity_p":dict(zip(base.NAMES,old_p,strict=True)),
                "same_matched_performance":True,"five_series_SPA_recomputed":old_spa},
            "source_bundle_sha256":base.V1_BUNDLE,
            "four_frozen_source_files_verified":base.source_guard.verify_bundle(HERE.parents[1]),
            "fixture_checks":tests,"signed_io":io,"frozen_benchmark":contract,
            "development_axis":{"first":tape.dates[0],"last":tape.dates[-1],
                "evaluation_first":tape.dates[first],"evaluation_last":tape.dates[-1],
                "mature_outcomes":payoff,"session_count":len(tape.dates),"roster_length":len(tape.ids)},
            "features":stats | {"same_day_EB_finite_positions_C2_limit_limitST":ebn},
            "orthogonality_matrix":matrix,"candidates":results,
            "family_2":current_fdr|{"names":list(PRIMARY)},
            "family_7":corrected|{"names":[*base.NAMES,*PRIMARY]},
            "SPA_family_2":spa_current,"SPA_family_7":spa,
            "DSR_by_effective_trials":{"7":eff7,"8":eff8},
            "governance":{"real_2024_plus_decoded_bytes":0,"pre_domain_numeric_bytes":0,"minute_read":0,
                "orders_sent":False,"V1_2_FIT_CUMULATIVE":291,"RESEARCH_ONLY":True,"production_allowed":False,
                "buy_gate_updated":False,"PFT_V4_ZERO_CONTACT":True,"V2_preregistered_primary":2,
                "V2_exploratory_modules":1,"V2_grid_trials":0}}

def self_test(func):
    k=273
    axis=np.arange(k,dtype=float)
    rng=np.random.default_rng(127)
    b=rng.uniform(-.9,.9,k)
    e=rng.standard_normal(k)
    v=rng.normal(0,.7,k)
    r=rng.normal(0,.03,k)
    y=.0001+.3*r+.8*r*v+rng.normal(0,.00065,k)
    y[77]+=.03
    t=2*b+.2*e
    events=(np.arange(k)%27==2).astype(float)
    inputs=[t,b,e,r,v,y,axis/3,events,events,axis/1000]
    dest=np.empty((12,1))
    func(k,1,271,*inputs,dest)
    def vwap_reference(tail, body, overnight, fit_on_pairs=False):
        expected=[]
        for i in range(12):
            lo=i*21
            sl=slice(lo,lo+21)
            design=np.column_stack((np.ones(21),body[sl]))
            tsub=tail[sl]
            outcomes=overnight[sl]
            pairs=np.isfinite(outcomes)
            if i==11:
                pairs[-1]=False
            train=pairs if fit_on_pairs else slice(None)
            coefficients=np.linalg.lstsq(design[train],tsub[train],rcond=None)[0]
            residual=tsub-design@coefficients
            expected.append(float(np.corrcoef(rankdata(residual[pairs]),rankdata(outcomes[pairs]))[0,1]))
        return np.mean(expected)
    assert abs(dest[0,0]-vwap_reference(t,b,e))<1e-12
    before=dest[0,0]
    e_right=e.copy()
    e_right[251]=1e8
    func(k,1,271,t,b,e_right,*inputs[3:],dest)
    assert dest[0,0]==before
    t_right=t.copy()
    t_right[251]+=25.0
    func(k,1,271,t_right,b,e_right,*inputs[3:],dest)
    assert abs(dest[0,0]-vwap_reference(t_right,b,e_right))<1e-12 and abs(dest[0,0]-before)>1e-4
    e_missing=e.copy()
    e_missing[245:250]=np.nan
    func(k,1,271,t_right,b,e_missing,*inputs[3:],dest)
    right=vwap_reference(t_right,b,e_missing)
    assert abs(dest[0,0]-right)<1e-12 and abs(right-vwap_reference(t_right,b,e_missing,True))>1e-4
    func(k,1,271,*inputs,dest)
    assert abs(dest[4,0]-.8)<.015 and abs(dest[3,0]-.3)<.015 and dest[5,0]>0 and dest[6,0]==191
    selected=[x for i,x in enumerate(inputs[-1]) if 1<=i<247 and events[i]]
    assert np.isclose(dest[7,0],np.mean(selected)) and np.isclose(dest[8,0],np.var(selected,ddof=1)/len(selected))
    tail=np.array(dest,copy=True)
    for w in inputs:
        w[252:]=np.nan
    func(k,1,271,*inputs,dest)
    assert np.array_equal(dest,tail,equal_nan=True)
    inputs[4][:160]=np.nan
    func(k,1,271,*inputs,dest)
    assert np.isnan(dest[4,0]) and dest[6,0]==91
    raw=np.array([0.,1.,2.])
    assert np.allclose(empirical_bayes(raw,np.ones(3),np.ones(3,bool),np.zeros(3)),1.)
    f=family([.005,.03,.05,1,1,1,1])
    assert f["BH_reject"]==[True]+[False]*6 and not any(f["BY_reject"])
    assert math.isclose(f["BY_q"][0],.005*7*sum(1/i for i in range(1,8)))
    return {"status":"PASS","checks":["VWAP_NUMERICAL_BLOCK_SPEARMAN","VWAP_RIGHT_EDGE_RAW_VS_FUTURE_RETURN","VWAP_OLS_INDEPENDENT_OF_MISSING_PAIR_OUTCOMES", "LMSW_COEFFICIENT_OUTLIER",
         "LMSW_100_PAIRS","EB_LIMIT_EVENT_COUNT_AND_VARIANCE","POST_RIGHT_EDGE_MUTATION_UNCHANGED",
         "EB_ZERO_BETWEEN_CONTRACTION","BH_VS_BY_SEVEN_FAMILY"]}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    for flag in ("freeze","run","self-test"):
        mode.add_argument("--"+flag,action="store_true")
    args=parser.parse_args()
    warnings.filterwarnings("ignore",message="All-NaN slice encountered",category=RuntimeWarning)
    warnings.filterwarnings("ignore",message="Mean of empty slice",category=RuntimeWarning)
    version={"python":sys.version.split()[0],"numpy":np.__version__}
    dll,kernel=compile_kernel()
    fixtures=self_test(kernel)
    identity=base.fingerprint(HERE)
    locked={"rules":RULES,"source_identity":identity,
            "kernel_source_sha256":sha256(NATIVE.encode()).hexdigest(),"version":version,
            "fixture_checks":fixtures}
    if args.self_test:
        print(json.dumps(fixtures),flush=True)
        return
    if args.freeze:
        freeze_file(PRE,locked)
        print(f"ACT127_FROZEN_BEFORE_HISTORICAL_ACCESS={base.fingerprint(PRE)['sha256']}",flush=True)
        return
    if json.loads(PRE.read_bytes())!=locked:
        raise ValueError("ACT127_PREREGISTRATION_DRIFT")
    if any(p.exists() for p in (OUT,base.IO_PATH)):
        raise ValueError("DO_NOT_REPLAY_WITHOUT_CONTROLLER_SCOPE")
    previous=json.loads(base.prior.signed_bytes(PRIOR_RECEIPT,PRIOR_SHA))
    with ThreadPoolExecutor(max_workers=1) as job:
        assert job.submit(lambda:True).result()
    base.WORKERS=WORKERS
    start=monotonic()
    payload=authenticated_read()
    result=screen(*payload,kernel,previous,identity,fixtures)
    result["runtime"]={"seconds":monotonic()-start,"worker_bound":WORKERS,
                       "peak_rss_bytes":getrusage(RUSAGE_SELF).ru_maxrss,**version}
    freeze_file(OUT,result)
    print(json.dumps({"status":result["status"],"decision":result["adjudication"],
                      "SPA_7":result["SPA_family_7"]["p_value"],
                      "verdicts":{k:v["verdict"] for k,v in result["candidates"].items()}}),flush=True)

if __name__=="__main__":
    main()
