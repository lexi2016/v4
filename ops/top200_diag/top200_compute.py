"""Causal portrait features, paired diagnostic reductions, and the ten-day oracle."""

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from top200_labels import BOARDS, boards_for_signal, peak_flags, positive, precision_parts

FEATURES = ("WHITE_GT_YELLOW", "C_OVER_WHITE_MINUS1", "C_OVER_YELLOW_MINUS1", "POS250",
            "RET_1D", "RET_2D", "AMP_1D", "CLV", "UP_SHADOW_RATIO", "IS_LIMIT_UP",
            "VOL_OVER_MA20", "Q_POOL_AMT20", "VCV_20", "ASYM_ILLIQ", "NR_20", "CONVEX_Z")


def ratio(num, den, where):
    return np.divide(num, den, out=np.full(num.shape, np.nan), where=where)


def derived_feature_arrays(tape, limits, signals, factors):
    close = tape.close
    opening, high, low = tape.open, tape.high, tape.low
    prior = np.full_like(close, np.nan)
    prior[1:] = close[:-1]
    prior2 = np.full_like(close, np.nan)
    prior2[2:] = close[:-2]
    current = tape.ohlc_valid & tape.volume_positive
    current_close = positive(close) & current
    one = current_close & positive(prior)
    two = current_close & positive(prior2)
    spread = high - low
    real_range = current & (spread > 0)
    clv = ratio(close - low, spread, real_range)
    clv[current & (spread == 0)] = .5
    calculated = {name: np.full(close.shape, np.nan, dtype=np.float32) for name in FEATURES[:4]}
    calculated["VOL_OVER_MA20"] = np.full(close.shape, np.nan, dtype=np.float32)
    for i in range(close.shape[1]):
        rows = np.flatnonzero(current[:, i])
        if not len(rows):
            continue
        series = pd.Series(close[rows, i])
        white = series.ewm(alpha=2 / 11, adjust=False).mean().ewm(alpha=2 / 11, adjust=False).mean().to_numpy()
        yellow = sum(series.rolling(k, min_periods=k).mean().to_numpy() for k in (14, 28, 57, 114)) / 4
        both = positive(white) & positive(yellow)
        calculated["WHITE_GT_YELLOW"][rows[both], i] = white[both] > yellow[both]
        calculated["C_OVER_WHITE_MINUS1"][rows, i] = ratio(series.to_numpy(), white, positive(white)) - 1
        calculated["C_OVER_YELLOW_MINUS1"][rows, i] = ratio(series.to_numpy(), yellow, positive(yellow)) - 1
        calculated["POS250"][rows, i] = series.rolling(250, min_periods=250).rank(method="average", pct=True)
        vol = tape.volume[rows, i]
        mean = pd.Series(vol).rolling(20, min_periods=20).mean().to_numpy()
        calculated["VOL_OVER_MA20"][rows, i] = ratio(vol, mean, positive(mean))
    calculated.update({"RET_1D": ratio(close, prior, one) - 1, "RET_2D": ratio(close, prior2, two) - 1,
                       "AMP_1D": ratio(spread, prior, one), "CLV": clv,
                       "UP_SHADOW_RATIO": ratio(high - np.maximum(opening, close), spread, real_range),
                       "IS_LIMIT_UP": limits.limit_up_feature, "Q_POOL_AMT20": signals.q_pool_amt20, **factors})
    return calculated


def finite_percentile(values, p):
    return float(np.percentile(values, p)) if len(values) else None


def stat(values):
    valid = values[np.isfinite(values)]
    return {"n": len(valid), "mean": float(valid.mean()) if len(valid) else None,
            "p25": finite_percentile(valid, 25), "median": finite_percentile(valid, 50),
            "p75": finite_percentile(valid, 75)}


