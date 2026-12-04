# ACT-111 pre-outcome lock

The primary specification is the exact ACT111 dispatch. GLOBAL_TEST fills in its
operational details, except the five requested slots replace the full manual's
16 slots. The two price-ledger arms in 4B use the frozen ACT109R selector and
lifetime, with the dispatch's budget rules and legal raw-share quantities.
ACT109R's original fractional backtest remains the source for exact 4C fills.
No new parameters are estimated from strategy outcomes. The closed-form Beta
statistic is the specified risk measurement, with no intercept used in residuals.

- Discovery is 2019–2021, validation is 2022–2023. Annual descriptions by signal
  year. The end of discovery and validation each censors a quote-dependent
  maturity beyond its own cutoff, even if the next window has available prices.
  Full calendar NAV is marked through cutoff, with open inventory disclosed.
- Existing signed ACT106/107 full-A bounded native ranges, effective action
  projection and MA60 breadth, ACT109R plans and original execution. Observed
  listing starts with the first available signed record, never backfills from
  today. Calendar history before the signed prefix is left-censored. Delisting
  dates and daily ST are unconfirmed. Absence after first appearance enters the
  opportunity set as no observed execution; unknown/censored counts are exposed.
- New-family execution preserves FAILED_IN_CASH at D+1; conservative RAW_ONLY
  gating where historical limit/ST/IPO conditions cannot be certified, including
  all flat price days. Both sides wait for first quote-qualified exit in the
  originally scheduled phase. Existing ACT109R execution kept for F1–F4.
- Use actual adjusted consecutive close returns for complete windows. Board
  AMT midrank on trailing 20 positive market-day AMTs, peer sets >=20. Age
  uses cumulative observed trade sessions, buckets 0–19/20–59/60–119/120+;
  left-censored stocks remain separately identifiable. Unresolved board has
  no board-aware predicates; its values may enter full-A descriptive benchmarks.
- Cold local thresholds and priority follow the dispatch. Liquidity D is observable
  separately from the remaining gates. For 3C precompute W and five controls
  at s=D-5 for every scheduled test, independent of intermediate stock prices.
  See section 1.3 of the source manual: market-state diagnostics include 80%
  market and per active-board 50%/20 coverage as stated, with coverage failure
  distinct from observing a negative state.
- C0 reports full-A equal-weight unit capital and slot-budget counterfactual
  (not simultaneous market-wide buys). Slot value Q=4,000,000/N at the
  decision cohort, cap .001 times median AMT20, no reallocations after failure;
  allowed quantities use raw prices, total P&L via adjusted ratio. Budget C0
  uses the same slot value for all D members. C1 comparisons are on the matched
  candidate subset only, conditional on D or s and exact fixed lexicographic
  rules. E beta eligible for C1 uses only complete E windows. Unmatched not
  treated as zero. Z uses the leave-one-out market from open→close on entry,
  close→close on interior days, and close→open on any open exit, with cash
  zero on a pre-execution rejection and UNKNOWN when necessary.
- 40bp uses inherited buy=.001, sell=.003, 0bp parallel. Cohorts aggregate
  equal intent budgets (missing maturities explicitly counted). Principal
  inference is validation 40bp. Each slot is the maximum registered component
  p; for new families four components use the slot-budget C0 and C1 benchmark
  where capital is supported, with independent unit-C0 sign agreement as a sensitivity. BH and BY use m=5 with missing internal p=1.
  A research candidate requires BH and BY <=.05, positive checks both years,
  no comparison censoring and all manual sample/execution prerequisites.
  Components use joint calendar stationary bootstrap q=1/20, 9999 draws,
  PCG64(430120261204), segmented at each calendar year; centered single-sided
  p and percentile intervals, EH tail fractional. Conditional no-event days are
  mask positions. Required distinct cohort days 60 total and 20 each validation
  year, 200 actual mature deals, ES each side at least 10 tail days; 4B uses
  >=200 full-calendar return days, 10 ES days and distinct exposure both years.
