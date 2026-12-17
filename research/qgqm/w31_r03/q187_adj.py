"""
QGQM-187 Corporate Action Ledger & Exact QFQ<->Raw Affine Mapping.
100% pre-open deterministic using qfq_adjustment_input.json events (ZERO day-d open read!).
CRITICAL: qfq_forward_params bounds ex_date <= panel_asof_int (20261216 for frozen backtest,
20261217 for live 2026-12-17 selection) so future ex-dates never distort panel-frozen QFQ!
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

from q187_paths import OUT_DIR, BASE
if str(OUT_DIR) not in sys.path:
    sys.path.insert(0, str(OUT_DIR))

import q187_guard  # noqa: E402


def round_half_up_2(val: float | np.ndarray) -> float | np.ndarray:
    """Exact SSE/SZSE 0.01-CNY half-up tick rounding (1.265 -> 1.27, NOT banker rounding)."""
    if np.ndim(val) == 0:
        v = float(val)
        return float(np.floor(v * 100.0 + 0.5 + 1e-12) / 100.0) if np.isfinite(v) else float("nan")
    a = np.asarray(val, dtype=np.float64)
    return np.where(np.isfinite(a), np.floor(a * 100.0 + 0.5 + 1e-12) / 100.0, np.nan)


class AdjLedger:
    """Pre-open deterministic corporate-action ledger backed by qfq_adjustment_input.json."""

    def __init__(self, json_path: Path = q187_guard.QFQ_ADJ_JSON, panel_asof_int: int = 20261216):
        self.json_path = Path(json_path)
        self.sha256 = q187_guard.sha256_file(self.json_path)
        self.panel_asof_int = int(panel_asof_int)
        raw = json.loads(self.json_path.read_text(encoding="utf-8"))
        self.source_asof = str(raw["asof_date"]).replace("-", "")
        self.panel_asof_int = min(self.panel_asof_int, int(self.source_asof))
        self.asof_date = str(self.panel_asof_int)
        self.historical_pit_header = bool(raw.get("historical_PIT", False))
        self.convention = str(raw.get("convention", ""))

        self.events_by_sym: dict[str, list[tuple[int, float, float, float]]] = {}
        self.by_sym_date: dict[tuple[str, int], list[tuple[float, float, float]]] = {}
        syms = raw.get("symbols", {})
        for ts_code, rec in syms.items():
            evs_raw = rec.get("events", [])
            parsed: list[tuple[int, float, float, float]] = []
            for ev in evs_raw:
                ex_d = int(ev["ex_date"])
                if ex_d > self.panel_asof_int:
                    continue
                a_v = float(ev["a"])
                b_v = float(ev["b"])
                va_v = float(ev["volume_a"])
                parsed.append((ex_d, a_v, b_v, va_v))
                self.by_sym_date.setdefault((ts_code, ex_d), []).append((a_v, b_v, va_v))
            parsed.sort(key=lambda x: x[0])
            self.events_by_sym[ts_code] = parsed

    def has_symbol(self, ts_code: str) -> bool:
        return ts_code in self.events_by_sym

    def today_events(self, ts_code: str, trade_date_int: int) -> list[tuple[float, float, float]]:
        """Events taking effect at open of trade_date_int (ex_date == trade_date_int)."""
        return self.by_sym_date.get((ts_code, int(trade_date_int)), [])

    def ex_div_today(self, ts_code: str, trade_date_int: int) -> bool:
        return bool(self.by_sym_date.get((ts_code, int(trade_date_int))))

    def rights_issue_today(self, ts_code: str, trade_date_int: int) -> bool:
        evs = self.by_sym_date.get((ts_code, int(trade_date_int)), [])
        return any(b > 1e-6 for _, b, _ in evs)

    def preopen_raw_pre_close(
        self,
        ts_code: str,
        trade_date_int: int,
        prev_raw_close: float,
    ) -> float:
        """
        Pre-open exchange reference price for day d using ONLY d-1 raw_close and d-day ex_date announcement.
        ZERO read of day-d open price!
        """
        if not (np.isfinite(prev_raw_close) and prev_raw_close > 0.0):
            return float("nan")
        evs = self.today_events(ts_code, trade_date_int)
        if not evs:
            return float(prev_raw_close)
        px = float(prev_raw_close)
        for a_v, b_v, _ in evs:
            px = a_v * px + b_v
        if not (np.isfinite(px) and px > 0.0):
            return float("nan")
        return float(round_half_up_2(px))

    def qfq_forward_params(
        self,
        ts_code: str,
        trade_date_int: int,
        panel_asof_int: int | None = None,
    ) -> tuple[float, float, float]:
        """
        Compose exact QFQ forward parameters (A_gt, B_gt, V_gt) over all events with
        trade_date_int < ex_date <= panel_asof_int in ascending ex_date order:
          p_qfq = A_gt * p_raw + B_gt,  vol_qfq = V_gt * vol_raw
          p_raw = (p_qfq - B_gt) / A_gt
        """
        evs = self.events_by_sym.get(ts_code, ())
        td = int(trade_date_int)
        cap = self.panel_asof_int if panel_asof_int is None else min(self.panel_asof_int, int(panel_asof_int))
        A, B, V = 1.0, 0.0, 1.0
        for ex_d, ae, be, ve in evs:
            if td < ex_d <= cap:
                A = ae * A
                B = ae * B + be
                V = ve * V
        return A, B, V

    @staticmethod
    def qfq_to_raw(qfq_val: float, A_gt: float, B_gt: float) -> float:
        if not (np.isfinite(qfq_val) and np.isfinite(A_gt) and A_gt > 1e-9):
            return float("nan")
        return (float(qfq_val) - float(B_gt)) / float(A_gt)

    @staticmethod
    def qfq_span_to_raw(qfq_span: float, A_gt: float) -> float:
        if not (np.isfinite(qfq_span) and np.isfinite(A_gt) and A_gt > 1e-9):
            return float("nan")
        return float(qfq_span) / float(A_gt)

    def causal_split_vol_scale(self, ts_code: str, from_date_int: int, to_date_int: int) -> float:
        """
        Strictly causal split-share volume factor converting historical share counts on from_date_int
        to share basis of to_date_int using ONLY events with from_date_int < ex_date <= to_date_int.
        ZERO future ex-dates (> to_date_int) touched!
        """
        evs = self.events_by_sym.get(ts_code, ())
        fd = int(from_date_int)
        td = int(to_date_int)
        scale = 1.0
        for ex_d, _, _, ve in evs:
            if fd < ex_d <= td:
                scale *= ve
        return scale

    def apply_preopen_corp_action_to_pos(
        self,
        pos: dict,
        ts_code: str,
        trade_date_int: int,
    ) -> float:
        """
        Apply pre-open ex-dividend / stock-split / bonus accounting at open of trade_date_int
        using ONLY exchange-announced event (a, b, volume_a).
        Wealth conservation for dividend D = -b/a and split ratio S = volume_a:
          - Cash dividend credited to cash & pos['realized_dollar']: pos['shares'] * (-b / a)
          - Share count scaled: pos['shares'] *= volume_a
          - Price anchors transformed: px -> a * px + b; ATR -> a * atr
        """
        evs = self.today_events(ts_code, trade_date_int)
        if not evs:
            return 0.0
        total_cash_div = 0.0
        for a_v, b_v, va_v in evs:
            if b_v > 1e-6:
                continue
            cash_div_per_share = (-b_v / a_v) if (b_v < -1e-9 and a_v > 1e-9) else 0.0
            if cash_div_per_share > 0.0:
                total_cash_div += pos["shares"] * cash_div_per_share
            pos["shares"] *= va_v
            pos["entry"] = a_v * pos["entry"] + b_v
            pos["stop_1k"] = a_v * pos["stop_1k"] + b_v
            pos["atr14_sig"] *= a_v
            if np.isfinite(pos["keyk_high"]):
                pos["keyk_high"] = a_v * pos["keyk_high"] + b_v
            if np.isfinite(pos.get("prev_day_low_raw", float("nan"))):
                pos["prev_day_low_raw"] = a_v * pos["prev_day_low_raw"] + b_v
            if np.isfinite(pos.get("peak_high_raw", float("nan"))):
                pos["peak_high_raw"] = a_v * pos["peak_high_raw"] + b_v
        pos["realized_dollar"] += total_cash_div
        return float(total_cash_div)
