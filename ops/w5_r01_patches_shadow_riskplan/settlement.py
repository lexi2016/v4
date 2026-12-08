"""Release the registered paired comparison only after every planned cohort matures."""
from collections import Counter
import fcntl
from datetime import datetime, time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from evidence import write
from runner import sessions, stage_for, study_sessions
from shadow import ARM, BASELINE, CONTROL, ZONE, clock_status, inspect_chain, now


def release_dates(config, stamped):
    calendar = sessions(config)
    planned = study_sessions(config)
    if len(planned) < 70:
        return None, "NOOP_OFFICIAL_CALENDAR_INCOMPLETE"
    maturities = [calendar[calendar.index(day)+10] for day in planned[:60]]
    if stamped <= datetime.combine(maturities[-1], time(15), ZONE):
        return None, "NOOP_H10_EXIT_NOT_OBSERVABLE"
    return (planned[:60], maturities[-1]), "READY"


def acceptance_rows(paths, dates, contract_sha, config, entries):
    calendar = sessions(config)
    chain = inspect_chain(paths)
    snapshots = {row["entry_day"]: row for row in chain if row["kind"] == "SNAPSHOT"}
    observations = {row["entry_day"]: row for row in chain if row["kind"] == "OBSERVATION"}
    missing = []
    result = {}
    for day in dates:
        name = str(day)
        previous = calendar[calendar.index(day)-1]
        row = snapshots.get(name)
        outcome = observations.get(name)
        if (not row or row["status"] != "FROZEN_PROSPECTIVE" or not outcome
                or row["scope"] != ("ENTRY" if day in entries else "BUFFER_SUPPORT")
                or row["contract_sha256"] != contract_sha or outcome["contract_sha256"] != contract_sha
                or outcome["frozen_record_id"] != row["record_id"] or row["signal_day"] != str(previous)
                or clock_status(datetime.fromisoformat(row["signal_frozen_at"]), day, previous) != "FROZEN_PROSPECTIVE"):
            missing.append(name)
            continue
        result[row["signal_day"]] = row
    return result, missing


def account_plans(stage, frozen_rows):
    positions = {str(code): i for i, code in enumerate(stage.tape.codes)}
    ranks, intents, weights = [], [], []
    for d in range(stage.start, stage.stop):
        row = frozen_rows.get(str(stage.tape.days[d]))
        if row is None:
            ranks.append(((), frozenset()))
            intents.append(((), ()))
            weights.append((None, None))
            continue
        pq = row["legs"][ARM]
        scope = row["scope"]
        ranks.append((tuple(positions[c] for c in pq["candidate_codes"]) if scope == "ENTRY" else (),
                      frozenset(positions[c] for c in pq["buffer_top20pct_codes"])))
        incumbent = row["legs"][BASELINE]
        intents.append(tuple(tuple(positions[c] for c in incumbent[leg]["candidate_codes"])
                             for leg in ("B1", "PFT")) if scope == "ENTRY" else ((), ()))
        weights.append(tuple(incumbent[leg]["target_weight_per_ticket"] if incumbent[leg]["candidate_codes"]
                             else None for leg in ("B1", "PFT")) if scope == "ENTRY" else (None, None))
    return ranks, intents, weights


def metrics(stage, ranks, intents, weights, planned):
    from evaluation import score
    from r07_account import replay_control
    from r07_pipeline import compare_baseline
    from whitebox_data import board

    result = {}
    boards = SimpleNamespace(strict=np.stack([board(stage, d, strict=True)
                                               for d in range(stage.start, stage.stop)]))
    entry_dates = set(map(str, planned))
    for cost in (60, 40):
        baseline = compare_baseline(stage, intents, weights, cost)
        pq = replay_control(stage, CONTROL, cost, ranks)
        arms = {ARM: pq, BASELINE: baseline}
        account_values = {}
        for arm, book in arms.items():
            rows = [x for x in book.daily if x["trade_date"] in entry_dates]
            annual_vol = float(np.std([x["daily_return"] for x in rows], ddof=1)*np.sqrt(252))
            card = score(stage, boards, book, baseline, "PROSPECTIVE_60", arm, cost)
            account_values[arm] = {
                "avg_invested": float(np.mean([x["holdings_value"]/x["nav"] for x in rows])),
                "ann_vol": annual_vol, "lots_left_at_h10_boundary": sum(event.get("entry_date") is not None and
                    event.get("exit_date") is None for event in book.trades),
                "execution_status": dict(Counter(e["status"] for e in book.trades)),
                **{k: card[k] for k in ("top200_observed", "top200_hit_rate", "top200_lift")},
            }
        paired = [{"trade_date": a["trade_date"], "pq_return": a["daily_return"],
                   "dualcore_return": b["daily_return"], "same_capital_daily_spread": a["daily_return"]-b["daily_return"]}
                  for a, b in zip(pq.daily, baseline.daily, strict=True) if a["trade_date"] in entry_dates]
        left, right = zip(*[(a["pq_return"], a["dualcore_return"]) for a in paired], strict=True)
        corr = float(np.corrcoef(left, right)[0,1]) if np.std(left) and np.std(right) else None
        result[str(cost)] = {"arms": account_values, "corr_vs_dualcore": corr,
                             "same_capital_daily_spread": paired}
    return result


def settle(config, market, adapters, frozen, contract_sha, ledger, output):
    canonical_path = Path(ledger) / "_settlement" / "REVEAL.json"
    if output is not None and Path(output).resolve() != canonical_path.resolve():
        raise ValueError("SETTLEMENT_FIXED_OUTPUT_PATH")
    canonical_path.parent.mkdir(parents=True, exist_ok=True)
    with (canonical_path.parent / ".reveal.lock").open("ab") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return reveal(config, market, adapters, contract_sha, ledger, canonical_path)


def reveal(config, market, adapters, contract_sha, ledger, output):
    if output.exists():
        if not output.is_file():
            raise ValueError("SETTLEMENT_OUTPUT_INVALID")
        return {"status": "NOOP_OUTPUT_ALREADY_EXISTS", "FIT": 0}
    scope, status = release_dates(config, now())
    if scope is None:
        return {"status": status, "FIT": 0}
    dates, mature = scope
    all_days = study_sessions(config)[:70]
    rows, gaps = acceptance_rows(ledger, all_days, contract_sha, config, set(dates))
    if gaps:
        result = {"status": "WINDOW_INTEGRITY_INCOMPLETE", "FIT": 0, "dates_missing_or_invalid": gaps}
        write(output, result)
        return result
    stage, _, ids = stage_for(config, market, adapters, include_open=True)
    days = stage.tape.days.astype(str).tolist()
    if str(mature) not in days:
        return {"status": "NOOP_MATURITY_QUOTE_NOT_AVAILABLE", "FIT": 0}
    verified = [x["receipt_sha256"] for x in ids]
    if any(row["input_sha256"] != verified[:len(row["input_sha256"])] for row in rows.values()):
        raise ValueError("SEALED_INPUT_VINTAGE_MISMATCH")
    stage.start, stage.stop = days.index(min(rows)), days.index(str(mature))+1
    values = metrics(stage, *account_plans(stage, rows), dates)
    result = {"status": "ONE_PROSPECTIVE_REVEAL_COMPLETE", "FIT": 0, "contracts_sha256": contract_sha,
              "observation_start": str(dates[0]), "observation_end": str(dates[-1]),
              "scheduled_latest_h10_exit": str(mature), "costs": values}
    write(output, result)
    return result
