"""ACT-132-R1 fixed forward development falsification in the signed HFQ domain."""
from __future__ import annotations

import argparse
from base64 import b64encode
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import gzip
from hashlib import sha256
import io
import json
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
import subprocess
import sys
from time import monotonic
import zlib

import numpy as np
from threadpoolctl import threadpool_limits

from research.qgqm_act131 import act131_pure_operator_dna as old


HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
CTRL, TEMP = ROOT / "controller", ROOT / "temp_cache"
LOCK = CTRL / "writer_method.json"
OUT, REPORT = ROOT / "deliverables/ACT132_SUMMARY.json.gz", ROOT / "deliverables/ACT132_REPORT.md"
SOURCE_131 = "a4b77215a942a3916d3e52ca34727da03db5e375a641547a5f9901a63e419107"
AUTHORITY = "9e92983abe3480a2903458200c51d5d7695b4b142d26aea006f188063b6aea9f"
POLICY = old.POLICY
HORIZONS, SEED, PERMS, BOOT = (2, 3, 5), 20261205, 199, 5000
PROTOTYPES = ("DNA_AMT_SHOCK_SIGN", "DNA_WICK_REJECT", "DNA_TAIL_ASYM_DISC")
ARMS = ("A", "B", "C", "D")
MAX_COMPRESSED = 9_000_000
THREADS = 12
EPS = 1.e-6
METHOD = {
    "source": "5989814c / 5eba6bb7 signed daily decoding chain with ACT131 and scoped price-only observer, no additional market input",
    "scope": "development 2020-01-02..2023-12-29; single inherited LOW_AMOUNT pool, no event sub-lanes; exchange calendar horizons 2,3,5",
    "clocks": "eval d; signal features use d close; training [d-271,d-20], stock-specific transforms locked on that historical window, label t+h<=d-20; log C[t+h]/O[t+1] requires both positive-volume reference observations; no delayed-exit or cash label in estimation",
    "strict_9col": "observable signed HFQ O/H/L/C and Volume/Amount only. No limit levels, dated ST inference or halt inference. H=L retained; observed valid price with zero V retained as price-only, trade eligibility UNKNOWN. No VWAP on mixed basis.",
    "sample": "same snapshot training transform used for t inside the window and stimulus at d; linear quantiles, median and raw MAD without multiplication; MAD <=1e-12 is unidentifiable, stock response falls back to matched prior where stimulus and controls are known. Price-only H=L is zero wick and range; missing rows price features UNKNOWN.",
    "definitions": [
        "P0-1 signed z change in log(A+1e-6) over strict abs(z)>own Q80; Huber slope after common z(log(H/L)) effect",
        "P0-2 z upper-minus-lower wick divided by H-L+1e-6; Huber slope after common log(C/O), z(log(H/L)), z(delta log amount) effects",
        "P0-3 signed strict own rCC tail below Q10 or above Q90; Huber upper-minus-lower location with sum of two variances"],
    "estimator": "one intercept and one own slope after common controls, P0-3 has two Huber locations defining one contrast and requires 8 in each tail. Raw MAD of OLS pilot residuals sets fixed delta=1.345 MAD, 1e-6 max coefficient change, 25 iterations. Rank-deficient, nonconverged or zero-scale nonexact estimates fall back to the peer prior. Exact zero-residual fits are admitted with zero noise.",
    "nw": "Huber score influence via derivative bread and true calendar NW Bartlett covariance on lag h; pairs counted by actual session difference, not by adjacent sparse events",
    "fold": "nonoverlapping exchange calendar quarters, strict first-signal cutoff. Pooled common controls and B common response estimated once on the intersection [last_eval_d-271,first_eval_d-20] of all rolling train windows in the fold, labels mature at that same cutoff. Fold training matching design from [first_eval_d-271,first_eval_d-20], D2A known at first cutoff. Rolling individual estimates, daily trained orthogonal coefficients and donor trajectories stay time-ordered.",
    "B": "independent pooled training-window Huber common response conditional on its own controls; P0-3 pooled upper-minus-lower Huber locations. It is not the mean of C residuals.",
    "eb": "one train-frozen log Amount × log close return volatility 3×3 peer group. Exclude receiver from sufficient stats. Inverse NW-variance weights with 1e-10 floor; weighted population variance minus weighted mean noise, truncated at zero. Insufficient own m takes the peer mean. No peer is UNKNOWN, never filled.",
    "orthogonal": "rolling stock training EB vectors regressed cross-section on as-of frozen D2A, log Amount and vol with unpenalized intercept. C uses own pure residual. Immutable group donors lacking complete d parameter make the group unknown for all four arms before any rank.",
    "identity": "exact seed 20261205 nonconditioned uniform full permutation within each pre-trained group, fixed points allowed; one fixed map each fold and draw shared by nine, preserving whole donor parameter trajectories. D receiver stimulus/baseline/eligibility unchanged. Compare true C-A against D-A on same support, ties in tail, report nine-wide Holm.",
    "score": "all arms share eligible stocks and stable descending ranks; A=zD2A; B,C,D add 0.5 cross-sectional z of response times receiver stimulus. D representative for full sleeve ledger is draw index 0, all 199 report support and performance as null.",
    "execution": "fixed five ranked intentions, no reserve refill. Empirical positive-volume fully observed opening/close proxy, no theoretical bands. UNKNOWN entry reserves cash, included at zero for account only; missing exit holds sleeve to first positive-volume close, observed marks retained if available and stale separately flagged; no fabricated exit or outside-calendar label.",
    "inference": "nine 40bp C-A contrasts, fixed TOP 5 denominator, UNKNOWN exits retained in full series with support mask. Shared quarter draws B=5000 for BH/BY/Hansen SPA/max-T. C-B paired separately; complete 10 equal sleeves for A/B/C/D representative.",
    "stress": "fees inherited (.001,.003) and (.001,.005), remove three highest positive C contributors by stock or prespecified 5-exchange-session bucket without refill; H=L removes selected trigger/entry or scheduled close geometry-flagged intentions from all arms under identical day/stock exposure; report 2023 four quarters.",
    "promotion": "all five SOP gates, including absolute positive C-A and joint SPA-adjusted p<.05, C-B>0, raw identity and Holm both <.05, every stress C-A and C-B strictly positive, at least 3/4 positive calendar years. Research-only.",
    "workers": THREADS, "seed": SEED, "draws": BOOT, "permutations": PERMS,
    "FIT_THIS_ROUND": 0, "fit_policy": "statistical regressions, means, and rolling parameter estimates counted separately from fitted selectors, learned ranking weights, V1.2 and deployment",
}

