"""Postfreeze outcome calculation on the predecessor's legal byte prefixes."""
from hashlib import sha256
import math

import numpy as np

from bound import COST, HORIZONS, calendar_maps, module_refs

CAUSES = ("VALID", "RIGHT_CENSORED_2023", "ENTRY_MISSING_OR_INVALID",
          "EXIT_MISSING_OR_INVALID", "CORPORATE_ACTION_UNRESOLVED")
GROUPS = ("H1_EVENT", "H1_CONTROL", "H2_EVENT", "H2_CONTROL", "B2_EVENT")
WORK = {}


def endpoint(ids, horizon, ro, rc, adj_o, adj_c, adj_l, conflict, present, proxy):
    """Step 2 exclusive classification; no extra D-close return is calculated."""
    n = len(present)
    ex = np.minimum(ids+horizon, n-1)
    en = np.minimum(ids+1, n-1)
    censored = ids+horizon >= n
    entry_good = (ro[en] > 0) & present[en] & (conflict[en] | (np.isfinite(adj_o[en]) & (adj_o[en] > 0)))
    exit_good = (rc[ex] > 0) & present[ex] & (conflict[ex] | (np.isfinite(adj_c[ex]) & (adj_c[ex] > 0)))
    causes = np.select([censored, ~entry_good, ~exit_good, conflict[ids] | conflict[en] | conflict[ex]],
                       [1, 2, 3, 4], default=0).astype(np.uint8)
    valid = causes == 0
    net = np.full(len(ids), np.nan)
    net[valid] = adj_c[ex[valid]] / adj_o[en[valid]] - 1. - COST
    if not np.all(np.isfinite(net[valid])):
        raise ValueError("nonfinite usable endpoint")
    mae = np.full(len(ids), np.nan)
    if horizon != 5:
        picked = np.flatnonzero(valid)
        if picked.size:
            path = adj_l[en[picked, None] + np.arange(horizon)]
            closed = np.isfinite(path).all(axis=1)
            keep = picked[closed]
            mae[keep] = np.minimum(0., np.min(path[closed], axis=1) / adj_o[en[keep]] - 1.)
    return causes, net, mae, valid & proxy[en], valid & proxy[ex]


def init(state, dates):
    inp, metrics = module_refs()
    calendar, ordinals = calendar_maps(state)
    WORK.update(cal=calendar, ordinals=ordinals, all_days=np.array(state["calendar"]), audit_dates=dates,
                n=len(state["dates"]), start_offset=len(state["calendar"])-len(state["dates"]), actions=state["actions"])
    inp.install_guard("compute")
    metrics.DATA["ordinals"] = ordinals


def evaluate(payload):
    import qa
    entry, rows, expected_sha = payload
    inp, metrics = module_refs()
    raw = inp.read_prefix(entry)
    if sha256(raw).hexdigest() != expected_sha:
        raise ValueError("Stage B native bytes no longer match Stage A")
    rec = np.frombuffer(raw, dtype=metrics.NATIVE)
    all_days = WORK["all_days"]
    idx = np.searchsorted(all_days, rec["date"])
    on = (idx < len(all_days)) & (all_days[np.minimum(idx, len(all_days)-1)] == rec["date"])
    mask = metrics.price_mask(rec) & on
    admitted, idx = rec[mask], idx[mask]
    open_raw, close_raw = admitted["open"], admitted["close"]
    close_value = close_raw.astype(float) * .01
    action_rows = WORK["actions"].get(entry["code"], [])
    f, _ = metrics.adjustments(admitted["date"], close_value, action_rows)
    positive = admitted["volume"] > 0
    chosen = idx >= WORK["start_offset"]
    where = idx[chosen] - WORK["start_offset"]
    n = WORK["n"]
    ro, rc = np.zeros(n, dtype=np.int32), np.zeros(n, dtype=np.int32)
    adj_o, adj_c, adj_l = np.full(n, np.nan), np.full(n, np.nan), np.full(n, np.nan)
    conflict, present, proxy = np.zeros(n, bool), np.zeros(n, bool), np.zeros(n, bool)
    ro[where], rc[where] = open_raw[chosen], close_raw[chosen]
    ff = f[chosen]
    adj_o[where], adj_c[where], adj_l[where] = ro[where] * .01 * ff, rc[where] * .01 * ff, admitted["low"][chosen] * .01 * ff
    conflict[where], present[where] = ~np.isfinite(ff), True
    proxy[where] = admitted["high"][chosen] == admitted["low"][chosen]
    ids = rows["d"].astype(np.int64)
    outcomes = [endpoint(ids, h, ro, rc, adj_o, adj_c, adj_l, conflict, present, proxy) for h in HORIZONS]
    audit = qa.recompute(WORK, rows, admitted, idx, f, positive, action_rows, outcomes[1])
    return (rows[["d", "daily_wy_relation", "weekly_wy_relation", "p750_bucket", "h1", "h2", "b2", "h1_known",
                  "h2_known", "b2_known", "h1_control", "h2_control"]].copy(), outcomes, audit, len(raw))