@dataclass
class Accuracy:
    available_dates: int = 0
    unavailable_dates: int = 0
    selected: int = 0
    observed: int = 0
    hits: int = 0
    immature_dates: int = 0
    immature_selected: int = 0
    ranked_seats: int = 0
    paired: int = 0
    paired_hits: int = 0
    random_observed: int = 0
    random_hits: int = 0
    weighted_random_hits: float = 0.
    wins: list = field(default_factory=list)
    misses: list = field(default_factory=list)

    def add(self, picks, board, common):
        if picks is None:
            self.unavailable_dates += 1
            return
        self.available_dates += 1
        if board.status != "MATURE":
            self.immature_dates += 1
            self.immature_selected += len(picks)
            return
        self.ranked_seats += board.ranked_seats
        selected, observed, hits, pool_size, pool_hits = precision_parts(picks, board, common)
        self.selected += selected
        self.observed += observed
        self.hits += hits
        self.random_observed += pool_size
        self.random_hits += pool_hits
        if pool_size and observed:
            self.paired += observed
            self.paired_hits += hits
            self.weighted_random_hits += observed * pool_hits / pool_size
        subset = picks[board.observed[picks] & np.isfinite(board.net_returns[picks])]
        hit = board.winners[subset]
        self.wins.extend(board.net_returns[subset[hit]])
        self.misses.extend(board.net_returns[subset[~hit]])

    def row(self):
        precision = self.hits / self.observed if self.observed else None
        reference = self.weighted_random_hits / self.paired if self.paired else None
        out = {"signal_source_available_dates": self.available_dates,
               "signal_source_unavailable_dates": self.unavailable_dates,
               "signals_selected_mature": self.selected, "signals_label_observed": self.observed,
               "signals_label_unknown": self.selected - self.observed, "hits": self.hits,
               "immature_tail_dates": self.immature_dates, "immature_tail_signals": self.immature_selected,
               "effective_top200_seats": self.ranked_seats, "random_support_observed": self.random_observed,
               "random_support_hits": self.random_hits, "lift_denominator_paired_signals": self.paired,
               "weighted_expected_random_hits": self.weighted_random_hits, "lift_paired_hits": self.paired_hits,
               "precision": precision, "same_day_observed_ew_precision": reference,
               "recall": self.hits / self.ranked_seats if self.ranked_seats else None,
               "lift": self.paired_hits / self.weighted_random_hits if self.weighted_random_hits else None}
        for key, seq in (("hit", self.wins), ("miss", self.misses)):
            out[f"{key}_net_n"] = len(seq)
            out[f"{key}_net_mean"] = float(np.mean(seq)) if seq else None
            out[f"{key}_net_p5"] = finite_percentile(seq, 5)
        return out


@dataclass
class Portrait:
    positive: list = field(default_factory=list)
    negative: list = field(default_factory=list)
    effect_sum: np.ndarray = field(default_factory=lambda: np.zeros(len(FEATURES)))
    effect_n: np.ndarray = field(default_factory=lambda: np.zeros(len(FEATURES), dtype=np.int64))
    dates: int = 0

    def add(self, arrays, feature_day, winner, control):
        if not winner.any() or not control.any():
            return
        positive_values = np.column_stack([arrays[k][feature_day, winner] for k in FEATURES])
        negative_values = np.column_stack([arrays[k][feature_day, control] for k in FEATURES])
        self.positive.append(positive_values)
        self.negative.append(negative_values)
        self.dates += 1
        for i in range(len(FEATURES)):
            p = positive_values[:, i]
            n = negative_values[:, i]
            p, n = p[np.isfinite(p)], n[np.isfinite(n)]
            if len(p) and len(n) >= 2:
                scale = n.std(ddof=1)
                if scale > 0:
                    self.effect_n[i] += len(p)
                    self.effect_sum[i] += float(np.sum((p - n.mean()) / scale))

    def rows(self):
        if not self.dates:
            for key in FEATURES:
                yield {"feature": key, "matched_signal_dates": 0, "winner_n": 0,
                       "control_n": 0, "effect_size_same_day_control_sd": None, "effect_n": 0}
            return
        positive_values = np.concatenate(self.positive)
        negative_values = np.concatenate(self.negative)
        for i, key in enumerate(FEATURES):
            row = {"feature": key, "matched_signal_dates": self.dates, "effect_n": int(self.effect_n[i]),
                   "effect_size_same_day_control_sd": self.effect_sum[i] / self.effect_n[i] if self.effect_n[i] else None}
            for name, values in (("winner", positive_values), ("control", negative_values)):
                row.update({f"{name}_{k}": v for k, v in stat(values[:, i]).items()})
            yield row