# The native kernel receives only admitted numeric matrices. It has no filesystem or network I/O.
NATIVE = r"""
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <limits>
#include <thread>
#include <vector>

constexpr double INFLOOR=1e-12;
constexpr double NA=std::numeric_limits<double>::quiet_NaN();
constexpr int W=252, MAXP=5;
using Row=std::array<double, MAXP>;
using Gram=std::array<Row,MAXP>;
struct Datum { int date; Row x; double y; };
struct Fit { Row beta{}; double variance=NA; bool valid=false; int iterations=0; };

double percentile(std::vector<double> x, double q) {
    if (x.empty()) return NA;
    const double index=q*(x.size()-1);
    size_t lo=static_cast<size_t>(index), hi=static_cast<size_t>(std::ceil(index));
    std::nth_element(x.begin(),x.begin()+lo,x.end());
    double left=x[lo];
    if (lo==hi) return left;
    std::nth_element(x.begin()+lo+1,x.begin()+hi,x.end());
    return left+(index-lo)*(x[hi]-left);
}
struct Scale {double mid=NA, mad=NA, low=NA, high=NA;};
Scale summarize(const double *x, int l, int r, bool quant, bool shock) {
    std::vector<double> v; v.reserve(r-l+1);
    for (int t=l;t<=r;++t) if (std::isfinite(x[t])) v.push_back(x[t]);
    if (v.size()<8) return {};
    if (quant) return {NA,NA,percentile(v,.10),percentile(v,.90)};
    double median=percentile(v,.5);
    for (auto &a:v) a=std::abs(a-median);
    double mad=percentile(v,.5);
    return {median,mad,NA,shock?percentile(v,.8):NA};
}
double z(double x,const Scale &s) {
    return s.mad>INFLOOR ? (x-s.mid)/s.mad : (std::isfinite(x)&&std::abs(x-s.mid)<=INFLOOR?0.:NA);
}
double shock(double x,const Scale &s) {
    double score=z(x,s);
    if (!std::isfinite(score)||!std::isfinite(s.high)) return NA;
    return std::abs(x-s.mid)>s.high ? score : 0.;
}
double tail(double x,const Scale &s) {
    if (!std::isfinite(x)||!std::isfinite(s.high)) return NA;
    return x>s.high ? 1. : x<s.low ? -1. : 0.;
}
bool solve(Gram a,Row b,int p,Row &r) {
    double norm=0;
    for (int j=0;j<p;++j) norm=std::max(norm,std::abs(a[j][j]));
    if (!(norm>0)) return false;
    for (int j=0;j<p;++j) {
        int at=j;
        for (int i=j+1;i<p;++i) if (std::abs(a[i][j])>std::abs(a[at][j])) at=i;
        if (std::abs(a[at][j])<=1e-13*norm) return false;
        std::swap(a[at],a[j]); std::swap(b[at],b[j]);
        const double diag=a[j][j];
        for (int k=j;k<p;++k) a[j][k]/=diag;
        b[j]/=diag;
        for (int i=0;i<p;++i) if (i!=j) {
            const double q=a[i][j];
            for (int k=j;k<p;++k) a[i][k]-=q*a[j][k];
            b[i]-=q*b[j];
        }
    }
    r=b; return true;
}
double dot(const Row &a,const Row &b,int p) {
    double v=0;
    for (int i=0;i<p;++i) v+=a[i]*b[i];
    return v;
}
bool normal(const std::vector<Datum>&d,int p,const Row&beta,double delta,Row&r) {
    Gram xx{}; Row xy{};
    for (const auto &row:d) {
        double error=std::abs(row.y-dot(row.x,beta,p));
        const double weight=error>delta ? delta/error : 1.;
        for (int i=0;i<p;++i) {
            double a=weight*row.x[i];
            xy[i]+=a*row.y;
            for (int j=0;j<=i;++j) xx[i][j]+=a*row.x[j];
        }
    }
    for (int i=0;i<p;++i) for (int j=0;j<i;++j) xx[j][i]=xx[i][j];
    return solve(xx,xy,p,r);
}
Fit huber(const std::vector<Datum>&d,int width,int lag,int coordinate) {
    Fit out;
    if (d.size()<8) return out;
    auto &beta=out.beta;
    if (width==1) {
        std::vector<double> y;
        for (const auto &r:d) y.push_back(r.y);
        beta[0]=percentile(y,.5);
    } else if (!normal(d,width,Row{},std::numeric_limits<double>::infinity(),beta)) return out;
    std::vector<double> residual; residual.reserve(d.size());
    for (const auto &r:d) residual.push_back(r.y-dot(r.x,beta,width));
    double center=percentile(residual,.5), worst=0.;
    for (auto &r:residual) { worst=std::max(worst,std::abs(r)); r=std::abs(r-center); }
    const double delta=1.345*percentile(residual,.5);
    if (delta<=INFLOOR) {
        if (worst<=1e-10) {out.valid=true;out.variance=0.;}
        return out;
    }
    for (int step=1;step<=25;++step) {
        Row candidate{};
        if (!normal(d,width,beta,delta,candidate)) return out;
        double err=0.;
        for (int j=0;j<width;++j) err=std::max(err,std::abs(beta[j]-candidate[j]));
        beta=candidate; out.iterations=step;
        if (err<=1e-6) {out.valid=true;break;}
    }
    if (!out.valid || lag==0) return out;
    Gram bread{};
    for (const auto &r:d) {
        double e=r.y-dot(r.x,beta,width);
        if (std::abs(e)>delta) continue;
        for (int i=0;i<width;++i) for(int j=0;j<width;++j) bread[i][j]+=r.x[i]*r.x[j];
    }
    Row identity{}, direction{}; identity[coordinate]=1.;
    if (!solve(bread,identity,width,direction)) {out.valid=false;return out;}
    std::vector<double> influence; influence.reserve(d.size());
    double variance=0;
    for (size_t i=0;i<d.size();++i) {
        double error=d[i].y-dot(d[i].x,beta,width);
        double value=dot(direction,d[i].x,width)*std::clamp(error,-delta,delta);
        influence.push_back(value);
        variance+=value*value;
        for (size_t j=i;j>0;) {
            --j;
            int distance=d[i].date-d[j].date;
            if (distance>lag) break;
            variance+=2.*value*influence[j]*(1.-double(distance)/(lag+1));
        }
    }
    out.variance=std::max(variance,0.);
    return out;
}

struct Prepared {
    std::array<std::vector<Datum>,4> data;
    double shock_now, wick_now, tail_now;
};
struct Window {Scale amount, wick, range, tail;};
Window window(const double *x,int T,int l,int r) {
    return {summarize(x,l,r,false,true),summarize(x+T,l,r,false,false),
            summarize(x+2*T,l,r,false,false),summarize(x+4*T,l,r,true,false)};
}
Prepared rows(const double *x,int T,int l,int d,const double *Y,int stop,const Window &w) {
    const double *a=x,*wick=x+T,*range=x+2*T,*oc=x+3*T,*cc=x+4*T;
    const auto &[sa,sw,sr,st]=w;
    Prepared out{{},shock(a[d],sa),z(wick[d],sw),tail(cc[d],st)};
    for(auto &v:out.data) v.reserve(W);
    for(int t=l;t<=stop;++t) {
        if(!std::isfinite(Y[t])) continue;
        double shock_t=shock(a[t],sa), range_t=z(range[t],sr);
        double wick_t=z(wick[t],sw), amt_t=z(a[t],sa), tail_t=tail(cc[t],st);
        if(std::isfinite(shock_t)&&shock_t!=0&&std::isfinite(range_t))
            out.data[0].push_back({t,{1.,shock_t,range_t,0.,0.},Y[t]});
        if(std::isfinite(wick_t)&&std::isfinite(oc[t])&&std::isfinite(range_t)&&std::isfinite(amt_t))
            out.data[1].push_back({t,{1.,wick_t,oc[t],range_t,amt_t},Y[t]});
        if(std::isfinite(tail_t)&&tail_t!=0)
            out.data[tail_t>0?2:3].push_back({t,{1.,0.,0.,0.,0.},Y[t]});
    }
    return out;
}

constexpr std::array<int,3> HOR{2,3,5};
// One pooled common estimate per fold/horizon, leaving each stock only its own slope and intercept.
extern "C" void fit_common(const double *x,const double *y,int N,int T,int l,int r,int hindex,
                           double *out,int *calls,int *sizes) {
    int h=HOR[hindex];
    std::array<std::vector<Datum>,4> all;
    for(int j=0;j<N;++j) {
        const double *stock=x+j*5*T;
        auto w=window(stock,T,l,r);
        auto data=rows(stock,T,l,r,y+(hindex*N+j)*T,r-h,w);
        for(int k=0;k<4;++k) all[k].insert(all[k].end(),data.data[k].begin(),data.data[k].end());
    }
    for(int k=0;k<4;++k) {
        sizes[k]=int(all[k].size());
        auto ans=huber(all[k],k==0?3:k==1?5:1,0,0);
        calls[k]=int(all[k].size()>=8);
        for(int j=0;j<MAXP;++j) out[k*MAXP+j]=ans.valid?ans.beta[j]:NA;
    }
}
extern "C" void fit_own(const double *x,const double *y,const int *fold_for,const double *common,
                        int N,int T,int first,int D,int nthread,double *out,double *var,double *stim,
                        uint16_t *samples,int64_t *counters) {
    std::atomic<int> next{0}, completed{0};
    std::vector<std::thread> threads;
    for(int thread=0;thread<nthread;++thread) threads.emplace_back([&,thread]{
        int64_t attempted[3]{}, valid[3]{};
        for (;;) {
            int j=next.fetch_add(1);
            if(j>=N) break;
            const double *a=x+j*5*T;
            for(int v=0;v<D;++v) {
                int d=first+v, l=d-271, r=d-20;
                if(l<0) continue;
                const auto w=window(a,T,l,r);
                const double *cm=common+fold_for[v]*3*4*MAXP;
                for(int hi=0;hi<3;++hi) {
                    int h=HOR[hi];
                    auto p=rows(a,T,l,d,y+(hi*N+j)*T,r-h,w);
                    const double *gam=cm+hi*4*MAXP;
                    std::array<Fit,4> result;
                    for(int k=0;k<4;++k) {
                        auto &data=p.data[k];
                        if(k<2&&!std::isfinite(gam[k*MAXP])) continue;
                        for(auto &z:data) {
                            if(k==0) z.y-=gam[2]*z.x[2];
                            if(k==1) z.y-=gam[7]*z.x[2]+gam[8]*z.x[3]+gam[9]*z.x[4];
                        }
                        int bucket=std::min(k,2);
                        if(data.size()>=8) ++attempted[bucket];
                        result[k]=huber(data,k<2?2:1,h,k<2?1:0);
                        if(result[k].valid) ++valid[bucket];
                    }
                    for(int k=0;k<3;++k) {
                        size_t i=((k*3+hi)*D+v)*N+j;
                        stim[i]=k==0?p.shock_now:k==1?p.wick_now:p.tail_now;
                        samples[i]=uint16_t(k<2?p.data[k].size():std::min(p.data[2].size(),p.data[3].size()));
                        if(k<2&&result[k].valid) {
                            out[i]=result[k].beta[1]; var[i]=result[k].variance;
                        }
                        if(k==2&&result[2].valid&&result[3].valid) {
                            out[i]=result[2].beta[0]-result[3].beta[0];
                            var[i]=result[2].variance+result[3].variance;
                        }
                    }
                }
            }
            const int done=++completed;
            if(done%500==0||done==N) {
                std::printf("ACT132_NATIVE_STOCKS=%d/%d\n",done,N);
                std::fflush(stdout);
            }
        }
        for(int k=0;k<3;++k) {counters[thread*6+k]=attempted[k];counters[thread*6+3+k]=valid[k];}
    });
    for(auto &t:threads)t.join();
}
extern "C" int test_huber(const double *data,const int *dates,int n,int p,int h,double *out) {
    std::vector<Datum> rows;
    for(int i=0;i<n;++i) {
        Datum r{dates[i],{},data[i*(p+1)+p]};
        for(int j=0;j<p;++j)r.x[j]=data[i*(p+1)+j];
        rows.push_back(r);
    }
    auto f=huber(rows,p,h,p-1);
    for(int i=0;i<p;++i)out[i]=f.beta[i];
    out[p]=f.variance;
    return f.valid?f.iterations+1:0;
}
"""


