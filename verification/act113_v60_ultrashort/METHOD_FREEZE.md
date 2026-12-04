# ACT-113 pre-outcome method freeze

No account engine, portfolio, NAV, lots, paper-order layer or allocation.
Eight fixed stock selectors. Evaluation is 2019-01-02 to 2023-12-31
(last observed session 2023-12-29). Use 2018 as market/indicator warmup,
with unchanged ACT109R formula windows and no shortening of unavailable
inputs. Native reads only from ACT106 names and invariant source identities.
Expand MAIN/GEM signed starts back to 2018-01-02 by date words. Keep STAR
2019-07-22, BJ 2021-11-15 and unresolved board 2019-01-02 floors. Same native
session clock plus 243 observed 2018 sessions. Verify old signed date and
OHLCV digest for each name, then bind full admissible date SHA to the
pre-outcome source lock before opening any formal numeric rows. Separate
4-byte header reads from prohibited later values; no current cache stage.
ACT078 original GBBQ parser is run on exact identity; signed historic
digest is matched, values read only for admitted category-1 effective
dates, encrypted header blocks separately counted. No artificial bars.
Historical ST status is SNAPSHOT_ONLY_NOT_DAILY_PIT, no retroactive ST names.

B1/B2 take the qualified output of frozen ACT099 raw_signed_pool on exact
ACT109R plans, including minimum amplitude, rank FIP / AW promotion, and
original thermal gates. B3/B4 take ACT109R isolated_plans unchanged,
including order and old signal-day observability. Ordinal minus rank is
output numeric score with the original rank strictly preserved. No
positions, K5 sizing brake, CD5 portfolio, M405 filter, industry slot cap,
or cap on qualified ALL. Causal L2 promotion is retained in original
entry lineage, neither new arm nor comparator requires industry.

New U selectors use complete observed market-session windows, OICS20
through D, and lagged 20 mean amount for all amount multipliers. Positive
volume and amount required for observed trading. Age is market sessions
from each name's first lawful native row, left-censored where history
starts later than IPO; suspended market sessions count toward age.
Use 20-session mean CNY turnover including D for market bottom-decile
liquidity gate; no free-float/turnover-rate field. Quantile cut of cross
sections selects ceil(fraction*n) extreme observations using an order
statistic with ties included; cutoff bottom liquidity ties are excluded.
Population z-score uses each D's entire finite reference feature set,
with a constant series scoring zero; exact ties then ticker order.
U2 uses population std of 20 daily close log returns, T-1's rank
within complete [T-60,T-1] vol observations, the midpoint rank;
breakout strength is close/prior highest 20 close minus 1. U3 scans the
intersection of the written broad 28 lookback and the heading 1–3. Choose
the newest ignition among ages 1–3 whose ignition and T pair both meet
the shrink and low floors; bullish positive ignition with date-level
90th percentile cutoff, and ensure T meets pullback close condition.
Use only L_T in low comparison as specified, not shorter candidates'
intervening lows. U4 uses geometric contiguous five-session return.
Eligible top lists are fixed before trade prices, without backfill.

T+1 entry at open on positive-trading bar; one-price UP blocks buy and
one-price DOWN blocks sell; existing one-price DOWN can buy and one-price
UP can exit. Use board-specific normal price bands based on preceding
observed close on today's effective-share basis, rounded to cent
half-up. GEM transitions 10% to 20% on 2020-08-24; MAIN 10%, STAR 20%
and BJ 30%. Unresolved board or missing reference on flat quotes is
unconfirmed and blocked conservatively. No historical daily ST override
or inference of intraday queue fills. Sell at T+1+H close and delay only
until the next observable sellable close within the admitted date span.
No buy roll, no same-day sell. Missing next session and unresolved exit are
separate right-censored categories. Counts of mature outcomes reconcile
to all counted intents. 40bp inherited .001 buy and .003 sell; net ratio
uses (1-.003)/(1+.001), no-fee sensitivity parallel.

C0 same-D comparator is the already observed D all-A fixed-roster
opportunity set with positive observed D quote, no selector/age/amount
floor and identical entry, H, sell delay and fee tests. Equal-weight
across independently completed trades on that D, explicitly count
unbuyable/censored C0 slots. ES/mean/diagnostics omit unmatched
counterfactual returns. D excess first computes a mean among mature
trade excesses per signal D, then equally weights observed paired Ds.
G2 EX_STAR and R1–R2/R3–R5 are surviving-original-pick slices, with
unchanged full-A C0 and no rerank; report surviving intentions and
maturities. R1–R5 are original ACT109R breadth/thermal states.

Complete evaluation calendar within year, stationary starts but fixed
length 5 local moving/circular blocks, 5,000 shared PCG64 draws seed
6011320261204, and truncate last block to year size. Empty signal days
remain chronology positions; use centered one-sided p (+1 correction)
and percentile 95% CI, no IID security inference. BH/BY 32 slots within
each pool and fee, unavailable raw p uses internal p=1. ES05 trade is
mean of worst ceil(5% of observed trades). T+2 opening/high excursion
requires actual T+1 entry and positive bar at T+2, with return from entry
open and the corresponding fee; report linear quantiles 5/10/25/50/75/90/95%;
not an attainable exit claim. G1 only 40bp TOP3/TOP5 using each exact
threshold; missing year is not positive. Receipt lists each pool's
first three descending net trade mean, then descending D excess
(if available), original listed arm order and ascending H.
