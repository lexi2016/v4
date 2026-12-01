"""Frozen ACT082 strategy formulas on causal daily bars and separate weekly W/Y."""
import math

import numpy as np

NAMES = ("T01_B1_RAW", "T02_B1_PERFECT_STRICT", "T03_SUPER_B1", "T04_B2_CONFIRM", "T05_DOUBLE_GUN",
         "T06_B3_TREND_RELAY", "T07A_VIOLENT_K_GT", "T07B_VIOLENT_K_LT", "T08_NIUYINIU_START",
         "T09_PIT_FILL", "V01_TRAP_S1_REF")
UNKNOWN = 2
FIELDS = ("o", "h", "l", "c", "v", "pct", "vr5", "upper", "body", "j", "w", "y", "bbi",
          "ma5", "ma10", "ma20", "ma60")
# 0 confirmed non-event; 1 event; 2 insufficient inputs. A non-event is not inferred from a missing feature.
SEMANTICS = {
    "common":"positive-volume exchange-valid causal adjusted OHLC. D is the last observed traded bar. VR5=V/MA5(V) including D; then pct change=100*(causal C/previous traded C-1). One-price candle gives zero wick and body as ACT065A.",
    "T01":"BBI>daily W>daily Y, J<=13; complete formula required, exactly ACT081 H1.",
    "T02":"T01 with prior 30 bars D-30..D-1 having L[i] before H[k], H[k]/L[i]-1>=15%, and a C>O VR5>=1.8 bar in inclusive interval [i,k]. D: VR5<=.85, upper<=.35, abs(pct)<=3.5.",
    "T03":"D W>Y; prior 10 bars (excluding D) contain C<W and VR5>=1.3 per literal parenthetical; D VR5<=.85, C>=.98*Y, J<=0.",
    "T04":"min of finite J over preceding three bars, excluding D, as ACT065A F03; D pct>=4, V>1.25*mean(V preceding four), J<70, W>Y, upper<=.35.",
    "T05":"prior 10 contain a C>O pct>=4 VR5>=1.5 gun followed by one or more intermediate bars, no intermediate low below gun low; at least one intermediate C<O and C below gun close and V below gun volume; D C>O pct>=4 VR5>=1.3, C>=gun close, W>Y.",
    "T06":"D daily GT, closed-week GT, MA20>MA60; prior 20 bars include ACT065A raw close break C>max(H prior 20); D abs(C/W-1)<=.03, VR5<=.90, pct>=-1.5.",
    "T07A/B":"D C>O VR5>=2 pct>=5 upper<=.30 body>=.55; A daily GT, B daily LT, mutually exclusive.",
    "T08":"D MA5>MA10>MA20>MA60, previous traded bar fully observed and not that chain, D C>O pct>=2 VR5>=1.2.",
    "T09":"prior 25 have ordered high before low (1-L/H>=.15); previous traded bar not simultaneously above own W/Y; D above own W and Y, C>O pct>=3.5 VR5>=1.3.",
    "V01":"(C[D]-min trailing60 L)/(max trailing60 H-min trailing60 L)>=.75 incl D; D VR5>=2 and (C<O or upper>=.45). Zero range UNKNOWN. Contrast only.",
}


def window_known(arr, end, width):
    return end >= width and np.isfinite(arr[end-width:end]).all()


def known_values(*vals):
    return all(math.isfinite(x) for x in vals)


def rank_bucket(x):
    return 3 if not math.isfinite(x) else int(x >= 1/3) + int(x >= 2/3)