def require(test, reason):
    if not test:
        raise ValueError(reason)


def outputs_hash(p):
    return {"file": p.name, "bytes": p.stat().st_size, "sha256": sha256(p.read_bytes()).hexdigest()}


def native():
    raw = NATIVE.encode("utf-8")
    stem = "act132_huber_nw_" + sha256(raw).hexdigest()[:12]
    src, lib = TEMP / (stem+".cc"), TEMP / (stem+".dylib")
    if src.exists():
        require(src.read_bytes() == raw, "NATIVE_METHOD_DRIFT")
    else:
        with src.open("xb") as fp:
            fp.write(raw)
    args = ("/usr/bin/clang++", "-std=c++17", "-O3", "-dynamiclib", "-pthread", str(src), "-o", str(lib))
    process = subprocess.run(args, capture_output=True, text=True, check=True)
    if process.stderr:
        print(process.stderr, file=sys.stderr)
    handle = ctypes.CDLL(str(lib))
    d = np.ctypeslib.ndpointer(dtype=np.float64, flags="C_CONTIGUOUS")
    i = np.ctypeslib.ndpointer(dtype=np.int32, flags="C_CONTIGUOUS")
    u = np.ctypeslib.ndpointer(dtype=np.uint16, flags="C_CONTIGUOUS")
    q = np.ctypeslib.ndpointer(dtype=np.int64, flags="C_CONTIGUOUS")
    scalar = ctypes.c_int
    handle.fit_common.argtypes = (d,d,scalar,scalar,scalar,scalar,scalar,d,i,i)
    handle.fit_common.restype = None
    handle.fit_own.argtypes = (d,d,i,d,scalar,scalar,scalar,scalar,scalar,d,d,d,u,q)
    handle.fit_own.restype = None
    handle.test_huber.argtypes = (d,i,scalar,scalar,scalar,d)
    handle.test_huber.restype = scalar
    return handle, {"native_source_sha256": sha256(raw).hexdigest(), "native_library_sha256": sha256(lib.read_bytes()).hexdigest(),
                    "compile_argv": list(args), "bounded_threads_cap": THREADS}


class ObservedCapture(old.LimitCapture):
    """Retain valid price-only observations already admitted by the signed reader."""

    def __init__(self, dates, ids):
        super().__init__(dates, ids)
        self.price_only = np.full((4, len(dates), len(ids)), np.nan)
        self.price_only_amount = np.full((len(dates), len(ids)), np.nan)
        self.zero_volume_source = 0
        self.price_only_pending = None

    @contextmanager
    def bound(self):
        local = old.base.prior.local_daily
        got, transform = local._rehab_state, local.hfq_affine

        def record(code, sources, roots, ledger):
            out = got(code, sources, roots, ledger)
            if self.pending and out[0] is not None:
                positions = np.fromiter(self.pending, dtype=int, count=len(self.pending))
                cents, amount, volume = np.split(np.asarray(tuple(self.pending.values()), float), [4,5], axis=1)
                zero = volume[:,0] == 0
                self.zero_volume_source += int(zero.sum())
                valid = zero & (cents[:,2] > 0) & (cents[:,2] <= np.minimum(cents[:,0],cents[:,3]))
                valid &= np.maximum(cents[:,0],cents[:,3]) <= cents[:,1]
                self.price_only_pending = positions[valid], self.col, cents[valid], amount[valid,0]
            return out

        def affine(calendar, events):
            affine_map = transform(calendar, events)
            if self.price_only_pending is not None:
                pos, col, prices, amount = self.price_only_pending
                self.price_only_pending = None
                require((pos<len(calendar)).all(), "PRICE_ONLY_DATE_OUT_OF_DOMAIN")
                slope, offset = np.asarray(affine_map)[pos].T
                prices = prices * slope[:,None]/100. + offset[:,None]
                ok = np.isfinite(prices).all(axis=1) & (prices>0.).all(axis=1)
                self.price_only[:,pos[ok],col] = prices[ok].T
                observed_amount = np.isfinite(amount) & (amount>=0)
                take = ok & observed_amount
                self.price_only_amount[pos[take],col] = amount[take]/1000.
            return affine_map

        local._rehab_state, local.hfq_affine = record, affine
        try:
            with super().bound():
                yield
        finally:
            local._rehab_state, local.hfq_affine = got, transform


def signed_reader():
    require(sha256(Path(old.__file__).read_bytes()).hexdigest() == SOURCE_131, "ACT131_READER_DRIFT")
    asset = old.base.prior.AUTHORITY.read_bytes()
    require(sha256(asset).hexdigest() == AUTHORITY, "AUTHORITY_DRIFT")
    old.ROOT, old.CONTROL = ROOT, CTRL
    old.METHOD_FILE, old.SUMMARY, old.REPORT = LOCK, OUT, REPORT
    capture = old.LimitCapture
    old.LimitCapture = ObservedCapture
    try:
        return old.bind_signed_read()
    finally:
        old.LimitCapture = capture


@dataclass(frozen=True)
class Observation:
    opening: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    amount: np.ndarray
    price_only: np.ndarray
    geometry_flat: np.ndarray
    stock_hfq_trades: np.ndarray


def observed(tape, capture):
    valid = tape.state == old.base.prior.TRADE
    zero_price = np.isfinite(capture.price_only[3])
    require(not (valid & zero_price).any() and capture.price_only_pending is None, "SIGNED_OBS_TOPOLOGY")
    o, h, l, c = (np.where(valid,x,z) for x,z in zip((tape.opening,tape.high,tape.low,tape.close),capture.price_only,strict=True))
    a = np.where(valid,tape.amount,capture.price_only_amount)
    return Observation(o,h,l,c,a,zero_price,np.isfinite(h)&(h==l),valid)


