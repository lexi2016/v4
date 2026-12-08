"""H5/H10 descriptive cohorts and univariate IS cutoff diagnostics."""
from collections import Counter

import numpy as np

from whitebox_model import INDUSTRY, industry_features

MIN_PER_CLASS = 30
TIME_BLOCKS = 5

REGIMES = ('R1', 'R2', 'R3', 'R4', 'R5')
INDUSTRY_SCOPE = 'STATIC_INDUSTRY_EXPLORATORY_ONLY'
CONTINUOUS = {
    'LIQUIDITY': ('AMT20', 'AMT20_PCT', 'ASYM_ILLIQ'),
    'STRUCTURE': ('WHITE_BIAS', 'YELLOW_BIAS', 'WHITE_BIAS_OVEREXTENSION', 'POS250', 'low60_gain', 'RESID_MOM_60'),
    'D_INDUSTRY': INDUSTRY,
    'ACTIVITY': ('RET_1D', 'RET_3D', 'RET_5D', 'VR20', 'VR60', 'AMP_1D', 'CLV',
                 'UP_SHADOW_RATIO', 'NR_20', 'VCV_20'),
}


def label_runs(returns):
    values = np.asarray(returns)
    mature = np.isfinite(values)
    wins = mature & (values >= .10)
    fails = mature & (values <= -.05)
    return mature, wins, fails


def dist(values, prefix):
    if len(values):
        q25, median, q75 = np.quantile(values, [.25, .5, .75])
    else:
        q25 = median = q75 = None
    return {f'{prefix}_feature_n': len(values), f'{prefix}_q25': q25,
            f'{prefix}_median': median, f'{prefix}_q75': q75}


def rank_profile(wins, fails):
    """Compute the tied binary empirical AUC and both directions' maximum J."""
    if not len(wins) or not len(fails):
        return None
    values, inverse = np.unique(np.r_[wins, fails], return_inverse=True)
    w = np.bincount(inverse[:len(wins)], minlength=len(values))
    f = np.bincount(inverse[len(wins):], minlength=len(values))
    c_w, c_f = np.cumsum(w), np.cumsum(f)
    pair_count = len(wins) * len(fails)
    auc = float(np.dot(w, 2 * c_f - f) / (2 * pair_count))
    signed = c_f[:-1] * len(wins) - c_w[:-1] * len(fails)
    if not len(signed):
        return (auc, 0., None)
    # Absolute KS wins. Equal KS first prefers the direction of the empirical AUC,
    # then HIGH if AUC is neutral, then the leftmost separating interval.
    low = int(np.argmin(signed))
    high = int(np.argmax(signed))
    ks_low, ks_high = max(0., -float(signed[low])), max(0., float(signed[high]))
    ks = max(ks_low, ks_high) / pair_count
    if ks == 0.:
        return (auc, ks, None)
    higher = ks_high > ks_low or (ks_high == ks_low and auc >= .5)
    ix = high if higher else low
    return (auc, ks, {'direction': 'HIGH' if higher else 'LOW',
                      'operator': '>=' if higher else '<=',
                      'is_cutoff': float(values[ix + 1] if higher else values[ix]),
                      'is_interval_low': float(values[ix]),
                      'is_interval_high': float(values[ix + 1]),
                      'is_auc_high': auc})


def apply_threshold(wins, fails, rule):
    if not len(wins) or not len(fails) or rule is None:
        return {}
    op = np.greater_equal if rule['operator'] == '>=' else np.less_equal
    win_pass = int(op(wins, rule['is_cutoff']).sum())
    fail_pass = int(op(fails, rule['is_cutoff']).sum())
    tpr, fpr = win_pass / len(wins), fail_pass / len(fails)
    return {'cutoff_win_pass_n': win_pass, 'cutoff_fail_pass_n': fail_pass, 'cutoff_tpr': tpr,
            'cutoff_fpr': fpr, 'cutoff_balanced_accuracy': (1. + tpr - fpr) / 2.,
            'cutoff_youden_j': tpr - fpr,
            'is_cutoff_direction_stable': tpr > fpr if tpr != fpr else None}