- 4B capital starts Q/4 each, raw lot and no borrowing. Same-day proceeds are
  receivable and become free on next trade date, stock must be held overnight.
  Only free settled F1/F2/F4 cash may move at D close. Existing positions and
  accruals stay, the unused no-signal allocation stays until a later rebudget.
  Reserve respective available budget equally across the original close
  shortlist for D+1, retain all unspent cash after failed opens or rounding.
  F3 independent runners must produce byte-identical path/ledger. Factor
  matching diagnostic uses matched daily fixed-vs-router exposure minus
  predicted excess, with previous-close equity fraction and pre-open Beta of
  the held cohort. Unknown exposure remains unknown. Cash/NAV identity includes
  all receivables as segregated cash, but excludes them from available cash.

Raw buy lots sources: SSE 2023 main rules
https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/c_20250612_10824490.shtml,
SZSE Main/GEM https://investor.szse.cn/knowledge/t20230308_599142.html and
https://www.szse.cn/www/investor/institute/rules/t20200813_580574.html (100/100),
SSE STAR https://edu.sse.com.cn/tib/ysptj/c/4869120.shtml (200/1),
BSE https://www.bse.cn/jygl_list/200010919.html and
https://www.bse.cn/uploads/6/file/public/202109/20210909101532_hebppbkoi0.pdf#page=2 (100/1).
The conservative same uniform next-session close proceeds credit is a simulation
convention; ChinaClear's DVP implementation on 2022-12-26 does not establish
historical intraday broker buying power:
https://m.chinaclear.cn/zdjs/dsj/about_dsj.shtml.

ACT109R M405 was a tagged check on original F2 fills. Dispatch 4B names
F2+M405_CLEAN, so the exact inherited lagged liquidity predicate runs at D
before the original F2 selector for both 4B arms, retaining all existing
thresholds, cutoffs, slots and sorting. This does not alter base F2 results
or production. The matched cash/beta diagnostic rescales fixed excess returns
by the router/fixed prior-close equity fractions and uses a deterministic
market offset to align ex-ante Beta. It is a synthetic comparator; retain
undefined fixed-zero-risk exposure days instead of fabricating leverage.

Implementation checks before successful artifact serialization: first signed
formal run passed computation but strict JSON caught an unconverted NumPy
boolean. Repair only output scalar typing, construct hashes for the complete
scheduled queue before checking D state, and exclude original F3 schedule (not
only executed fills) from diagnostic C1. Frozen economic predicates and
statistical methods unchanged by this recovery.
Additional mandated diagnostic NAV uses one Q research book for each new
family with no borrowing, same reserved equal budget constrained by settled
cash and pre-observed capacity, same raw lots/quote gates and delay. Existing
frozen F1–F4 daily NAV tapes remain their original fractional accounts.
3C correlation is reported on the entire cash-inclusive calendar and on
both families' common active dates, with the same date draws. The distinction
does not affect the five paired primary tests.

Reviewer scope corrections precede any readable result. Each of 2A, 2B, 3C
has exactly four confirmatory components: C0 mean, matched slot-budget C1 mean, Z, and
slot-budget ES05 versus C0. The C0 mean component is the larger of the
slot-budget and unit-capital single-sided mean p values as required by
GLOBAL_TEST 2.2. Unit-capital C1 and ES05 are sensitivity diagnostics outside
the primary maximum; both C0 mean effects must agree in positive direction. When both policy
ledgers held zero prior-close risky assets and both prior betas equal zero,
the synthetic matched control is that day's actual fixed-arm return,
including any opening buys. Otherwise rescale fixed where its prior equity
is positive or mark undefined. Signal overlaps use native decision traces
including intended orders rejected at the opening, and separately retain
actual fill event overlap. 4B board summary distinguishes buy attempts
filled from transactions subsequently closed inside the window.

Primary fills/maturities for 2A/2B/3C refer to actual legal-lot slot
outcomes, including slot-based C1 and C0. Primary Z is zero for a known
rejected slot. For an actually filled and settled position it is the
dispatch's unscaled actual position log return minus its frozen Beta
times only the actually invested time path. Missing execution/capacity or
residual inputs remain UNKNOWN. Unit outcomes and unit Z remain available
beside the primary series. This schema consistency correction was made
without consulting superseded estimands or gate outcomes.