def make_market(obs, opening):
    entry_verified = obs.stock_hfq_trades & np.isfinite(opening) & (opening>0.)
    entry = np.where(entry_verified,old.OPEN_OK,old.OPEN_AMBIGUOUS).astype(np.uint8)
    exits = np.where(obs.stock_hfq_trades,old.EXIT_OK,
                     np.where(obs.price_only,old.EXIT_AMBIGUOUS,old.EXIT_UNKNOWN)).astype(np.uint8)
    nexit = np.full(entry.shape,-1,np.int16)
    previous_mark = np.full(entry.shape[1],np.nan)
    marks = np.full(entry.shape,np.nan)
    for t in range(len(entry)):
        previous_mark = np.where(np.isfinite(obs.close[t]),obs.close[t],previous_mark)
        marks[t] = previous_mark
    later = np.full(entry.shape[1],-1,np.int16)
    for t in range(len(entry)-1,-1,-1):
        later = np.where(exits[t]==old.EXIT_OK,t,later)
        nexit[t] = later
    return old.Market(opening,obs.close,marks,entry,exits,nexit)


def zero_cash_execution(ranks, absolute, horizon, market, fee):
    ex = old.execution(ranks,absolute,horizon,market,fee)
    # This is a cash-accounting value, never a known market eligibility or reference return.
    np.copyto(ex.labels,0.,where=ex.state==old.ENTRY_AMBIGUOUS)
    return ex


def derived(obs, market):
    with np.errstate(invalid="ignore",divide="ignore"):
        log_a = np.log(obs.amount+EPS)
        amount_change = log_a-old.base.lag(log_a)
        range_log = np.log(obs.high/obs.low)
        r_open_close = np.log(obs.close/obs.opening)
        wick = ((obs.high-np.maximum(obs.opening,obs.close))-(np.minimum(obs.opening,obs.close)-obs.low))
        wick /= obs.high-obs.low+EPS
        r_close_close = np.log(obs.close/old.base.lag(obs.close))
    x = np.ascontiguousarray(np.stack((amount_change,wick,range_log,r_open_close,r_close_close),axis=1).transpose(2,1,0))
    nd, ns = obs.close.shape
    y = np.full((3,ns,nd),np.nan)
    for k,h in enumerate(HORIZONS):
        open_ok = (market.entry_state[1:nd-h+1]==old.OPEN_OK)
        close_ok = market.exit_state[h:]==old.EXIT_OK
        good = open_ok & close_ok
        with np.errstate(invalid="ignore",divide="ignore"):
            r = np.log(obs.close[h:]/market.opening[1:nd-h+1])
        y[k,:,:nd-h] = np.where(good,r,np.nan).T
    require(x.shape==(ns,5,nd) and not np.isinf(y).any(),"UNSAFE_REFERENCE_PRICE")
    return x,y,log_a,r_close_close


@dataclass(frozen=True)
class FoldGrid:
    index: np.ndarray
    group: np.ndarray
    design: np.ndarray
    donors: np.ndarray
    common: np.ndarray
    record: list


def fold_design(begin, stop, log_amount, returns, d2_cutoff):
    require(begin>=0 and stop>=begin,"FORWARD_FIRST_FOLD_WINDOW_MISSING")
    av, cc = log_amount[begin:stop+1], returns[begin:stop+1]
    a, c = old.base.finite_mean(av,axis=0), old.base.finite_mean(cc,axis=0)
    sig = np.sqrt(np.maximum(old.base.finite_mean(cc**2,axis=0)-c**2,0.))
    support = np.isfinite(d2_cutoff)&np.isfinite(a)&np.isfinite(sig)&(sig>0.)
    support &= (np.isfinite(av).sum(axis=0)>=8)&(np.isfinite(cc).sum(axis=0)>=8)
    ga, gv = old.terciles(a,support), old.terciles(sig,support)
    groups = np.where(support,(ga-1)*3+gv-1,-1).astype(np.int8)
    Z = np.column_stack((np.ones(len(a)),d2_cutoff,a,sig))
    covars = Z[support,1:]
    require(len(covars)>=9,"TRAINING_MATCHING_SUPPORT_TOO_LOW")
    mu, sd = np.mean(covars,axis=0), np.std(covars,axis=0)
    require((sd>0).all(),"TRAINING_MATCHING_RANK_DEGENERATE")
    Z[:,1:] = (Z[:,1:]-mu)/sd
    return groups,Z


def complete_group_permutations(groups,rng):
    ns = len(groups)
    maps = np.broadcast_to(np.arange(ns,dtype=np.int16),(PERMS,ns)).copy()
    for group in range(9):
        cohort = np.flatnonzero(groups==group)
        for n in range(PERMS):
            maps[n,cohort] = rng.permutation(cohort)
    return maps


def folds(kernel,x,y,prices_ret,dates,first,d2_train):
    ns, _, nt = x.shape
    q = old.calendar_codes(dates)
    names, index = np.unique(q,return_inverse=True)
    index = np.ascontiguousarray(index,dtype=np.int32)
    common = np.full((len(names),3,4,5),np.nan)
    group, design, donors, records = [],[],[],[]
    rng = np.random.default_rng(SEED)
    for i, name in enumerate(names):
        rows = np.flatnonzero(index==i)
        initial, final = first+rows[0], first+rows[-1]
        r = initial-20
        l = final-271
        groups,Z = fold_design(initial-271,r,*prices_ret,d2_train[rows[0]])
        matches = complete_group_permutations(groups,rng)
        require(np.all(groups[matches]==groups[None,:]),"DONOR_CROSS_GROUP")
        group.append(groups);design.append(Z);donors.append(matches)
        counts = []
        for hi in range(3):
            trials = np.zeros(4,np.int32)
            sample_sizes = np.zeros(4,np.int32)
            kernel.fit_common(x,y,ns,nt,l,r,hi,common[i,hi],trials,sample_sizes)
            require(np.isfinite(common[i,hi]).all(),"POOLED_COMMON_TRAIN_FIT_UNAVAILABLE")
            counts.append({"horizon":HORIZONS[hi],"calls":trials.tolist(),"training_rows":sample_sizes.tolist()})
        records.append({"fold":str(name),"first_signal_index":int(initial),"last_signal_index":int(final),
            "common_training_first_index":int(l),"matching_training_first_index":int(initial-271),
            "latest_train_label_index":int(r),"group_sizes":[int((groups==g).sum()) for g in range(9)],
            "matches_sha256":sha256(matches.astype("<i2",copy=False).tobytes()).hexdigest(),
            "distinct_permutations":len({bytes(j) for j in matches}),
            "fixed_point_count":int((matches==np.arange(ns)).sum()),"common_estimates":counts})
        print(f"ACT132_POOLED_FORWARD_FOLD={name}",flush=True)
    return FoldGrid(index,np.stack(group),np.stack(design),np.stack(donors),common,records)


def hetero(estimate,noise,groups,design):
    theta = np.full(len(groups),np.nan)
    use = np.isfinite(estimate)&np.isfinite(noise)&(noise>=0)
    for g in range(9):
        i = np.flatnonzero(groups==g)
        good = use[i]
        if good.sum()<2:
            continue
        v, s = np.where(good,estimate[i],0.),np.where(good,noise[i],0.)
        w = np.where(good,1./np.maximum(s,1.e-10),0.)
        sw, sw2 = w.sum()-w, (w*s).sum()-w*s
        mu_g = np.divide((w*v).sum()-w*v,sw,out=np.full(len(i),np.nan),where=sw>0.)
        e2 = np.divide((w*v*v).sum()-w*v*v,sw,out=np.full(len(i),np.nan),where=sw>0.)
        noise_g = np.divide(sw2,sw,out=np.full(len(i),np.nan),where=sw>0.)
        tau2 = np.maximum(e2-mu_g**2-noise_g,0.)
        weight = np.divide(tau2,tau2+s,out=np.zeros(len(i)),where=good&(tau2+s>0))
        theta[i] = mu_g+weight*(v-mu_g)
    good = np.isfinite(theta)
    residual = np.full(len(groups),np.nan)
    coeff = None
    if good.sum()>=5:
        beta,_,rank,_ = np.linalg.lstsq(design[good],theta[good],rcond=None)
        if rank==design.shape[1]:
            residual[good]=theta[good]-design[good]@beta
            coeff=beta
    return residual, coeff, int(np.count_nonzero(good & ~use))


