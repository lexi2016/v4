"""ACT-134B deterministic signal inventory and preregistered choices."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from features import FEATURES, load_market, make_features, tactical, valid_quotes
from inputs import HOLDOUT_START, START
from routes import hysteresis, ranks, route_view, score_view, single
from settlement import Execution, Line, settle, settle_standalone

DEV_START = "2008-01-02"
B1 = "B1-60"
PFT = "OLD28_R1_ONLY"
TC = "TC_V2_0_R4_ONLY"
TRI = "V4_TRICORE"
DUAL = "V4_DUALCORE"
ARMS = (B1, PFT, TC, TRI, DUAL)
ROUTES = {
    TRI: {1: (4, 6, 0), 2: (6, 0, 0), 3: (5, 0, 0), 4: (3, 0, 7), 5: (0, 0, 0)},
    DUAL: {1: (4, 6, 0), 2: (6, 0, 0), 3: (5, 0, 0), 4: (10, 0, 0), 5: (0, 0, 0)},
}
CONVENTIONS = {
    "index": "Current pool members with valid OHLCV on both adjacent exchange sessions, "
             "QFQ close-to-close finite return, equal weight per valid member. Level starts from "
             "1.0 before the first observed index return. Pre-2006 warmup quotes can supply the "
             "previous close for the first session but no pre-2006 index returns are synthesized.",
    "scale": "Population SD of 20 index daily returns times sqrt(252), current inclusive, "
             "then 252-session rolling median current inclusive. min(1, median / max(vol20, 1e-8)). "
             "Missing before complete lookback prevents a guarded new allocation. Day T scale "
             "applies only to T+1 fresh allocation or cross into a new owner's slot.",
    "settlement": "Independent cash start per tested window. Signals at T, proxy open at T+1, "
                  "scheduled open expiry H exchange sessions later, blocked/missing exits sticky. "
                  "Close QFQ marks with last valid mark carry flagged. H-day entry infeasible "
                  "before end is counted separately and disallowed. Quoted opens and reconstructed "
                  "limit classification are proxies. Executability, suspensions, and PIT are CANNOT_CONFIRM.",
    "single": "ACT-132 corrected cash-compounding staggered H sleeves, five rank slots each. "
              "B1 H10 NO_NTB + EDGE <= 80th percentile among scored pool members. OLD28 H5 "
              "raw score on confirmed R1 only, no 2B or R2. TC raw R4 ACT-134 3A H10, NTB(5/15).",
    "integration": "Ten physical slots, 10% unscaled per fresh slot and 15% hard cap at admission "
                   "or internal transfer/renew. Confirmed two-day hysteresis. Existing positions "
                   "naturally age; cash can be under target during transitions. TC requires "
                   "confirmed R4 and availability of raw R4 scorer. R5 zero new/renew/cross, "
                   "report legacy holdings until eligible exit. Close price drift beyond the "
                   "cap is flagged separately. Due eligible same-owner or merged top15 renewal "
                   "or same-symbol different-owner transfer avoids two fee legs. Cross cannot "
                   "exceed new target size; sales otherwise go to external accounting. "
                   "Offsets divide avoided legs by avoided plus external attempted legs.",
    "fees": "0/40/60 round-trip bps on entry basis, half per external leg. Ordinary mark is "
            "marked principal net of entry-side fee. Transfer and renewal keep basis, quantity "
            "and entry price; final closed net trade debits only charged two legs.",
    "r4_benchmark": "Compound strategy observed daily net returns and same-date POOL_EW_INDEX "
                    "daily returns over identical raw R4 calendar mark dates, including cash "
                    "days. Periods of later non-R4 holding PnL are excluded from this slice.",
    "dsr": "Per test window and cost, dispersion of five fixed same-cost arm daily Sharpes, "
           "including both portfolios. Report usable arm count. The two separate 60bp "
           "development ablations are descriptive and excluded from held-out trial count; "
           "cost sensitivities are scenarios, not additional winner candidates.",
    "comparison_precision_decimal_places": 6,
    "relative": "Symmetric strict Sharpe improvement OR joint strict MaxDD and Calmar "
                "improvement at frozen six-decimal precision. Both directional flags means "
                "inconclusive unless TC 60bp net expectancy <= 0 independently triggers stop. "
                "TC 40/60bp positive settled expectancy and same-pool R4 incremental return "
                "are also required for a tri-core pass. Paired NW trend is diagnostic.",
    "absolute_go": {"cagr_60bp_min_inclusive": .08, "sharpe_60bp_min_inclusive": .75,
                    "mdd_60bp_min_exclusive": -.20, "median_net_60bp_min_exclusive": 0,
                    "win_rate_40bp_min_exclusive": .52},
}


def pool_index(market):
    returns = np.empty(len(market.sessions))
    valid_n = np.empty(len(returns), dtype=np.int32)
    for day in range(len(returns)):
        row = market.row(day)
        symbols = market.pool(day)
        if row == 0:
            raise RuntimeError("First pool day needs preceding exchange quote from warmup")
        pair = market.cube[symbols, row-1:row+1]
        good = valid_quotes(pair).all(axis=1)
        daily = pair[good, 1, 3] / pair[good, 0, 3] - 1
        valid_n[day] = np.isfinite(daily).sum()
        if not valid_n[day]:
            raise RuntimeError(f"POOL_EW_INDEX has a gap on {market.sessions[day]}")
        returns[day] = daily[np.isfinite(daily)].mean()
    ret = pd.Series(returns, index=market.sessions)
    vol20 = ret.rolling(20, min_periods=20).std(ddof=0) * np.sqrt(252)
    median252 = vol20.rolling(252, min_periods=252).median()
    scale = (median252 / vol20.clip(lower=1e-8)).clip(upper=1)
    return pd.DataFrame({"pool_ew_return": ret, "pool_ew_index": (1+ret).cumprod(),
                         "pool_ew_valid_names": valid_n, "sigma_20": vol20,
                         "sigma_med_252": median252, "s_t": scale})


def portfolio_plan(ctx, name, exempt):
    """The frozen dual/tri plan differs in exactly one confirmed-regime row."""
    matrix = ROUTES[name]
    scale = ctx.index.s_t.to_numpy()
    owners = (B1, PFT, TC)

    def plan(day):
        regime = int(ctx.confirmed[day])
        multiplier = 1.0 if regime == 1 and exempt else scale[day]
        if regime not in matrix or not np.isfinite(multiplier) or multiplier <= 0:
            return ()
        return tuple(Line(arm, n, n / 10 * multiplier, horizon, arm == TC,
                          ranks(ctx.books[arm], day), buy_limit=n)
                     for arm, n, horizon in zip(owners, matrix[regime], (10, 5, 10), strict=True)
                     if n and (arm != TC or ctx.raw[day] == 4))
    return plan


@dataclass
class Context:
    market: object
    raw: np.ndarray
    confirmed: np.ndarray
    index: pd.DataFrame
    execution: Execution
    books: dict
    stage: int
    evidence: dict
    feature_counts: dict

    def run(self, name, cost, *, b1_guard=False, r1_exempt=False, full_dev_tc=False):
        start = (HOLDOUT_START if self.stage == 2 else (START if full_dev_tc else DEV_START))
        i = self.market.sessions.get_loc(pd.Timestamp(start))
        if name in (TRI, DUAL):
            return settle(self.market, self.execution, portfolio_plan(self, name, r1_exempt),
                          self.raw, name, cost, start=i, effective_regime=self.confirmed)

        scale = self.index.s_t.to_numpy() if b1_guard and name == B1 else None
        if name == B1:
            plan = single(name, self.books[name], 10, scale=scale)
        elif name == PFT:
            plan = single(name, self.books[name], 5, state=self.confirmed, weights={1: 1.0})
        elif name == TC:
            plan = single(name, self.books[name], 10, state=self.raw, weights={4: 1.0}, renew=True)
        else:
            raise ValueError(f"Unknown arm {name}")
        return settle_standalone(self.market, self.execution, plan, self.raw, name, cost,
                                 start=i, number_of_sleeves=plan.funding_horizon)


def prepare(pins, stage):
    evidence = {}
    market = load_market(pins, stage, evidence)
    if len(market.sessions) != (3890 if stage == 1 else 5082):
        raise RuntimeError(f"Unexpected number of exact-pool sessions: {len(market.sessions)}")
    raw = route_view("regime", pins["regime"], market, stage, evidence)
    if not np.isin(raw, [1, 2, 3, 4, 5]).all():
        raise RuntimeError("Frozen five-state routing lacks dates or admits other tags")
    index = pool_index(market)
    if not index.loc[DEV_START:, "s_t"].notna().all():
        raise RuntimeError("POOL_EW_INDEX guard has a gap on the common evaluation axis")
    print(f"PASS_STAGE{stage}_READ_INDEX days={len(raw)}", flush=True)
    x = make_features(market)
    counts = dict(zip(FEATURES, np.isfinite(x).sum(axis=(0, 1)).tolist(), strict=True))
    tc, counts["3A_coverage"] = tactical(market, x, np.where(raw == 4, 4, 0))
    books = {B1: score_view("b1", pins["b1"], market, stage, evidence, x, gate="edge"),
             PFT: score_view("old28", pins["old28"], market, stage, evidence, x), TC: tc}
    del x
    if not all(books.values()):
        raise RuntimeError("Missing candidate lineage on mandatory recognized arm")
    print(f"PASS_STAGE{stage}_CANDIDATES scores={','.join(str(len(v)) for v in books.values())}", flush=True)
    return Context(market, raw, hysteresis(raw), index, Execution(market), books, stage, evidence, counts)
