"""Causal route, frozen external score projections, and risk budget plans."""
from pathlib import Path

import numpy as np
import pandas as pd

from features import F, pct_rank, ranked
from inputs import check_identity, project_source
from settlement import EMPTY, Line


def hysteresis(regimes):
    """Wait for two consecutive equal observations before adopting initial or new state."""
    confirmed = np.zeros(len(regimes), dtype=np.int8)
    state = last = 0
    for day, current in enumerate(regimes):
        if current and current == last:
            state = current
        confirmed[day] = state if current else 0
        last = current
    return confirmed


def route_view(role, pin, market, stage, evidence):
    if pin["status"] != "ADMITTED":
        return None
    names = pin["columns"]
    csv_pin = pin.get("stage2_csv") if stage == 2 else None
    if csv_pin is None:
        frame = pd.concat(project_source(role, pin, names, stage, evidence), ignore_index=True)
    else:
        path = Path(csv_pin["path"])
        names = csv_pin["columns"]
        with path.open("rb") as source:
            import os
            check_identity(csv_pin, os.fstat(source.fileno()))
            frame = pd.read_csv(source, usecols=list(names.values()))
            check_identity(csv_pin, os.fstat(source.fileno()))
        check_identity(csv_pin, path.stat())
        frame.rename(columns={value: key for key, value in names.items()}, inplace=True)
        date_value = frame.trade_date
        frame["trade_date"] = pd.to_datetime(date_value.astype(str), errors="raise")
        evidence[role] = {"source": str(path), "sha256": csv_pin["sha256"], "decoded_rows": len(frame),
                          "post_2021_rows_read": int(frame.trade_date.dt.year.gt(2021).sum())}
    if frame.trade_date.duplicated().any() or not frame.trade_date.is_monotonic_increasing:
        raise RuntimeError(f"{role} has duplicate or unsorted date keys")
    values = frame.set_index("trade_date")
    if role == "regime":
        raw = values["regime"]
        names = {f"R{i}": i for i in range(1, 8)}
        normalized = raw.map(names) if pd.api.types.is_string_dtype(raw) else raw
        if not normalized.dropna().isin(range(1, 8)).all() or (raw.notna() & normalized.isna()).any():
            raise RuntimeError("Admitted regime has out-of-contract labels")
        scoped = normalized.reindex(market.sessions[:market.signal_stop])
        if scoped.isna().any():
            evidence[role]["unknown_signal_sessions"] = int(scoped.isna().sum())
        return normalized.reindex(market.sessions).fillna(0).to_numpy(dtype=np.int8)
    ret = pd.to_numeric(values["index_return"], errors="raise")
    sigma = ret.rolling(20).std(ddof=0)
    med = sigma.rolling(252).median()
    scaled = (med / sigma.clip(lower=1e-8)).clip(upper=1).reindex(market.sessions)
    evidence[role]["sigma_ready_signal_sessions"] = int(scaled.iloc[:market.signal_stop].notna().sum())
    return scaled.to_numpy()