def cs(x):
    median = np.median(x,axis=-1,keepdims=True)
    mad = np.median(np.abs(x-median),axis=-1,keepdims=True)
    clip = np.clip(x,median-3*mad,median+3*mad)
    spread = clip.std(axis=-1,keepdims=True)
    return np.divide(clip-clip.mean(axis=-1,keepdims=True),spread,out=np.zeros_like(x),where=spread>0.)


def first_five(values, stocks):
    n = min(5,len(stocks))
    if n==len(stocks):
        return stocks[np.argsort(-values,axis=-1,kind="stable")]
    flat = values.reshape(-1,len(stocks))
    pick = np.argpartition(-flat,n-1,axis=1)[:,:n]
    val = np.take_along_axis(flat,pick,axis=1)
    threshold = val.min(axis=1)
    tied = (flat>=threshold[:,None]).sum(axis=1)>n
    pick.sort(axis=1)
    val = np.take_along_axis(flat,pick,axis=1)
    pick = np.take_along_axis(pick,np.argsort(-val,axis=1,kind="stable"),axis=1)
    if tied.any():
        pick[tied] = np.argsort(-flat[tied],axis=1,kind="stable")[:,:n]
    return stocks[pick].reshape(values.shape[:-1]+(n,))


def ranking(k,hi,theta,variance,stim,fold,base,low):
    nt,ns = base.shape
    plan = np.full((3+PERMS,nt,5),-1,np.int16)
    opportunity = np.zeros(nt,bool)
    common_value = np.zeros(nt)
    support = np.zeros(nt,np.int32)
    fit_ok = peer_only = group_unavailable = 0
    coeff = []
    for d,f in enumerate(fold.index):
        groups, design, donors = fold.group[f], fold.design[f], fold.donors[f]
        dna, beta, borrowed = hetero(theta[d],variance[d],groups,design)
        if beta is not None:
            fit_ok+=1
        coeff.append(beta.tolist() if beta is not None else None)
        peer_only+=borrowed
        usable = np.isfinite(dna)
        for g in range(9):
            j = groups==g
            if not usable[j].all():
                group_unavailable+=int((low[d]&j).sum())
                usable[j] = False
        phi = stim[d]
        keep = np.flatnonzero(low[d]&usable&np.isfinite(phi)&np.isfinite(base[d]))
        support[d] = len(keep)
        beta_common = (fold.common[f,hi,k,1] if k<2 else
                       fold.common[f,hi,2,0]-fold.common[f,hi,3,0])
        common_value[d] = beta_common
        if not len(keep):
            continue
        opportunity[d] = True
        a = cs(base[d,keep])
        combined = ((beta_common*phi[keep]), (dna[keep]*phi[keep]))
        true_scores = np.stack((a,*(a+.5*cs(x) for x in combined)))
        null = dna[donors[:,keep]]*phi[keep]
        require(np.isfinite(null).all(),"PERMUTATION_DONOR_SUPPORT_DRIFT")
        n = min(5,len(keep))
        plan[:3,d,:n] = first_five(true_scores,keep)
        plan[3:,d,:n] = first_five(a+.5*cs(null),keep)
    return plan,opportunity,{"stocks_each_day":support.tolist(),"common_response_by_signal_day":common_value.tolist(),
         "orthogonal_coefficients_by_signal_day":coeff,"orthogonal_regressions":fit_ok,
         "closed_form_peer_only_stock_days":peer_only,"group_unavailable_low_amount_stock_days":group_unavailable}


def parts(ex):
    return [old.Execution(ex.labels[i],ex.state[i],ex.entry[i],ex.due[i],ex.actual[i],ex.open_reason[i]) for i in range(4)]


def four_books(plans, exes, absolute, market, fee):
    return [old.simulate(p,x,absolute,market,fee) for p,x in zip(plans,exes,strict=True)]


def paired(a,c,opportunity):
    return old.contrast(a,c,opportunity)[0]


def nullable(x):
    return list(map(old.base.scalar,x))


def avg(x):
    x = np.asarray(x)
    return old.mean_or_none(x[np.isfinite(x)])


def effect(plans, opportunity, absolute, h, market, fee):
    exes = parts(zero_cash_execution(plans,absolute,h,market,fee))
    accounts = four_books(plans,exes,absolute,market,fee)
    return {"C_minus_A":avg(paired(exes[0],exes[2],opportunity)), "C_minus_B":avg(paired(exes[1],exes[2],opportunity)),
            "paired_support_A_and_C":int(np.isfinite(paired(exes[0],exes[2],opportunity)).sum()),
            "paired_support_B_and_C":int(np.isfinite(paired(exes[1],exes[2],opportunity)).sum()),
            "marked_account_C_minus_A":float(accounts[2].nav[-1]-accounts[0].nav[-1]),
            "marked_account_C_minus_B":float(accounts[2].nav[-1]-accounts[1].nav[-1])}


