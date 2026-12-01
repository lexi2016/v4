"""Frozen golden cell membership and deterministic daily ordering."""
from math import isfinite

TACTICS=("T06_B3_TREND_RELAY","T03_SUPER_B1","T01_B1_RAW","T04_B2_CONFIRM","T09_PIT_FILL","T07A_VIOLENT_K_GT")
PRIOR_TAPE_INDICES=(5,2,0,3,9,6)
BUCKETS=("LOW","MID","HIGH")
CELLS={
    (0,0):(3,5), (0,1):(2,3), (0,2):(4,),
    (1,0):(1,2,3), (1,1):(0,), (1,2):(0,1),
}
SEMANTICS={
    "R1":"finite daily W>Y. EQ and LT are known failures, and UNKNOWN stays distinguishable.",
    "R2":"market breadth HIGH opens no new position; market proxy equals Step1B MA60 breadth for history.",
    "R3":"V01 known hit veto; unknown V01 cannot admit a potential winner.",
    "R4":"inspect each calendar exchange trading day D+1 through nominal D+h close inclusive. Earliest C below prior valid ticker K-line L or at D+3 C<=entry open. On simultaneous hit, BREAK_PREV_LOW is primary and both conditions are recorded. Exit exact next exchange opening, with typed STOP_OPEN_MISSING or cutoff if unavailable. Missing stock closing-path observation cannot be used as PASS. Earliest in-domain stop realization allowed when baseline right-censored. No trigger expires at nominal closing.",
    "rank":"750 traded causal closes, midpoint ties; same ACT082 cuts.",
    "priority":"highest confirmed trigger label only once per D/ticker, preserve confirmed label set ordered by priority.",
    "sort":"amount20 descending, one-day W/Y relative-spread change descending, VR5 ascending, adjusted (H-L)/C ascending, code ascending; missing secondary keys last.",
    "groups":"controls are already-known non-ALL golden combinations from same-day BASE50; UNKNOWN retained outside event and control. TOP10 omitted ALL hits are not controls.",
    "comparison":"all independently realizable outcomes displayed. Improvement additionally uses identical event keys with both mechanisms valid and identical paired-known control keys, no missing returns imputed.",
    "proxy":"adjusted move at nominal board threshold (0.5 percentage-point tolerance and high close) using ACT065A nominal board rules. Actual historical ST, listing-era and order execution status CANNOT_CONFIRM.",
    "close":"separate canonical QFQ source. 800 actual dates and 120 or more completed market weeks. Price rows within date predicate only, stock maturity needed for 750 rank and W/Y weekly. No 2024-26 returns.",
}


def qualify(flags, daily, market_rank, individual_rank):
    """Return (global status 0/1/2, confirmed-hit bitmask, R1-R3 disposition)."""
    if market_rank==2:
        return 0,0,"HIGH_MARKET_VETO"
    if daily in (2,3):
        return 0,0,"NON_GT_DAILY_VETO"
    if flags[10]==1:
        return 0,0,"V01_VETO"
    if market_rank not in (0,1) or individual_rank not in (0,1,2):
        return 2,0,"MISSING_RANK"
    choices=CELLS.get((market_rank,individual_rank),())
    hits=sum(1<<i for i in choices if flags[PRIOR_TAPE_INDICES[i]]==1)
    potential=any(flags[PRIOR_TAPE_INDICES[i]]==2 for i in choices)
    if not hits and not potential:
        return 0,0,"NO_GOLDEN_TRIGGER"
    if daily!=1 or flags[10]!=0:
        return 2,0,"UNVERIFIED_WY_OR_V01"
    if not hits:
        return 2,0,"TACTIC_UNKNOWN"
    return 1,hits,"PASSES_CONFIRMATION"


def names(mask):
    return [n for i,n in enumerate(TACTICS) if mask&(1<<i)]


def sort_key(amount, slope, vr5, tightness, code):
    def good(x,desc):
        return -x if isfinite(x) and desc else x if isfinite(x) else float("inf")
    return (-amount,good(slope,True),good(vr5,False),good(tightness,False),code)


def nominal_daily_limit(day, code):
    bare=code.split(".")[0]
    if bare.startswith(("688","689")) and code.endswith(".SH"):
        return .20
    if bare.startswith(("300","301")) and code.endswith(".SZ") and day>=20200824:
        return .20
    return .10


def board(code):
    bare=code.split(".")[0]
    if code.endswith(".SH") and bare.startswith(("688","689")):
        return "STAR"
    if code.endswith(".SZ") and bare.startswith(("300","301")):
        return "CHINEXT"
    return "SH_MAIN" if code.endswith(".SH") else "SZ_MAIN"