def compute(tape, flags, profiles, strategies, *, split, start, stop):
    states = ("R1", "R2", "R3", "R4", "R5")
    accuracy = {(state, board, strategy): Accuracy() for state in states for board in BOARDS for strategy in strategies}
    portraits = {(state, board, lag): Portrait()
                 for state in states for board in BOARDS if board != "NOMINAL_H1_H3_ANY" for lag in (0, -1)}
    diagnostics = defaultdict(lambda: defaultdict(int))
    random_ew = defaultdict(list)
    for d in range(start, stop):
        regime = tape.regimes[d]
        common = tape.common_pool[d]
        today = boards_for_signal(d, stop, tape.codes, tape.common_pool, tape.open, tape.high, tape.close, flags)
        for label, board in today.items():
            for strategy, mapped in strategies.items():
                accuracy[regime, label, strategy].add(mapped.get(d), board, common)
        if d + 3 >= stop:
            continue
        peak_known, peaks = peak_flags(d, stop, tape.high, today["NOMINAL_H1_H3_ANY"])
        for label, board in today.items():
            suffix = diagnostics[regime, label]
            suffix["mature_signal_dates"] += 1
            suffix["top200_seats"] += board.ranked_seats
            valid = common & board.observed
            suffix["same_day_random_support_observed"] += int(valid.sum())
            suffix["same_day_random_support_hits"] += int((valid & board.winners).sum())
            executable = common & np.isfinite(board.net_returns)
            suffix["random_ew_60bp_executable_stock_observations"] += int(executable.sum())
            if executable.any():
                random_ew[regime, label].append(float(board.net_returns[executable].mean()))
            if label.startswith("NOMINAL"):
                suffix["nominal_winner_open_status_known"] += int((board.winners & ~flags.open_unknown[d + 1]
                                                                  & positive(tape.open[d + 1])).sum())
                suffix["nominal_winner_one_price_limit_up"] += int((board.winners & flags.open_blocked[d + 1]).sum())
            else:
                for metric, value, bound in (("q_pool_am20", profiles["Q_POOL_AMT20"][d], .25),
                                             ("white_yellow", profiles["WHITE_GT_YELLOW"][d], .5)):
                    valid_metric = board.winners & np.isfinite(value)
                    suffix[f"{metric}_classification_observed"] += int(valid_metric.sum())
                    suffix[f"{metric}_would_block"] += int((valid_metric & (value < bound)).sum())
                early = today["NOMINAL_H1_H3_ANY"]
                late_basis = board.winners & peak_known
                suffix["peak_20_observed"] += int(late_basis.sum())
                suffix["peak_20_not_observed"] += int((board.winners & ~peak_known).sum())
                suffix["peak_20_immature_tail"] += int(board.winners.sum()) if d + 20 >= stop else 0
                suffix["peak_day_4_no_early_nominal"] += int((late_basis & (peaks == 4) & ~early.winners).sum())
                suffix["late_peak_d5_d20_no_early_nominal"] += int((late_basis & (peaks >= 5) & ~early.winners).sum())
            if label != "NOMINAL_H1_H3_ANY":
                winner = board.winners & common
                control = valid & ~board.winners
                for offset in (0, -1):
                    portraits[regime, label, offset].add(profiles, d + offset, winner, control)
    results = [{"split": split, "regime": regime, "board": board, "strategy": strategy, **entry.row()}
               for (regime, board, strategy), entry in accuracy.items()]
    for (regime, label), row in sorted(diagnostics.items()):
        result = {"split": split, "regime": regime, "board": label, "strategy": "COMMON_POOL_DIAGNOSTICS", **row}
        benchmark = random_ew[regime, label]
        result.update(random_ew_60bp_valid_dates=len(benchmark),
                      random_ew_60bp_daily_net_mean=float(np.mean(benchmark)) if benchmark else None,
                      random_ew_60bp_daily_net_p5=finite_percentile(benchmark, 5))
        for numerator, denominator in [
            ("q_pool_am20_would_block", "q_pool_am20_classification_observed"),
            ("white_yellow_would_block", "white_yellow_classification_observed"),
            ("late_peak_d5_d20_no_early_nominal", "peak_20_observed"),
            ("nominal_winner_one_price_limit_up", "nominal_winner_open_status_known")]:
            if row.get(denominator):
                result[numerator + "_rate"] = row.get(numerator, 0) / row[denominator]
        results.append(result)
    portraits_out = [
        {"split": split, "regime": regime, "board": label, "feature_relative_to_D": offset,
         "scope": "EX_POST_OUTCOME_LABEL_PORTRAIT", **record}
        for (regime, label, offset), por in portraits.items()
        for record in por.rows()]
    return results, portraits_out


def smoke_support(tape, limits, start, stop):
    if stop - start != 10 or len(tape.days) < stop + 3:
        raise ValueError("SMOKE_TEN_SIGNAL_DAYS_OR_FOLLOW_THROUGH_MISSING")
    possible = 0
    successful = 0
    daily = []
    for d in range(start, stop):
        boards = boards_for_signal(d, len(tape.days), tape.codes, tape.common_pool, tape.open, tape.high,
                                  tape.close, limits)
        pool = tape.common_pool[d]
        expected = len(BOARDS) * int(pool.sum())
        got = sum(int((entry.observed & pool).sum()) for entry in boards.values())
        is_covered = all(entry.status == "MATURE" and entry.ranked_seats > 0 for entry in boards.values())
        daily.append({"date": str(tape.days[d]), "possible_stock_board_keys": expected,
                      "observed_stock_board_keys": got, "every_board_present": is_covered})
        possible += expected
        successful += got
    fraction = successful / possible if possible else 0
    return {"status": "PASS" if fraction >= .8 and all(day["every_board_present"] for day in daily) else "FAIL_CLOSED",
            "expected_stock_board_keys": possible, "observed_stock_board_keys": successful,
            "effective_denominator_rate": fraction, "sessions": 10, "daily": daily}