def rank_profile_no_cutoff(wins, fails):
    """OOS discrimination only. Never derive an OOS threshold or direction rule."""
    if not len(wins) or not len(fails):
        return None, None
    wins, fails = np.sort(wins), np.sort(fails)
    left = np.searchsorted(fails, wins, side='left')
    right = np.searchsorted(fails, wins, side='right')
    auc = float((left + right).mean() / (2 * len(fails)))
    support = np.union1d(wins, fails)
    ks = float(np.max(np.abs(np.searchsorted(wins, support, 'right') / len(wins)
                             - np.searchsorted(fails, support, 'right') / len(fails))))
    return auc, ks


def clustered_auc(wins, fails, win_days, fail_days, session_count):
    """Two-sample AUC influence scores with both date and contiguous-block CR1."""
    ws, fs = np.sort(wins), np.sort(fails)
    win_cdf = (np.searchsorted(fs, wins, 'left') + np.searchsorted(fs, wins, 'right')) / (2. * len(fs))
    fail_cdf = 1. - (np.searchsorted(ws, fails, 'left') + np.searchsorted(ws, fails, 'right')) / (2. * len(ws))
    auc = float(win_cdf.mean())
    score = np.bincount(win_days, weights=(win_cdf - auc) / len(ws), minlength=session_count)
    score += np.bincount(fail_days, weights=(fail_cdf - auc) / len(fs), minlength=session_count)
    dates = np.union1d(win_days, fail_days)
    axis = np.minimum(np.arange(session_count) * TIME_BLOCKS // session_count, TIME_BLOCKS - 1)
    block_w, block_f = axis[win_days], axis[fail_days]
    clusters = np.unique(axis[dates])
    block_score = np.bincount(axis, weights=score, minlength=TIME_BLOCKS)

    def cr1(parts, populated):
        return float(np.sqrt(np.dot(parts, parts) * populated / (populated - 1))) if populated > 1 else None

    date_se, block_se = cr1(score, len(dates)), cr1(block_score, len(clusters))
    row = {'auc_date_clusters': len(dates), 'auc_date_cluster_se': date_se,
           'auc_date_cluster_t_vs_half': (auc - .5) / date_se if date_se else None,
           'auc_time_block_clusters': len(clusters), 'auc_time_block_cluster_se': block_se,
           'auc_time_block_t_vs_half': (auc - .5) / block_se if block_se else None}
    signs = []
    for block in range(TIME_BLOCKS):
        w, f = wins[block_w == block], fails[block_f == block]
        a, _ = rank_profile_no_cutoff(w, f) if min(len(w), len(f)) >= MIN_PER_CLASS else (None, None)
        row.update({f'block_{block+1}_win_n': len(w), f'block_{block+1}_fail_n': len(f),
                    f'block_{block+1}_auc_high': a})
        if a is not None:
            signs.append(np.sign(a - .5))
    row['auc_informative_blocks'] = len(signs)
    row['auc_same_direction_blocks'] = int((np.asarray(signs) == np.sign(auc - .5)).sum()) if auc != .5 else 0
    return row


def discrimination(wins, fails, rules, key, is_phase, win_days, fail_days, session_count):
    if min(len(wins), len(fails)) < MIN_PER_CLASS:
        if is_phase:
            rules[key] = None
        return {'auc_high': None, 'ks': None, 'auc_separation': None,
                'contrast_status': 'CANNOT_CONFIRM_MIN_30_PER_CLASS'}
    if is_phase:
        profile = rank_profile(wins, fails)
        auc, ks, rule = profile if profile is not None else (None, None, None)
        rules[key] = rule
    else:
        auc, ks = rank_profile_no_cutoff(wins, fails)
        rule = rules[key]
    row = {'auc_high': auc, 'ks': ks, 'auc_separation': abs(auc - .5) if auc is not None else None,
           'contrast_status': 'ESTIMATED'}
    row.update(clustered_auc(wins, fails, win_days, fail_days, session_count))
    if rule is not None:
        row.update(rule, **apply_threshold(wins, fails, rule))
        is_auc = rule['is_auc_high']
        row['auc_sign_stable'] = ((auc > .5) == (is_auc > .5)
                                  if auc not in (None, .5) and is_auc != .5 else None)
        row['auc_is_direction'] = ((auc if rule['direction'] == 'HIGH' else 1. - auc)
                                   if auc is not None else None)
    return row


def cohort_metrics(returns, mature, wins, fails, select):
    valid = mature & select
    w = int((wins & select).sum())
    f = int((fails & select).sum())
    n = int(valid.sum())
    total = int(select.sum())
    subset = returns[valid]
    return {'top200_rows': total, 'outcome_valid_n': n, 'outcome_unknown_n': total - n,
            'win_big_n': w, 'fail_trap_n': f, 'neutral_n': n - w - f,
            'win_big_rate': w / n if n else None, 'fail_trap_rate': f / n if n else None,
            'win_over_win_plus_fail': w / (w + f) if w + f else None,
            'win_over_all_top200_rows': w / total if total else None,
            'fail_over_all_top200_rows': f / total if total else None,
            'neutral_rate': (n - w - f) / n if n else None,
            'positive_net_rate': float((subset > 0).mean()) if n else None,
            'mean_net_return': float(subset.mean(dtype=np.float64)) if n else None,
            'median_net_return': float(np.median(subset)) if n else None}


def category_features(stage, features, axes):
    amount = features['AMT20_PCT'][axes]
    position = features['POS250'][axes]
    white = features['WHITE_GT_YELLOW'][axes]
    quintiles = ('Q1', 'Q2', 'Q3', 'Q4', 'Q5')
    quintile_index = np.searchsorted(np.asarray([.2, .4, .6, .8], dtype=amount.dtype), amount, side='left')
    return [
        ('MARKET', 'MARKET_REGIME', stage.raw_regimes[axes[0]], REGIMES),
        ('LIQUIDITY', 'AMT20_QUINTILE',
         np.where(np.isfinite(amount), np.asarray(quintiles)[quintile_index], 'UNKNOWN'), quintiles),
        ('STRUCTURE', 'POS250_BUCKET', np.select([position < .2, position <= .6, position > .6],
                                               ['LOW', 'MID', 'HIGH'], default='UNKNOWN'), ('LOW', 'MID', 'HIGH')),
        ('STRUCTURE', 'WHITE_YELLOW', np.select([white == 1, white == 0], ['ABOVE', 'AT_OR_BELOW'],
                                               default='UNKNOWN'), ('ABOVE', 'AT_OR_BELOW')),
    ]


def industry_counts(stage, local, symbols):
    names = np.array([stage.industry.get(code, ('', None))[0] for code in stage.tape.codes], dtype=str)
    mapped = names[symbols]
    universe = Counter(zip(local[mapped != ''], mapped[mapped != '']))
    return np.fromiter((universe.get((d, name), 0) for d, name in zip(local, mapped, strict=True)), dtype=int), mapped


def category_row(base, returns, mature, wins, fails, select):
    row = dict(base, **cohort_metrics(returns, mature, wins, fails, select))
    w = row['win_big_n']
    f = row['fail_trap_n']
    row['category_share_of_win_big'] = w / base['all_win_big_n'] if base['all_win_big_n'] else None
    row['category_share_of_fail_trap'] = f / base['all_fail_trap_n'] if base['all_fail_trap_n'] else None
    return row


def matched_industry_days(local, bucket, returns, mature, wins, fails):
    left, right = (mature & (bucket == name) for name in ('RESONANCE_GE_5', 'LONE_1_2'))
    size = int(local[-1]) + 1
    n_left, n_right = (np.bincount(local[mask], minlength=size) for mask in (left, right))
    common = (n_left > 0) & (n_right > 0)
    result = {'matched_days': int(common.sum()), 'matched_resonance_n': int(n_left[common].sum()),
              'matched_lone_n': int(n_right[common].sum())}
    for name, values in [('win_big_rate', wins), ('fail_trap_rate', fails),
                         ('positive_net_rate', returns > 0), ('mean_net_return', returns)]:
        if not common.any():
            result[f'delta_{name}'] = None
            continue
        l = np.bincount(local[left], weights=values[left], minlength=size)[common] / n_left[common]
        r = np.bincount(local[right], weights=values[right], minlength=size)[common] / n_right[common]
        result[f'delta_{name}'] = float((l - r).mean())
    return result


def summarize(stage, features, outcomes, split, *, frozen=None):
    is_phase = frozen is None
    rules = {} if is_phase else frozen['rules']
    top = {} if is_phase else frozen['top10']
    local, symbols = np.where(outcomes.strict == 1)
    if not len(local):
        raise ValueError('STRICT_TOP200_EMPTY')
    axes = (local + stage.start, symbols)
    categories = category_features(stage, features, axes)
    peer_count, mapped = industry_counts(stage, local, symbols)
    bucket = np.select([peer_count == 0, peer_count <= 2, peer_count <= 4],
                       ['UNKNOWN', 'LONE_1_2', 'MID_3_4'], default='RESONANCE_GE_5')
    groups, industry_d = industry_features(stage)
    industry_axes = (axes[0], groups[symbols])
    white, position = (features[name][axes] for name in ('WHITE_BIAS', 'POS250'))
    overshoot = np.where(np.isfinite(white) & np.isfinite(position), (white > .12) & (position > .6), np.nan)
    session_count = stage.stop - stage.start
    rows, industry, leaderboard = [], [], []
    for horizon, matrix in (('H5', outcomes.h5), ('H10', outcomes.h10)):
        returns = matrix[local, symbols].astype(np.float64)
        # The reused predecessor stores outcome floats at float32 precision. The
        # native float32 thresholds preserve equality when comparing the labels.
        mature, wins, fails = label_runs(matrix[local, symbols])
        all_wins, all_fails = int(wins.sum()), int(fails.sum())
        if not all_wins or not all_fails:
            raise ValueError(f'TOP200_CLASS_DENOMINATOR_EMPTY {split} {horizon}')
        base = {'split': split, 'horizon': horizon, 'cost_bp': 60,
                'all_top200_rows': len(local), 'all_outcome_valid_n': int(mature.sum()),
                'all_win_big_n': all_wins, 'all_fail_trap_n': all_fails,
                'all_neutral_n': int(mature.sum()) - all_wins - all_fails,
                'all_outcome_unknown_n': int((~mature).sum())}
        rows.append(category_row(dict(base, row_type='COHORT_TOTAL', dimension='ALL', feature='ALL'),
                                 returns, mature, wins, fails, np.ones(len(local), dtype=bool)))
        scored = []
        for dimension, names in CONTINUOUS.items():
            for name in names:
                if name == 'WHITE_BIAS_OVEREXTENSION':
                    values = overshoot
                elif dimension == 'D_INDUSTRY':
                    values = industry_d[name][industry_axes]
                else:
                    values = features[name][axes]
                finite = np.isfinite(values)
                w, f = values[wins & finite], values[fails & finite]
                row = dict(base, row_type='CONTINUOUS', dimension=dimension, feature=name,
                           static_industry_exploratory=dimension == 'D_INDUSTRY',
                           **dist(w, 'win'), **dist(f, 'fail'),
                           win_feature_missing_n=all_wins - len(w), fail_feature_missing_n=all_fails - len(f),
                           **discrimination(w, f, rules, f'{horizon}/{name}', is_phase,
                                            local[wins & finite], local[fails & finite], session_count))
                rows.append(row)
                if dimension != 'D_INDUSTRY':
                    scored.append(row)
        mapped_peer = peer_count > 0
        w, f = peer_count[wins & mapped_peer], peer_count[fails & mapped_peer]
        peer_auc, peer_ks = rank_profile_no_cutoff(w, f) if min(len(w), len(f)) >= MIN_PER_CLASS else (None, None)
        industry.append(dict(base, cohort='TOP200_INDUSTRY_PEER_COUNT', scope=INDUSTRY_SCOPE,
                             post_outcome_feature=True, retrospective_descriptive_only=True,
                             **dist(w, 'win'), **dist(f, 'fail'), auc_high=peer_auc, ks=peer_ks))
        for dimension, name, values, levels in categories:
            known = values != 'UNKNOWN'
            for level in (*levels, 'UNKNOWN'):
                selected = values == level
                row = category_row(dict(base, row_type='CATEGORY', dimension=dimension,
                                        feature=name, category=level, post_outcome_feature=dimension == 'INDUSTRY'), returns, mature, wins, fails, selected)
                if level != 'UNKNOWN':
                    binary = selected.astype(np.uint8)
                    w, f = binary[wins & known], binary[fails & known]
                    row.update(**dist(w, 'win'), **dist(f, 'fail'),
                               win_feature_missing_n=all_wins - len(w), fail_feature_missing_n=all_fails - len(f),
                               **discrimination(w, f, rules, f'{horizon}/{name}={level}', is_phase,
                                                local[wins & known], local[fails & known], session_count))
                    # The industry count is defined after observing H2 outcomes.
                    # Its rows remain descriptive and ineligible for the headline ranking.
                    if dimension != 'INDUSTRY' and not (name == 'WHITE_YELLOW' and level != 'ABOVE'):
                        scored.append(row)
                rows.append(row)
        diagnose = {**base, 'scope': INDUSTRY_SCOPE, 'industry_map_asof':
                    next(iter(stage.industry.values()), (None, None))[1],
                    'peer_count_population': 'SAME_DAY_STRICT_H2_TOP200_INCLUDING_SELF',
                    'post_outcome_feature': True, 'retrospective_descriptive_only': True,
                    'mapped_industry_count': len(set(mapped) - {''})}
        group_rows = {}
        for level in ('LONE_1_2', 'MID_3_4', 'RESONANCE_GE_5', 'UNKNOWN'):
            row = category_row(dict(diagnose, cohort=level), returns, mature, wins, fails, bucket == level)
            group_rows[level] = row
            industry.append(row)
        left, right = group_rows['RESONANCE_GE_5'], group_rows['LONE_1_2']
        contrast_keys = ('win_big_rate', 'fail_trap_rate', 'positive_net_rate', 'mean_net_return', 'median_net_return')
        industry.append(dict(diagnose, cohort='RESONANCE_GE_5_MINUS_LONE_1_2',
                             **{f'delta_{key}': left[key] - right[key] if None not in (left[key], right[key])
                                else None for key in contrast_keys}))
        industry.append(dict(diagnose, cohort='RESONANCE_GE_5_MINUS_LONE_1_2_MATCHED_DAY',
                             **matched_industry_days(local, bucket, returns, mature, wins, fails)))
        keyed = {r['feature'] + (f"={r['category']}" if 'category' in r else ''): r for r in scored}
        if is_phase:
            nonzero = [(name, row) for name, row in keyed.items()
                       if row['auc_separation'] is not None and rules[f'{horizon}/{name}'] is not None]
            top[horizon] = [name for name, row in sorted(nonzero, key=lambda x: (-x[1]['auc_same_direction_blocks'],
                                                                                -x[1]['auc_separation'], -x[1]['ks'], x[0]))[:10]]
        for rank, name in enumerate(top[horizon], 1):
            keyed[name]['is_robust_rank'] = rank
            leaderboard.append(dict(keyed[name], is_rank=rank, feature_key=name))
    return rows, industry, leaderboard, {'rules': rules, 'top10': top}
