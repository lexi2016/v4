"""Project the current official V4 selector through the existing owner Reader."""
from collections import Counter, defaultdict
from datetime import timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import math
import sys


def dependencies(repo):
    path = repo / "verification/act083_golden_portfolio/run_act083_daily_golden_radar.py"
    spec = spec_from_file_location("act086_pinned_act083_reader", path)
    radar = module_from_spec(spec)
    spec.loader.exec_module(radar)
    return radar, radar.dependencies(repo)


def describe(row, group, bars, position, rank, weekly, flags, daily, amount, date, number):
    price_range = (bars["h"][position]-bars["l"][position])/bars["c"][position]
    return {
        "code": row.ts_code, "name": row.name if isinstance(row.name, str) else None, "D": date,
        "amount20": amount, "daily_wy_state": daily, "stock_bucket": 3 if rank is None else int(rank >= 1/3)+int(rank >= 2/3),
        "p750": rank, "flags": flags,
        "daily_J": number(bars["j"][position]), "daily_W": number(bars["w"][position]),
        "daily_Y": number(bars["y"][position]), "weekly": weekly,
        "VR5": number(bars["vr5"][position]), "tightness": number(price_range),
        "_review_group": group,
    }


def review_chart(fact):
    series = fact["_review_group"]
    return [{"date": int(x.trade_date), **{field: (float(v) if math.isfinite(v) else None)
               for field, v in (("open", x.open), ("high", x.high), ("low", x.low), ("close", x.close),
                   ("volume", x.volume), ("W", x.zge_white_line), ("Y", x.zge_yellow_line), ("J", x.J))}}
            for x in series.tail(60).itertuples(index=False)]


def features(frame, identities, sessions, today, radar, deps, np):
    _, analyze, rules, _, qualify, _ = deps
    if frame.duplicated(["trade_date", "ts_code"]).any() or not frame.trade_date.isin(sessions).all():
        raise ValueError("Canonical owner projection returned duplicate or out-of-window rows")
    close = frame[frame.trade_date == today]
    if set(close.ts_code) != identities:
        raise ValueError("Canonical D identity and price projection do not match")
    valid = np.isfinite(close["close"]) & (close["close"] > 0) & np.isfinite(close["ma60"]) & (close["ma60"] > 0)
    denom = int(valid.sum())
    numerator = int(np.count_nonzero(valid & (close["close"] > close["ma60"])))
    fraction = numerator / denom if denom else None
    bucket = 3 if fraction is None else 0 if fraction < .349120 else 1 if fraction < .554590 else 2
    week_map, weeks = radar.weekly_map(sessions, today)
    rows = {}
    skips = Counter()
    for code, original in frame.groupby("ts_code", sort=False):
        group = original.sort_values("trade_date")
        px = group[["open", "high", "low", "close"]].to_numpy(dtype=float)
        volume = group["volume"].to_numpy(dtype=float)
        traded = (np.isfinite(px).all(axis=1) & (px[:, 2] > 0) & (px[:, 2] <= np.minimum(px[:, 0], px[:, 3]))
                  & (px[:, 1] >= np.maximum(px[:, 0], px[:, 3])) & np.isfinite(volume) & (volume > 0))
        names = group.name.tolist()
        name = names[-1] if names and isinstance(names[-1], str) else None
        group = group[traded]
        days = group.trade_date.tolist()
        if not days or days[-1] != today:
            rows[code] = {"code": code, "name": name, "D": today, "amount20": None, "daily_wy_state": 0,
                          "stock_bucket": 3, "flags": [2]*11, "daily_J": None, "tightness": None,
                          "status_at_D": "NO_D_CLOSE_TRADED_BAR", "_review_group": group}
            skips["NO_D_CLOSE_TRADED_BAR"] += 1
            continue
        amount = group.amount.to_numpy(dtype=float)[-20:]
        liq = float(np.mean(amount)) if days[-20:] == sessions[-20:] and np.all(np.isfinite(amount) & (amount > 0)) else None
        b = analyze(group)
        i = len(group)-1
        c, h = b["c"], b["h"]
        n, w, y, wk = radar.weekly_facts(days, c, week_map)
        p = None
        if len(c) >= 750:
            latest = c[-750:]
            p = float((np.count_nonzero(latest<c[i])+.5*np.count_nonzero(latest==c[i]))/750.)
        b["new_high20"] = np.zeros(len(c), bool)
        if len(c) >= 21:
            highs = np.lib.stride_tricks.sliding_window_view(h, 20)
            b["new_high20"][20:] = c[20:] > np.max(highs[:-1], axis=1)
        flags = [int(v) for v in rules(b, i, wk)]
        dw, dy = b["w"][i], b["y"][i]
        relation = 0 if not np.isfinite([dw, dy]).all() else 1 if dw > dy else 2 if dw == dy else 3
        src = group.iloc[-1]
        fact = describe(src, group, b, i, p, {"rows": n, "W": w, "Y": y, "relation": wk},
                        flags, relation, liq, today, radar.number)
        fact["name"] = name
        fact["status_at_D"] = "OBSERVED_D_BAR"
        rows[code] = fact
    if set(rows) != identities:
        raise ValueError("Canonical screen does not close against all D identities")
    return rows, {"basis": "C>MA60 of all evaluable SH/SZ A rows", "numerator": numerator,
                  "denominator": denom, "fraction": fraction, "bucket": bucket,
                  "market_completed_weeks": weeks, "unusable_D_bar_count": skips["NO_D_CLOSE_TRADED_BAR"]}