class Tally:
    def __init__(self, n, audit_count):
        # Axes are horizon, group, closed-week relation, exchange date.
        base = (len(HORIZONS), len(GROUPS), 4, n)
        self.causes = np.zeros((*base, len(CAUSES)), dtype=np.int64)
        self.net = np.zeros(base)
        self.mae = np.zeros(base)
        self.mae_count = np.zeros(base, dtype=np.int64)
        self.proxies = np.zeros((*base, 3), dtype=np.int64)
        self.ledger = np.zeros((n, 8), dtype=np.int64)
        self.wy_coverage = np.zeros((n, 4, 4), dtype=np.int64)
        self.qa = np.zeros((audit_count, len(GROUPS), 7))
        self.qa_members = 0
        self.qa_compares = 0
        self.native_bytes = 0

    def add(self, payload):
        x, horizons, audit, native_bytes = payload
        self.native_bytes += native_bytes
        self.qa_members += audit["members"]
        self.qa_compares += audit["compares"]
        self.qa += audit["control_totals"]
        ids = x["d"]
        wk = x["weekly_wy_relation"]
        self.wy_coverage[ids, x["daily_wy_relation"], wk] += 1
        groups = [x[key] == 1 for key in ("h1", "h1_control", "h2", "h2_control", "b2")]
        valid_rank = x["p750_bucket"] <= 2
        population = [np.ones(len(x), bool), *groups[:2], x["h1_known"] == 0,
                      *groups[2:4], valid_rank & (x["h2_known"] == 0), valid_rank]
        for col, mask in enumerate(population):
            self.ledger[ids[mask], col] += 1
        for j, group in enumerate(groups):
            if not np.any(group):
                continue
            for k, (cause, net, mae, entry_proxy, exit_proxy) in enumerate(horizons):
                wkg, dg = wk[group], ids[group]
                cg = cause[group]
                self.causes[k, j, wkg, dg, cg] += 1
                good = group & (cause == 0)
                self.net[k, j, wk[good], ids[good]] += net[good]
                observed = good & np.isfinite(mae)
                self.mae[k, j, wk[observed], ids[observed]] += mae[observed]
                self.mae_count[k, j, wk[observed], ids[observed]] += 1
                for i, limit in enumerate((entry_proxy, exit_proxy, entry_proxy | exit_proxy)):
                    v = good & limit
                    self.proxies[k, j, wk[v], ids[v], i] += 1

    def check(self, prior, audit_days):
        if not np.array_equal(self.ledger, prior):
            raise ValueError("Stage B did not reproduce frozen X denominator")
        represented = [prior[:, i] for i in (1, 2, 4, 5)]
        totals = self.causes.sum(axis=(2, 4))
        for k, expected in enumerate(represented):
            if not np.all(totals[:, k, :] == expected):
                raise ValueError("endpoint cause ledger did not close")
        if not (np.all(totals[:, 4] == totals[0, 4]) and np.array_equal(self.wy_coverage.sum(axis=(1, 2)), prior[:, 0])):
            raise ValueError("B2 or W/Y denominator did not close")
        if not (np.all(self.mae_count <= self.causes[..., 0]) and np.all(self.proxies[..., 2] <= self.causes[..., 0])):
            raise ValueError("MAE or proxy accounting did not close")
        observed = np.concatenate([self.causes[1].sum(axis=1), self.net[1].sum(axis=1)[:, :, None],
                                  self.proxies[1].sum(axis=1)[:, :, 2:3]], axis=-1)
        observed = observed[:, audit_days].transpose(1, 0, 2)
        if not (np.array_equal(self.qa[..., :5], observed[..., :5]) and
                np.allclose(self.qa[..., 5], observed[..., 5], rtol=2e-10, atol=2e-10) and
                np.array_equal(self.qa[..., 6], observed[..., 6])):
            raise ValueError("sampled full-cohort independent same-day T+5 recomputation failed")
        return {"status": "PASS", "denominator_failures": 0, "independent_qa_differences": 0,
                "stock_day_eligibility_and_X_checks": self.qa_compares, "independent_full_cohort_T5_members": self.qa_members,
                "independent_full_cohort_T5_group_days": len(audit_days) * len(GROUPS),
                "native_prefix_bytes_stage_b": self.native_bytes}