def robustness(plans, exes, opportunity, obs, absolute, h, market):
    c = plans[2]
    scores = np.where(np.isfinite(exes[2].labels),exes[2].labels,0.)
    buckets = np.broadcast_to((np.arange(len(absolute))//5)[:,None],c.shape)
    top_stocks = old.top_positive(c,scores)
    top_clusters = old.top_positive(np.where(c>=0,buckets,-1),scores)
    reduced_stocks = np.where(np.isin(plans,[s for s,_ in top_stocks]),-1,plans)
    reduced_clusters = np.where(np.isin(buckets,[z for z,_ in top_clusters])[None],-1,plans)
    safe = np.maximum(plans,0)
    excess = len(obs.close)-1
    flag = np.zeros(plans.shape,bool)
    for t in (absolute,absolute+1,absolute+h):
        flag |= (t[None,:,None]<=excess)&obs.geometry_flat[np.minimum(t,excess)[None,:,None],safe]
    reduced_geometry = np.where(flag,-1,plans)
    f = lambda p,cost:effect(p,opportunity,absolute,h,market,cost)
    return {"60bp":f(plans,60),"top3_stocks":{"removed":top_stocks,**f(reduced_stocks,40)},
            "top3_event_clusters":{"removed":top_clusters,**f(reduced_clusters,40)},
            "H_equal_L":{
                "removed_selected_legs_by_arm":((plans>=0)&flag).sum(axis=(1,2)).tolist(),
                "rule":"retrospective frozen intention sensitivity with no rerank/refill",**f(reduced_geometry,40)}}


def all_null_account(plans, ex, absolute, market):
    """Exact sleeve clock for all D draws, batched only across unrelated accounts."""
    n = len(plans)
    cash = np.full((n,10),.1)
    held = np.full((n,10),-1,np.int16)
    due_sale = np.full((n,10),-1,np.int16)
    share, mark = np.zeros((n,10)),np.zeros((n,10))
    equity = np.empty((n,len(absolute)))
    row = np.arange(n)[:,None]
    buys,sells = np.zeros(n,np.int32),np.zeros(n,np.int32)
    profits = np.zeros(n)
    wins = np.zeros(n,np.int32)
    basis = np.zeros((n,10))
    fee_buy,fee_sell = old.FEES[40]
    for i,t in enumerate(absolute):
        if i>0:
            free = held<0
            allocation = np.cumsum(free,axis=1)-1
            j = np.clip(allocation,0,4)
            proposed = plans[row,i-1,j]
            fill = free&(allocation<5)&(proposed>=0)&(ex.entry[row,i-1,j]==t)
            a,b = np.nonzero(fill)
            sec = proposed[fill]
            share[fill] = cash[fill]/(market.opening[t,sec]*(1+fee_buy))
            basis[fill] = cash[fill]
            cash[fill] = 0.
            mark[fill] = market.opening[t,sec]
            due_sale[fill] = ex.actual[a,i-1,j[a,b]]
            held[fill] = sec
            buys += fill.sum(axis=1).astype(np.int32)
        in_market = held>=0
        safe = np.maximum(0,held)
        verified = in_market&(market.exit_state[t,safe]!=old.EXIT_UNKNOWN)
        mark[verified] = market.close[t,safe[verified]]
        sale = in_market&(due_sale==t)
        proceeds = share[sale]*mark[sale]*(1-fee_sell)
        pos = np.nonzero(sale)[0]
        r = proceeds/basis[sale]-1.
        np.add.at(profits,pos,r)
        np.add.at(wins,pos,(r>0).astype(np.int32))
        sells+=sale.sum(axis=1).astype(np.int32)
        cash[sale] = proceeds
        share[sale] = 0.
        held[sale] = -1
        equity[:,i]=(cash+share*mark).sum(axis=1)
    require(np.array_equal(buys-sells,(held>=0).sum(axis=1)),"D_ACCOUNT_LIABILITY_DRIFT")
    nav = np.concatenate((np.ones((n,1)),equity),axis=1)
    daily = nav[:,1:]/nav[:,:-1]-1.
    dd=(nav/np.maximum.accumulate(nav,axis=1)-1.).min(axis=1)
    sigma=daily.std(axis=1,ddof=1)
    sharpe=np.divide(daily.mean(axis=1)*np.sqrt(252),sigma,out=np.full(n,np.nan),where=sigma>0.)
    avg_gain=np.divide(profits,sells,out=np.full(n,np.nan),where=sells>0)
    win_rate=np.divide(wins,sells,out=np.full(n,np.nan),where=sells>0)
    result={"marked_ending_NAV":nav[:,-1].tolist(),"marked_CAGR_252":(nav[:,-1]**(252/len(absolute))-1.).tolist(),
            "marked_MaxDD":dd.tolist(),"marked_Sharpe_252_rf0":nullable(sharpe),
            "filled_entries":buys.tolist(),"closed_trades":sells.tolist(),
            "closed_trade_mean_net":nullable(avg_gain),"closed_trade_win_rate":nullable(win_rate),
            "year_end_unresolved":(buys-sells).tolist()}
    return equity[0], result


def identity_null(ex, exposure):
    v = old.cohort_vector(ex)
    use = exposure&np.isfinite(v).all(axis=0)
    if not use.any():
        return {"b":None,"p_ID":None,"joint_known_n":0,"daily_effective_support":use.tolist()}
    ref=v[0,use]
    observed=float((v[2,use]-ref).mean())
    null=(v[3:,use]-ref).mean(axis=1)
    b=int((null>=observed).sum())
    return {"b":b,"p_ID":(1+b)/200,"T_C_minus_A":observed,"T_D_minus_A":null.tolist(),
            "C_minus_mean_D":observed-float(null.mean()),"joint_known_n":int(use.sum()),
            "daily_effective_support":use.tolist(),"strict_boundary_b_le_8":b<=8}


def risk_record(qdates, exes, accounts, diff_a, diff_b, first):
    quarters = old.calendar_codes(qdates)
    out = {}
    for n in range(1,5):
        key=f"2023Q{n}"
        q=quarters==key
        order=np.flatnonzero(q & np.isfinite(diff_a))
        order=order[np.argsort(diff_a[order],kind="stable")]
        def tails(x):
            return {"dates":qdates[x].tolist(),"C_minus_A":diff_a[x].tolist(),
                    "total_contribution":float(diff_a[x].sum())}
        out[key]={"C_minus_A":avg(diff_a[q]),"C_minus_B":avg(diff_b[q]),"known_paired_days":int(np.isfinite(diff_a[q]).sum()),
                  "top_tail":tails(order[-3:]),"bottom_tail":tails(order[:3]),
                  "account":{arm:old.account_stats(a,e,first,q) for arm,a,e in zip(ARMS,accounts,exes,strict=True)},
                  "intentions":{arm:old.row_stats(e,q) for arm,e in zip(ARMS,exes,strict=True)}}
    return out


def cell(plan, exposure, dates, absolute, h, obs, market, group, weights):
    ex=zero_cash_execution(plan,absolute,h,market,40)
    four=plan[:4]
    exes=parts(ex)
    account=four_books(four,exes,absolute,market,40)
    null_ex=old.Execution(ex.labels[3:],ex.state[3:],ex.entry[3:],ex.due[3:],ex.actual[3:],ex.open_reason[3:])
    nav0,null_risk=all_null_account(plan[3:],null_ex,absolute,market)
    np.testing.assert_allclose(nav0,account[3].nav,rtol=2.e-13,atol=2.e-15)
    diff_a,diff_b=paired(exes[0],exes[2],exposure),paired(exes[1],exes[2],exposure)
    d0=paired(exes[3],exes[2],exposure)
    pack={}
    first=int(absolute[0])
    for arm,r,e,a in zip(ARMS,four,exes,account,strict=True):
        pack[arm]={"intentions":old.row_stats(e,exposure),"account":old.account_stats(a,e,first),
                   "funded_status_counts":old.counted(a.status),
                   "ten_sleeve_marked_path":old.sleeve_pack(a),
                   "per_slot_execution":old.execution_pack(r,e,a,market,40),
                   "marked_NAV":a.nav.tolist(),"deferred_slot_days":a.deferred.tolist()}
    results={"four_arms":pack,"D_all_199_account_metrics":null_risk,
        "C_minus_A":avg(diff_a),"C_minus_B":avg(diff_b),"C_minus_D_draw0":avg(d0),
        "paired_40bp":{"records":len(dates),"support_A":np.isfinite(diff_a).tolist(),
            "support_B":np.isfinite(diff_b).tolist(),"C_minus_A_daily":nullable(diff_a),
            "C_minus_B_daily":nullable(diff_b),"opportunity":exposure.tolist()},
        "quarter_block_C_A":old.time_test(diff_a,group,weights),
        "quarter_block_C_B":old.time_test(diff_b,group,weights),"identity":identity_null(ex,exposure),
        "stress":robustness(four,exes,exposure,obs,absolute,h,market),
        "annual_C_A":{y:avg(diff_a[np.char.startswith(dates,y)]) for y in old.YEARS},
        "year_2023":risk_record(dates,exes,account,diff_a,diff_b,first)}
    return results,diff_a


def holm(p):
    p=np.asarray(p)
    order=np.argsort(p,kind="stable")
    vals=np.empty_like(p)
    vals[order]=np.minimum(1.,np.maximum.accumulate(p[order]*(len(p)-np.arange(len(p)))))
    return vals


def decision(cells, families):
    status={}
    for key,c in cells.items():
        s=c["stress"]
        a,b=c["C_minus_A"],c["C_minus_B"]
        f=families[key]
        between=lambda x:x is not None and x>0.
        p, holmp=c["identity"]["p_ID"],f["identity_Holm"]
        checks={"baseline_and_joint_SPA":between(a) and f["Hansen_SPA"] is not None and f["Hansen_SPA"]<.05,
                "beats_B":between(b),"identity_raw_and_Holm":p is not None and p<.05 and
                holmp is not None and holmp<.05 and c["identity"]["b"]<=8,
                "all_robustness_A_and_B":all(between(row[k]) for row in s.values() for k in ("C_minus_A","C_minus_B")),
                "three_of_four_positive_years":sum(between(y) for y in c["annual_C_A"].values())>=3}
        status[key]={"gates":checks,"decision":"SUPPORT_DEV_ONLY_CANDIDATE" if all(checks.values()) else "REJECT_DEV"}
    return ("SUPPORT_DEV_ONLY_CANDIDATE" if any(c["decision"]=="SUPPORT_DEV_ONLY_CANDIDATE" for c in status.values())
            else "NO_NEW_OPERATOR_DNA_OVER_D2A_ACT132"),status


def store(doc):
    with OUT.open("xb") as raw:
        with gzip.GzipFile(filename="",mode="wb",fileobj=raw,mtime=0,compresslevel=9) as data:
            with io.TextIOWrapper(data,encoding="utf-8",newline="\n") as txt:
                json.dump(doc,txt,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(",",":"))
                txt.write("\n")
    require(OUT.stat().st_size<=MAX_COMPRESSED,"SUMMARY_GZIP_BUDGET_EXCEEDED")


def compact_report(doc):
    lines=["# ACT-132-R1 个体条件响应开发域证伪","",f"裁决 **{doc['adjudication']}**。",
        "固定 LOW_AMOUNT 低成交额子池与 T+2／T+3／T+5，每日 Top-5 及十个等额袖套。",
        "A 为 D2A 基线，B 使用独立训练的共同响应，C 使用本股正交响应，D 使用相同接收端刺激和 199 个训练分组置换。",
        "",
        "| 原型／期限 | C−A | C−B | SPA | p_ID | Holm | 跨年正增量 | 裁决 |",
        "|---|---:|---:|---:|---:|---:|---:|---|"]
    for name,row in doc["cells"].items():
        f=doc["family_by_cell"][name]
        g=doc["decisions"][name]
        key=name.replace("|","／")
        years=sum(x is not None and x>0 for x in row["annual_C_A"].values())
        lines.append(f"| {key} | {old.fmt(row['C_minus_A'],'bp')} | {old.fmt(row['C_minus_B'],'bp')} | "
            f"{old.fmt(f['Hansen_SPA'])} | {old.fmt(row['identity']['p_ID'])} | {old.fmt(f['identity_Holm'])} | "
            f"{years}/4 | {g['decision']} |")
    lines.extend(["",
        "H=L 观测保留在主分支，单列冻槽敏感性。没有可核开盘观测时保留资格 UNKNOWN 并记账户现金，计划退出缺可核收盘时持槽至首个可核成交收盘，年末未解决项保留。",
        "5,000 次同日历季度块重采样与 199 次固定折内身份置换分别出账。摘要保留九个单元的全日期配对掩码、A/B/C/D 首个置换的完整账户和 D 全 199 条账户统计。",
        "历史特殊交易制度与限价数据缺位，成交判定是严格日线观测代理。全部结果限本次开发域，选股器 FIT=0，统计估计另计。",
        "40/60 bp、Top-3 股和事件簇刀切、H=L 敏感性及 2023 逐季残差均见摘要。"])
    return "\n".join(lines)+"\n"


def run():
    started=monotonic()
    require(json.loads(LOCK.read_bytes())==METHOD,"FROZEN_METHOD_DRIFT")
    handle,portable=native()
    np.char.startswith(np.asarray(["2020-01-02"]),"2020")
    np.linalg.lstsq(np.eye(3),np.ones(3),rcond=None)
    np.percentile(np.arange(8),.5)
    tape, verified_open, first, provenance, capture, fence=signed_reader()
    print("ACT132_SIGNED_READER_PASS",flush=True)
    require(len(tape.ids)==3875 and len(tape.dates)==1358 and tape.dates[first]=="2020-01-02","SIGNED_SOURCE_SIZE")
    obs=observed(tape,capture)
    source_counts={"source_rows_with_explicit_zero_volume_and_signed_transform":capture.zero_volume_source,
        "retained_valid_price_only_rows":int(obs.price_only.sum()),"observed_H_equal_L_rows":int(obs.geometry_flat.sum()),
        "positive_volume_reference_rows":int(obs.stock_hfq_trades.sum()),
        "no_verified_price_rows":int(np.count_nonzero(~np.isfinite(obs.close)))}
    del capture
    market=make_market(obs,verified_open)
    x,y,loga,ret=derived(obs,market)
    # Inherited LOW_AMOUNT joins the previous 20 observed Amount values at each signal cutoff.
    # Runtime only: validated price-only Amount keeps its observed value, with market TRADE flags unchanged.
    tape.amount=obs.amount
    d2, low, _, _, _=old.signal_inputs(tape,verified_open,first-20,np.isfinite(obs.close))
    basis, membership, d2_train=d2[20:],low[20:],d2[:-20]
    membership &= np.isfinite(obs.close[first:])
    absolute=np.arange(first,len(tape.dates))
    dates=np.asarray(tape.dates[first:])
    folds_by_date=folds(handle,x,y,(loga,ret),dates,first,d2_train)
    shape=(3,3,len(dates),len(tape.ids))
    theta, variance, stim=(np.full(shape,np.nan) for _ in range(3))
    samples_owned=np.zeros(shape,np.uint16)
    fit_count=np.zeros((THREADS,6),np.int64)
    kernel_start=monotonic()
    print(f"ACT132_NATIVE_ROLLING_START workers={THREADS} stock_days={len(dates)*len(tape.ids)}",flush=True)
    handle.fit_own(x,y,folds_by_date.index,folds_by_date.common,len(tape.ids),len(tape.dates),first,len(dates),THREADS,
                   theta,variance,stim,samples_owned,fit_count)
    native_elapsed=monotonic()-kernel_start
    print(f"ACT132_NATIVE_ROLLING_PASS seconds={native_elapsed:.3f} estimates={fit_count.sum(axis=0).tolist()}",flush=True)
    reference_rows=np.isfinite(y).sum(axis=(1,2)).tolist()
    del x,y
    grp,quarter_names,weights=old.quarter_draws(dates)
    cells,order,matrix,ids={ },[],[],set()
    for k,name in enumerate(PROTOTYPES):
        for hi,h in enumerate(HORIZONS):
            key=f"{name}|T+{h}"
            result,opportunity,calib=ranking(k,hi,theta[k,hi],variance[k,hi],stim[k,hi],folds_by_date,basis,membership)
            ids.update(map(int,np.unique(result[:4][result[:4]>=0])))
            data,delta=cell(result,opportunity,dates,absolute,h,obs,market,grp,weights)
            fit_mask=np.isfinite(theta[k,hi])
            data["asof_estimation"]=calib|{
                "own_stock_days":int(fit_mask.sum()),
                "m_ge_8_stock_days":int(np.count_nonzero(samples_owned[k,hi]>=8)),
                "right_edge_entry_signal_pending":True,
            }
            cells[key]=data
            order.append(key)
            matrix.append(delta)
            print(f"ACT132_CELL_DONE {key} paired={int(np.isfinite(delta).sum())}",flush=True)
    require(len(cells)==9,"NINE_CELL_FAMILY_DRIFT")
    joint,joint_mask=old.joint_tests(np.column_stack(matrix),grp,weights)
    joint.update({"ordered_cells":order,"quarter_names":quarter_names.tolist(),"effective_support":joint_mask.tolist()})
    p_block=[cells[k]["quarter_block_C_A"]["p_one_sided"] for k in order]
    p_id=[cells[k]["identity"]["p_ID"] for k in order]
    raw_bh=old.base.signed.bh([1. if p is None else p for p in p_block])[0]
    raw_by=np.minimum(1.,raw_bh*np.sum(1./np.arange(1,10)))
    id_holm=holm([1. if p is None else p for p in p_id])
    family={key:{"BH":float(raw_bh[z]),"BY":float(raw_by[z]),
         "Hansen_SPA":joint["hansen_adjusted"][z],"max_T":joint["maxT_adjusted"][z],
         "identity_Holm":float(id_holm[z]) if p_id[z] is not None else None} for z,key in enumerate(order)}
    verdict,gates=decision(cells,family)

    audit=fence.ledger()
    future_bytes=int(provenance["real_2024_plus_decoded_bytes"])
    decoded=int(provenance["post_2023_dynamic_feature_decoded_bytes"])
    materialized=sum(d>"2023-12-29" for d in tape.dates)*len(tape.ids)
    output_dates=sum(d>"2023-12-29" for d in dates)
    require(not any((future_bytes,decoded,materialized,output_dates,audit["minute_read"],
                audit["unexpected_open_attempts_denied"],audit["outside_allowlist_successful_opens"])),
            "AFTER_DOMAIN_OR_INPUT_AUDIT_DRIFT")
    require(provenance["source_bundle_sha256"]==old.base.signed.V1_BUNDLE,"FROZEN_BUNDLE_HASH_DRIFT")
    attempted,solved=np.sum(fit_count,axis=0).reshape(2,3)
    pooled=sum(sum(record["calls"]) for f in folds_by_date.record for record in f["common_estimates"])
    ortho=sum(c["asof_estimation"]["orthogonal_regressions"] for c in cells.values())
    model_stats={"own_huber_calls_by_prototype":dict(zip(PROTOTYPES,map(int,attempted),strict=True)),
        "own_accepted_locations_or_slopes_by_prototype":dict(zip(PROTOTYPES,map(int,solved),strict=True)),
        "common_pooled_huber_calls":pooled,"trained_cross_sectional_orthogonalizations":ortho,
        "MODEL_ESTIMATION_COUNT":int(attempted.sum()+pooled+ortho),
        "definition":"attempted own eligible Huber fits including both P0-3 locations, attempted common Huber fits and resolved cross-sectional OLS projections; EB groups closed form are not additional fitted selectors"}
    docs={"task":"ACT-132-R1","adjudication":verdict,"methods":METHOD,"native":portable,
        "governance":{"RESEARCH_ONLY":True,"FIT_THIS_ROUND":0,"V1_2_FIT_CUMULATIVE":291,"orders_sent":False,
         "production_allowed":False,"buy_gate_updated":False,"PFT_V4_ZERO_CONTACT":True,
         "mixed_container_policy":POLICY,"authority_sha256":AUTHORITY,"source_bundle_sha256":provenance["source_bundle_sha256"],
         "V1_2_source_verification":"MATCH","2024+_decoded_rows":0,"2024+_materialized_rows":materialized,
         "2024+_output_rows":output_dates,"real_2024_plus_decoded_bytes":future_bytes,"minute_read":audit["minute_read"],
         "file_open_audit":audit,"decoder_audit":provenance,"approved_pool_count":len(tape.ids),
         "signed_data_span":[tape.dates[0],tape.dates[-1]],"signed_calendar_days":len(tape.dates)},
        "model_estimation":model_stats,"runtime":{"wall_seconds_excluding_final_serialization":monotonic()-started,
          "rolling_native_seconds":native_elapsed,"peak_rss_bytes":getrusage(RUSAGE_SELF).ru_maxrss,
          "workers":THREADS,"python":sys.executable,"numpy":np.__version__},
        "coverage":{"strict9_observations":source_counts,"causal_reference_labels_by_horizon":reference_rows},
        "axes":{"signal_dates":dates.tolist(),"first_signed_exchange_index":int(first),
                "selected_security_map":{i:tape.ids[i] for i in sorted(ids)},
                "reason_codes":dict(enumerate(old.STATUS)),
                "opening_reason_codes":{"0":"OBSERVED_PRICE_AND_POSITIVE_VOLUME","3":"UNKNOWN_PRICE_OR_VOLUME_RESERVE_CASH"},
                "field_note":"ACT131 compressed payloads use base64 + zlib + UTF-8 JSON. Zero UNKNOWN cash labels are accounting only and never training labels."},
        "forward_folds":folds_by_date.record,"G2_joint":joint,"family_by_cell":family,"cells":cells,"decisions":gates}
    store(docs)
    with REPORT.open("x",encoding="utf-8") as out:
        out.write(compact_report(docs))
    print("ACT132_RUN_COMPLETE",verdict,"gzip_B",OUT.stat().st_size,"elapsed",round(monotonic()-started,3),
          "peak_RSS",getrusage(RUSAGE_SELF).ru_maxrss,flush=True)


def python_huber(x,y,dates,h):
    p=x.shape[1]
    beta=np.linalg.lstsq(x,y,rcond=None)[0] if p>1 else np.array([np.median(y)])
    err=y-x@beta
    delta=1.345*np.median(np.abs(err-np.median(err)))
    for _ in range(25):
        r=np.abs(y-x@beta)
        w=np.minimum(1.,np.divide(delta,r,out=np.ones(len(r)),where=r>0))
        c=np.linalg.lstsq(x*np.sqrt(w)[:,None],y*np.sqrt(w),rcond=None)[0]
        change=np.max(np.abs(c-beta));beta=c
        if change<=1.e-6:
            break
    err=y-x@beta
    active=np.abs(err)<=delta
    v=np.linalg.solve(x[active].T@x[active],np.eye(p)[-1])
    u=np.clip(err,-delta,delta)*(x@v)
    separation=np.abs(dates[:,None]-dates[None,:])
    covariance=np.maximum(0.,1.-separation/(h+1))
    return np.r_[beta,u@covariance@u]


def fixture():
    handle, info=native()
    clock=np.array([0,2,3,4,7,8,12,13,15,16,21,25],np.int32)
    feature=np.arange(12,dtype=float)
    noise=np.array([.1,.2,.16,-.18,.1,-.20,1.4,-.3,.35,-.5,.25,-.45])
    y=1.2+.85*feature+noise
    answer=np.zeros(3)
    x=np.column_stack((np.ones(12),feature))
    require(handle.test_huber(np.column_stack((x,y)),clock,12,2,3,answer)>0,"HUBER_REGRESSION_FIXTURE_FAILED")
    np.testing.assert_allclose(answer,python_huber(x,y,clock,3),rtol=1.e-9,atol=1.e-10)
    lens=np.zeros(2)
    location=np.ones((12,1))
    require(handle.test_huber(np.column_stack((location,noise)),clock,12,1,5,lens)>0,"LOCATION_FIXTURE_FAILED")
    np.testing.assert_allclose(lens,python_huber(location,noise,clock,5),rtol=1.e-9,atol=1.e-10)

    rs=holm([.005]+[1.]*8)
    require(abs(rs[0]-.045)<1e-12 and .05==10/200,"HOLM_STRICT_BOUNDARY")
    p=complete_group_permutations(np.r_[np.zeros(10,dtype=int),np.ones(10,dtype=int)],np.random.default_rng(SEED))
    require(len({z.tobytes() for z in p})==199 and (p==np.arange(20)).any()
            and (p[:,:10]<10).all() and (p[:,10:]>=10).all(),"COMPLETE_PERMUTATION_SPACE")

    ref=np.full((10,5),100.)
    valid=np.ones_like(ref,bool)
    valid[1,0]=False;valid[2,1]=False
    zero=np.zeros_like(valid);zero[2,1]=True
    flat=np.ones_like(valid)
    market=make_market(Observation(ref,ref,ref,ref,ref,zero,flat,valid),ref)
    rank=np.tile(np.arange(5),(10,1))
    ex=zero_cash_execution(rank,np.arange(10),2,market,40)
    require(ex.state[0,0]==old.ENTRY_AMBIGUOUS and ex.labels[0,0]==0.
            and ex.actual[0,1]==3 and ex.state[0,1]==old.DELAYED
            and ex.state[0,2]==old.NORMAL and ex.actual[0,2]==2,"STRICT9_SLOT_AND_HL_FIXTURE")
    fx,fy,*_=derived(Observation(ref,ref,ref,ref,ref,zero,flat,valid),market)
    require(np.nanmax(np.abs(fx[:,1,:]))==0. and np.isnan(fy[0,0,0]) and np.isnan(fy[0,1,0]),
            "NO_UNCERTAIN_TRAINING_LABEL_OR_FLAT_FEATURE_LOST")
    groups=np.arange(16)//8
    design=np.column_stack((np.ones(16),np.sin(np.arange(16)),np.cos(np.arange(16)),np.arange(16)))
    v=np.linspace(-.5,.5,16);s=np.full_like(v,.001)
    c,coef,borrowed=hetero(v,s,groups,design)
    np.testing.assert_allclose(design.T@c,0.,atol=1e-12)
    require(borrowed==0 and (np.abs(c)>1e-5).any(),"RESIDUAL_DNA_FIXTURE")
    print(json.dumps({"fixture":"PASS","CXX_Python_Huber_and_calendar_NW":"MATCH",
        "strict_Holm_example":.045,"complete_permutations_distinct":199,"flat_observed_price_retained":True,
        "unknown_entry_zero_cash_not_label":True,"deferred_first_observed_close":True,
        "C_train_design_orthogonal":True,**info},ensure_ascii=False))


def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("fixture","freeze","run"))
    opts=p.parse_args()
    with threadpool_limits(limits=5):
        if opts.mode=="fixture":
            fixture()
        elif opts.mode=="freeze":
            old.base.prior.write(LOCK,METHOD)
        else:
            run()


if __name__=="__main__":
    main()