def capture(repo, owner, iface, today):
    import numpy as np

    radar, deps = dependencies(repo)
    close_read = deps[0]
    sys.path.insert(0, str(owner))
    from ops.research_panel_logical import LogicalFile

    expected = {"date": today, "generation": None, "manifest": None, "anchor": None}
    observed, pins, basis = radar.meta(iface, expected)
    anchor = LogicalFile(observed)
    key_lower = int((radar.text_date(today)-timedelta(days=1250)).strftime("%Y%m%d"))
    keys, key_receipt = close_read(anchor, ["trade_date", "ts_code"], key_lower, today, radar.REFERENCE_CODES)
    maps = defaultdict(list)
    for d, c in zip(keys["trade_date"].to_pylist(), keys["ts_code"].to_pylist(), strict=True):
        maps[c].append(int(d))
    windows = {tuple(sorted(v)[-800:]) for v in maps.values()}
    if len(windows) != 1 or set(maps) != radar.REFERENCE_CODES:
        raise ValueError("Canonical session reference keys did not agree")
    sessions = list(windows.pop())
    if len(set(sessions)) != 800 or sessions[-1] != today:
        raise ValueError("Canonical market session key coverage is incomplete")
    key_table, identity_receipt = close_read(anchor, ["trade_date", "ts_code", "exchange", "market_type"], today, today)
    identity_frame = key_table.to_pandas()
    identities = set(identity_frame[identity_frame.exchange.isin(["SH", "SZ"]) &
                                    (identity_frame.market_type == "A_SHARE")].ts_code)
    if not identities:
        raise ValueError("Canonical SH/SZ A-share identity set empty")
    price_table, price_receipt = close_read(anchor, radar.COLUMNS, sessions[0], today, identities)
    if radar.meta(iface, expected) != (observed, pins, basis):
        raise ValueError("Canonical generation changed across the projection")
    frame = price_table.to_pandas()
    frame = frame[frame.exchange.isin(["SH", "SZ"]) & (frame.market_type == "A_SHARE")].copy()
    frame["trade_date"] = frame["trade_date"].astype(int)
    rows, breadth = features(frame, identities, sessions, today, radar, deps, np)
    from hashlib import sha256
    provenance = {
        "kind": "CANONICAL_V4_A_CLOSE_FEATURE_PROJECTION",
        "pins": {**pins, "session_sha256": sha256(",".join(map(str, sessions)).encode()).hexdigest(),
                 "interface_sha256": radar.sha(iface)},
        "basis": basis, "projection": {"session_keys": key_receipt, "identities": identity_receipt,
                                         "features": price_receipt},
        "warmup_session_bounds": [sessions[0], sessions[-1]], "warmup_session_count": len(sessions),
        "history_outcome_reads": 0,
    }
    return rows, breadth, provenance