def lane_grammar(b, i, wk, *, audit=False):
    """Return 11 categorical decisions. Audit uses exhaustive interval references."""
    o, h, l, c, v, pct, vr, upper, body, j, w, y, bbi, m5, m10, m20, m60 = (b[k] for k in FIELDS)
    gt = w[i] > y[i]
    bull = c[i] > o[i]
    val = [UNKNOWN] * len(NAMES)
    raw_known = known_values(bbi[i], w[i], y[i], j[i])
    if raw_known:
        val[0] = int(bbi[i] > w[i] and gt and j[i] <= 13.)
    if (raw_known and known_values(vr[i], upper[i], pct[i]) and window_known(vr, i, 30)):
        val[1] = int(val[0] == 1 and vr[i] <= .85 and upper[i] <= .35 and abs(pct[i]) <= 3.5
                     and (ref_wave(b, i) if audit else wave(b, i)))
    if (known_values(w[i], y[i], vr[i], c[i], j[i]) and window_known(w, i, 10) and window_known(vr, i, 10)):
        val[2] = int(gt and vr[i] <= .85 and c[i] >= .98*y[i] and j[i] <= 0
                     and np.any((c[i-10:i] < w[i-10:i]) & (vr[i-10:i] >= 1.3)))
    if i >= 4:
        js = j[i-3:i]
        if known_values(pct[i], j[i], w[i], y[i], upper[i]) and np.isfinite(js).any():
            val[3] = int(np.nanmin(js) < 13 and pct[i] >= 4 and v[i] > 1.25 * np.mean(v[i-4:i])
                         and j[i] < 70 and gt and upper[i] <= .35)
    if known_values(w[i], y[i], pct[i], vr[i]) and window_known(pct, i, 10) and window_known(vr, i, 10):
        val[4] = int(bull and pct[i] >= 4 and vr[i] >= 1.3 and gt and double_gun(b, i, audit))
    if i >= 40 and wk and known_values(w[i], y[i], m20[i], m60[i], pct[i], vr[i]) and w[i] > 0:
        prerequisite = gt and wk == 1 and m20[i] > m60[i] and abs(c[i]/w[i]-1) <= .03 and vr[i] <= .90 and pct[i] >= -1.5
        if prerequisite:
            broken = any(c[k] > np.max(h[k-20:k]) for k in range(i-20,i)) if audit else np.any(b["new_high20"][i-20:i])
            val[5] = int(broken)
        else:
            val[5] = 0
    if known_values(w[i], y[i], pct[i], vr[i], upper[i], body[i]):
        impulse = bull and vr[i] >= 2 and pct[i] >= 5 and upper[i] <= .30 and body[i] >= .55
        val[6], val[7] = int(impulse and gt), int(impulse and w[i] < y[i])
    if i and known_values(m5[i], m10[i], m20[i], m60[i], m5[i-1], m10[i-1], m20[i-1], m60[i-1], pct[i], vr[i]):
        val[8] = int(m5[i] > m10[i] > m20[i] > m60[i] and not (m5[i-1] > m10[i-1] > m20[i-1] > m60[i-1])
                     and bull and pct[i] >= 2 and vr[i] >= 1.2)
    if i >= 25 and known_values(w[i], y[i], w[i-1], y[i-1], pct[i], vr[i]):
        if bull and pct[i] >= 3.5 and vr[i] >= 1.3 and c[i] > max(w[i], y[i]) and c[i-1] <= max(w[i-1], y[i-1]):
            made_pit = any(1-l[k]/h[q] >= .15 for q in range(i-25,i-1) for k in range(q+1,i)) if audit else b["prior25_pit"][i]
            val[9] = int(made_pit)
        else:
            val[9] = 0
    if i >= 59 and known_values(pct[i], vr[i], upper[i]):
        hh, ll = max(h[i-59:i+1]), min(l[i-59:i+1])
        if hh > ll:
            val[10] = int((c[i]-ll)/(hh-ll) >= .75 and vr[i]>=2 and (c[i] < o[i] or upper[i] >= .45))
    return val


def wave(b, i):
    """Ordered low-to-high wave, with an eligible volume impulse between its extrema."""
    earlier = active = math.inf
    for k in range(i-30,i):
        if b["c"][k] > b["o"][k] and b["vr5"][k] >= 1.8:
            active = min(active, earlier)
        if b["h"][k] / active - 1 >= .15:
            return True
        earlier = min(earlier, b["l"][k])
        if b["c"][k] > b["o"][k] and b["vr5"][k] >= 1.8:
            active = min(active, b["l"][k])
    return False


def ref_wave(b, i):
    for lo in range(i-30,i-1):
        for hi in range(lo+1,i):
            if b["h"][hi]/b["l"][lo]-1 >= .15 and any(
                b["c"][j] > b["o"][j] and b["vr5"][j] >= 1.8 for j in range(lo,hi+1)
            ):
                return True
    return False


def double_gun(b, i, audit):
    c, o, v, l, pct, vr = (b[k] for k in ("c", "o", "v", "l", "pct", "vr5"))
    for gun in range(i-10,i-1):
        if not (c[gun] > o[gun] and pct[gun] >= 4 and vr[gun] >= 1.5 and c[i] >= c[gun]):
            continue
        mids = slice(gun+1,i)
        if audit:
            if (all(l[j] >= l[gun] for j in range(gun+1,i))
                    and any(c[j] < min(o[j],c[gun]) and v[j] < v[gun] for j in range(gun+1,i))):
                return True
        elif np.min(l[mids]) >= l[gun] and np.any((c[mids] < np.minimum(o[mids],c[gun])) & (v[mids] < v[gun])):
            return True
    return False
