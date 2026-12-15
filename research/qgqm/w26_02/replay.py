"""Single-market gates on the immutable V2.3 execution ledger."""
from dataclasses import replace
from types import FunctionType
import numpy as np


def records(r):
    return r['completed_trades'] + r['open_positions']


def gated(group, allowed):
    return [replace(s, entry_signal=s.entry_signal & allowed) for s in group]


def native(m, group, h20):
    l = m.ledger
    cfg = l.PortfolioConfig()
    if h20:
        return l.run_fixed_horizon_ledger(group, m.cal, 20, cfg)
    return l.run_closed_swing_ledger(group, m.cal, cfg)


def dynamic(m, group, allowed, h20):
    """Isolate the original ledger's callbacks. No changes to its shared module."""
    l = m.ledger
    states = {}
    configs = {bull:l.PortfolioConfig(s1_policy='RUNNER' if bull else 'FULL')
               for bull in (True, False)}

    def register(ts_code, cash):
        states[ts_code] = l.SleeveState(ts_code, cash)
        return states[ts_code]

    def valuation(s, t, previous):
        # The native engine values each sleeve after open fills, before close decisions.
        # Queue maturity even on a suspended close. Original execution blocks still apply.
        st = states[s.ts_code]
        if h20 and st.pos_state != 'FLAT' and t == st.entry_bar + 19 and t+1 < len(m.cal):
            l._queue_order_with_priority(st, l.PendingOrder('FULL_EXIT', l.PRIORITY_FULL_EXIT,
                                                          'H20_PLANNED_EXIT', t))
        return l._resolve_mtm_price(s, t, previous)

    def decide(s, st, t, cfg):
        return l._evaluate_swing_close_order(s, st, t, configs[bool(allowed[t])])

    fn = l._run_portfolio_engine
    ns = dict(fn.__globals__, SleeveState=register, _resolve_mtm_price=valuation,
              _evaluate_swing_close_order=decide)
    engine = FunctionType(fn.__code__, ns, fn.__name__, fn.__defaults__, fn.__closure__)
    return engine(gated(group, allowed), m.cal, configs[True], 'SWING')


def paths(m, group, h20):
    """Collect native account segments for every fillable signal, including re-entries.

    Scan successive non-overlapping layers. Trades scale linearly in invested capital
    because the frozen ledger uses proportional fees, fractional shares and no pooling.
    """
    result = []
    for s in group:
        pending = s.entry_signal.copy()
        pending[-1] = False
        cache = {}
        while pending.any():
            before = pending.sum()
            r = native(m, [replace(s, entry_signal=pending.copy())], h20)
            for v in r['rejected_entries']:
                pending[v['sig_bar']] = False
            for t in records(r):
                a = t['entry_bar']
                i = a-1
                end = t.get('exit_bar', len(m.cal)-1)
                assert pending[i] and t['actions'][0]['sig_bar'] == i
                base = r['daily_nav'][i]
                delta = np.diff(r['daily_nav'][i:end+1]) / base
                held = r['daily_holdings'][a:end+1] / base
                cache[i] = (end, delta, held)
                pending[i] = False
            assert pending.sum() < before, s.ts_code
        result.append(sorted(cache.items()))
    return result


def account(cache, masks, half=False):
    """Compose daily mark-to-market changes in parallel across random calendars."""
    rows, n = masks.shape
    deltas, held = np.zeros((2, rows, n))
    count = np.zeros(rows, dtype=int)
    for series in cache:
        free = np.zeros(rows, dtype=int)
        wealth = np.ones(rows)
        for i, (end, change, risky) in series:
            choose = (free <= i)
            if not half:
                choose &= masks[:, i]
            w = wealth * choose
            if half:
                w *= np.where(masks[:, i], 1., .5)
            k = slice(i+1, end+1)
            deltas[:, k] += w[:, None] * change
            held[:, k] += w[:, None] * risky
            wealth += w * change.sum()
            count += choose
            free[choose] = end
    nav = len(cache) + deltas.cumsum(axis=1)
    return nav / len(cache), held / nav, count


def expected(cache, n, p):
    # Each otherwise available day has an independent market-wide coin flip.
    answer = 0.
    for series in cache:
        release = np.zeros(n)
        free, last = 1., 0
        for i, (end, _, _) in series:
            free += release[last:i+1].sum()
            accepted = free * p
            release[end] += accepted
            last, free = i+1, free-accepted
            answer += accepted
    return answer


def matched(cache, n, target, seed, draws=199):
    """Independent day masks conditioned only on the realized number of entries."""
    rng = np.random.default_rng(seed)
    lo, hi = 0., 1.
    for _ in range(16):  # numerical solution for the expected count, no returns involved
        p = (lo+hi)/2
        if expected(cache, n, p) < target:
            lo = p
        else:
            hi = p
    hits, tried = [], 0
    while sum(map(len, hits)) < draws:
        if tried >= 500000:
            raise ValueError('too few exact matches')
        size = 1024 if target < 500 else 4096
        masks = rng.random((size, n)) < p
        actual = np.zeros(size, dtype=np.int32)
        for series in cache:
            free = np.zeros(size, dtype=np.int32)
            for i, (end, _, _) in series:
                ok = (free <= i) & masks[:, i]
                actual += ok
                np.copyto(free, end, where=ok)
        hits.append(masks[actual == target])
        tried += size
    return np.concatenate(hits)[:draws], p, tried