def score_view(role, pin, market, stage, evidence, features, *, gate=None):
    """Rank scored keys from the exact frozen pool and optional signed cohort receipt."""
    if pin["status"] != "ADMITTED":
        return None
    daily = {}
    pending = []
    pending_date = None
    columns = ({"trade_date": "trade_date", "ts_code": "ts_code", "raw_score": "selected_score",
                "rank": "selected_rank"} if role == "v15" else pin["columns"])
    evidence_fields = {"out_of_score_axis_keys": 0, "excluded_outside_exact_pool": 0,
                       "evaluated_score_keys": 0, "post_purge_excluded_from_signals": 0}

    def one_day(frame, session):
        day = market.sessions.get_indexer([session])[0]
        if day < 0:
            evidence_fields["out_of_score_axis_keys"] += len(frame)
            return
        if day >= market.signal_stop:
            evidence_fields["post_purge_excluded_from_signals"] += len(frame)
            return
        if frame.ts_code.duplicated().any():
            raise RuntimeError(f"Duplicate {role} daily score key on {session}")
        symbols = market.codes.get_indexer(frame.ts_code)
        allowed = np.isin(symbols, market.pool(day))
        evidence_fields["excluded_outside_exact_pool"] += int((~allowed).sum())
        values = frame.raw_score.to_numpy(dtype=np.float64)[allowed]
        symbols = symbols[allowed]
        keep = np.isfinite(values)
        evidence_fields["evaluated_score_keys"] += int(keep.sum())
        if "rank" in frame:
            rank = frame["rank"].to_numpy(dtype=np.float64)[allowed]
            keep &= np.isfinite(rank)
            daily[day] = (symbols[keep][np.argsort(rank[keep], kind="stable")],
                          values[keep][np.argsort(rank[keep], kind="stable")])
            return
        # Gate percentiles use this frozen eligible score cohort as denominator.
        if gate:
            data = features[symbols, market.row(day)]
            score_eligible = np.flatnonzero(keep)
            if gate == "edge":
                pct = pct_rank(data[score_eligible, F["edge20"]])
                keep[score_eligible] &= np.isfinite(pct) & (pct <= .80)
            else:
                p_gap = pct_rank(data[score_eligible, F["gapdiv20"]])
                r20, id20 = data[:, F["r20"]], data[:, F["id20"]]
                ok = np.isfinite(p_gap) & np.isfinite(r20[score_eligible]) & np.isfinite(id20[score_eligible])
                ok &= ((p_gap <= .80)
                       & ~((r20[score_eligible] < 0) & (id20[score_eligible] < -.25)))
                keep[score_eligible] &= ok
        daily[day] = ranked(symbols, values, keep)

    allowed_values = pin.get("equals", {})
    for frame in project_source(f"{role}_{gate or 'frozen'}", pin, columns, stage, evidence):
        for name, value in allowed_values.items():
            frame = frame.loc[frame[name].eq(value)]
        if "train_max_exit" in frame:
            train_max = pd.to_datetime(frame["train_max_exit"], errors="raise")
            if train_max.isna().any() or train_max.ge(frame.trade_date).any():
                raise RuntimeError(f"{role} score violates causal training watermark")
        if role == "v15":
            frame = frame.loc[frame["rank"].notna()]
        for session, block in frame.groupby("trade_date", sort=False):
            if pending_date is not None and session != pending_date:
                if session < pending_date:
                    raise RuntimeError(f"{role} score input is not globally chronological")
                one_day(pd.concat(pending, ignore_index=True), pending_date)
                pending = []
            pending_date = session
            pending.append(block)
    if pending:
        one_day(pd.concat(pending, ignore_index=True), pending_date)
    evidence[f"{role}_{gate or 'frozen'}"].update(evidence_fields)
    return daily


def ranks(book, day):
    return book[day][0] if book is not None and day in book else EMPTY


def scaled(scale, day):
    return float(scale[day]) if scale is not None and np.isfinite(scale[day]) else 0.0


def single(name, book, horizon, *, state=None, weights=None, renew=False, scale=None):
    """Existing positions are settled regardless of the current new-entry route."""
    def plan(day):
        weight = 1.0 if weights is None else weights.get(int(state[day]), 0.0)
        if scale is not None:
            weight *= scaled(scale, day)
        if weight <= 0:
            return ()
        return (Line(name, 5, weight, horizon, renew, ranks(book, day)),)
    plan.funding_horizon = horizon
    return plan


def tactical_plan(core, alternative, regime, choice):
    def plan(day):
        current = regime[day]
        if current not in (3, 4):
            return ()
        if current == 3 and choice["r3"] == "DISABLED":
            return ()
        if current == 3 and choice["r3"] in ("DTOW_H5", "DTOW_H10"):
            h = int(choice["r3"].split("H")[1])
            return (Line("TC", 5, 1.0, h, False, ranks(alternative, day)),)
        return (Line("TC", 5, 1.0, 10, True, ranks(core, day)),)
    plan.funding_horizon = 10
    return plan


def portfolio_plan(confirmed, raw_regime, scale, b1, pft, core, alt, choices, exempt):
    tactic = tactical_plan(core, alt, raw_regime, choices["tc"])

    def plan(day):
        r = int(confirmed[day])
        if r not in (1, 2, 3, 4):
            return ()
        b, p, t = {1: (4, 6, 0), 2: (6, 2, 2), 3: (5, 0, 5), 4: (3, 0, 7)}[r]
        if r == 2 and choices["pft"]["route"] == "R1_ONLY":
            p = 0
        base = (b + p + t) / 10
        cap = .8 if r in (2, 3) else 1.0
        route_scale = min(cap / base, 1.0) * (1.0 if r == 1 and exempt else scaled(scale, day))
        result = []
        if b and route_scale > 0:
            result.append(Line("B1", b, b / 10 * route_scale,
                               choices["b1"]["horizon"], choices["b1"]["renew"], ranks(b1, day),
                               buy_limit=b))
        if p and route_scale > 0:
            result.append(Line("PFT", p, p / 10 * route_scale, 5, False, ranks(pft, day), buy_limit=p))
        # The Track 3 signal model itself remains disabled outside raw R3/R4.
        tc = tactic(day)
        if t and r in (3, 4) and tc and route_scale > 0:
            line = tc[0]
            result.append(Line("TC", t, t / 10 * route_scale, line.horizon, line.renew,
                               line.ranks, buy_limit=t))
        return result
    return plan
