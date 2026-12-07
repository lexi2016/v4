"""Risk and settlement statistics for causal quote-proxy curves."""
from math import floor, sqrt
from statistics import NormalDist

import numpy as np
import pandas as pd

TRADING_YEAR = 252
WINDOWS = (("PERIOD", 2006, 2012), ("PERIOD", 2013, 2017), ("PERIOD", 2018, 2024),
           ("PERIOD", 2025, 2026), ("REFERENCE", 2013, 2026), ("REFERENCE", 2022, 2026),
           ("FULL", 2006, 2026))
NORMAL = NormalDist()


def annual_mean(series):
    return float(series.mean() * TRADING_YEAR)


def daily_sharpe(ret):
    sd = ret.std(ddof=1) if len(ret) > 1 else 0
    return float(ret.mean() / sd) if sd > 0 else None


def nw_t(ret):
    if len(ret) < 3:
        return None, None
    lag = min(len(ret)-1, floor(4 * (len(ret)/100)**(2/9)))
    delta = ret - ret.mean()
    lrvar = np.mean(delta * delta)
    for i in range(1, lag + 1):
        lrvar += 2 * (1 - i / (lag + 1)) * np.dot(delta[i:], delta[:-i]) / len(ret)
    value = float(ret.mean() / sqrt(lrvar / len(ret))) if lrvar > 0 else None
    return value, lag


def dsr(ret, tried_sharpes):
    """Deflated Sharpe Ratio at daily frequency using actual tried arms."""
    sharpe = daily_sharpe(ret)
    if len(ret) < 4 or sharpe is None or len(tried_sharpes) < 2:
        return None
    n = len(tried_sharpes)
    euler_gamma = .5772156649015329
    expected_max = float(np.std(tried_sharpes, ddof=1)) * (
        (1 - euler_gamma) * NORMAL.inv_cdf(1 - 1/n)
        + euler_gamma * NORMAL.inv_cdf(1 - 1/(n * np.e))
    )
    z = (ret - ret.mean()) / ret.std(ddof=0)
    skew = np.mean(z**3)
    kurt = np.mean(z**4)
    denom = 1 - skew*sharpe + (kurt - 1)*sharpe*sharpe/4
    if denom <= 0:
        return None
    return NORMAL.cdf((sharpe - expected_max) * np.sqrt((len(ret) - 1) / denom))


def safe(val):
    return float(val) if val is not None and np.isfinite(val) else None


def return_metrics(ret):
    n = len(ret)
    if not n:
        return {}
    if not np.isfinite(ret).all() or (ret <= -1).any():
        raise RuntimeError("Daily position accounting produced invalid returns")
    loggrowth = np.log1p(ret)
    log_nav = np.r_[0.0, loggrowth.cumsum()]
    t, lag = nw_t(ret)
    sr = daily_sharpe(ret)
    return {"annualized": safe(np.expm1(log_nav[-1] * TRADING_YEAR / n)),
            "sharpe": safe(sr * sqrt(TRADING_YEAR)) if sr is not None else None,
            "max_dd": float(np.expm1((log_nav - np.maximum.accumulate(log_nav)).min())),
            "nw_t": t, "nw_lag": lag, "sessions": n}


def measures(result, mask=None, *, signal_regime=None, tried=None):
    daily = result.curve
    if mask is None:
        mask = np.ones(len(daily), dtype=bool)
    trades = result.trades
    if signal_regime is not None:
        trades = trades.loc[trades.regime.isin(signal_regime)]
    window_positions = daily.index[mask].to_numpy()
    # settle() publishes its absolute exchange-day index.
    selected = trades.loc[trades.closed.isin(window_positions)]
    settled = selected.loc[selected.complete, "net"].to_numpy(dtype=float)
    sub = daily.loc[mask]
    observed = sub.observed_daily_return.to_numpy()
    known = result.complete and not sub.empty
    risk = return_metrics(observed)
    out = {**risk, "path_status": "COMPLETE" if known else ("OBSERVED_ONLY" if len(sub) else "NOT_RUN"),
           "annual_turnover": annual_mean(sub.turnover) if len(sub) else None,
           "completed_trades": len(settled), "observed_trades": len(selected),
           "known_path_sessions": int(sub.path_known.sum()),
           "expectancy": float(settled.mean()) if len(settled) else None,
           "median_trade": float(np.median(settled)) if len(settled) else None,
           "p5": float(np.quantile(settled, .05)) if len(settled) else None,
           "win_rate": float((settled > 0).mean()) if len(settled) else None}
    if tried:
        out["dsr"] = dsr(observed, tried)
    return out


def correlation(left, right, cutoff=None):
    if left is None or right is None:
        return {"status": "MISSING_SERIES", "value": None, "n": 0}
    a = left.curve.set_index("trade_date")[["observed_daily_return", "path_known"]]
    b = right.curve.set_index("trade_date")[["observed_daily_return", "path_known"]]
    dates = a.index.intersection(b.index)
    if cutoff is not None:
        dates = dates[dates <= cutoff]
    x = a.loc[dates, "observed_daily_return"].to_numpy()
    y = b.loc[dates, "observed_daily_return"].to_numpy()
    value = safe(np.corrcoef(x, y)[0, 1]) if len(dates) >= 3 and x.std() > 0 and y.std() > 0 else None
    return {"status": "COMPLETE" if value is not None and left.complete and right.complete
                      else ("OBSERVED_ONLY" if value is not None else "INSUFFICIENT_VARIATION"),
            "value": value, "n": len(dates)}


def summary_rows(result, period_status):
    daily = result.curve
    years = daily.trade_date.dt.year.to_numpy()
    regimes = daily.regime.to_numpy()
    start, stop = int(years.min()), int(years.max())
    for scope, lo, hi in WINDOWS:
        coverage = "FULL" if start <= lo and hi <= stop else "PARTIAL"
        mask = (years >= lo) & (years <= hi)
        yield {"track": result.name, "cost_bps": result.cost_bps, "stage_window": period_status,
               "scope": scope, "window": f"{lo}-{hi}", "regime": "ALL",
               "coverage": coverage if mask.any() else "NOT_RUN", **measures(result, mask)}
    for year in range(start, stop + 1):
        for regime in range(1, 8):
            mask = (years == year) & (regimes == regime)
            yield {"track": result.name, "cost_bps": result.cost_bps, "stage_window": period_status,
                   "scope": "ANNUAL_BY_REGIME", "window": str(year), "regime": f"R{regime}",
                   "coverage": "OBSERVED" if mask.any() else "NOT_OBSERVED",
                   **measures(result, mask, signal_regime={regime})}
