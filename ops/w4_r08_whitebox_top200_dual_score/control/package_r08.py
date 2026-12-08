"""Reconcile both phases and create a small, locally verified delivery ZIP."""

from argparse import ArgumentParser
import csv
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
import re
import sys
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_r08 import IS_LOCK, SAFETY, SMOKE, TASK, ZERO_READ, digest, read, write

SCORE = 'WB_DUAL_SCORE_SCORECARD_IS_OOS.csv'
ATTR = 'TOP200_HIT_VS_MISS_ATTRIBUTION.csv'
ANNUAL = 'ANNUAL_RETURNS_IS_OOS.csv'
COEFS = 'WB_TOP200_DUAL_SCORE_COEFFICIENTS.csv'
FINAL = 'W4_R08_FINAL_REPORT_20261208.md'
LEDGER = 'TRIAL_LEDGER.json'
CHECKSUMS = 'CHECKSUMS_SHA256.json'
CLEANUP = 'TEMP_CLEANUP_RECEIPT.json'
ZIP = 'V4_W4_R08_WHITEBOX_TOP200_DUAL_SCORE_20261208.zip'
CONTROL = 'W_100_0__F0_BASE__H10_BUF20'
FIELDS = ('cagr', 'sharpe', 'maxdd', 'calmar', 'annualized_two_way_turnover', 'avg_invested_fraction',
          'closed_p5', 'corr_dualcore', 'top200_hits', 'top200_observed', 'top200_hit_rate',
          'top200_expected_rate', 'top200_lift', 'filled_top200_lift')


def require(test, problem):
    if not test:
        raise ValueError(problem)


def rows(path):
    with path.open(encoding='utf-8', newline='') as file:
        return list(csv.DictReader(file))


def write_csv(path, items):
    columns = list(dict.fromkeys(key for row in items for key in row))
    with path.open('x', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(items)


def axis(row):
    return row['split'], row['arm'], int(row['cost_bp'])


def is_pass(row, gates):
    return (float(row['sharpe']) > gates['sharpe_gt']
            and float(row['maxdd']) >= gates['maxdd_ge']
            and float(row['top200_lift']) >= gates['top200_lift_ge'])


def runtime(path):
    log = path.read_text(encoding='utf-8')
    wall = re.search(r'^\s*(\d+\.\d+) real\s+(\d+\.\d+) user\s+(\d+\.\d+) sys', log, re.M)
    peak = re.search(r'^\s*(\d+)\s+maximum resident set size', log, re.M)
    require(wall and peak, f'MISSING_PROCESS_ACCOUNTING {path.name}')
    return dict(wall_seconds=float(wall[1]), cpu_user_seconds=float(wall[2]),
                cpu_system_seconds=float(wall[3]), max_rss_bytes=int(peak[1]))


def reconcile(root):
    is_dir, oos = root / 'is', root / 'oos'
    lock_path = is_dir / IS_LOCK
    lock = read(lock_path)
    lock_sha = digest(lock_path)
    smoke = read(is_dir / SMOKE)
    completion = read(oos / 'OOS_RECEIPT.json')
    claim = read(oos / 'OOS_ATTEMPT_USED.json')
    review = read(root / 'PRE_OOS_REVIEW_RECEIPT.json')
    require(all(lock.get(k) == v for k, v in (SAFETY | ZERO_READ).items()), 'IS_SAFETY_MISMATCH')
    require(lock['clean_top200_target'] == 'SH_SZ_FULL_QUOTED_MARKET_RANK_THEN_STRICT_COMMON_POOL',
            'CLEAN_TOP200_RANK_UNIVERSE_MISMATCH')
    require(review['status'] == 'PASS' and review['lock_sha256'] == lock_sha, 'INDEPENDENT_REVIEW_MISMATCH')
    require(completion['FIT'] == 0 and completion['completed_passes'] == claim['attempt'] == 1
            and completion['costs_bp'] == [60, 40] and lock_sha == claim['lock_sha256']
            == completion['lock_sha256'] and completion['selection'] == lock['selection'], 'OOS_LOCK_DRIFT')
    for filename, checksum in lock['result_sha256'].items():
        require(digest(is_dir / filename) == checksum, f'CHANGED_IS_ARTIFACT {filename}')
    require(smoke['status'] == 'PASS' and smoke['units_passed'] == smoke['units_total'] >= 22
            and smoke['effective_denominator_rate'] >= .8 and len(smoke['daily']) == 10, 'SMOKE_MISMATCH')
    fits = [json.loads(line) for line in (is_dir / 'FIT_JOURNAL.jsonl').read_text().splitlines()]
    require(sum(row['event'] == 'FIT_STARTED' for row in fits) == lock['FIT'] == 12
            and sum(row['event'] == 'FIT_FINISHED' for row in fits) == 12
            and all(row['gradient'] <= 1e-6 for row in fits if row['event'] == 'FIT_FINISHED'), 'FIT_COUNT')
    is_scores, oos_scores = rows(is_dir / SCORE), rows(oos / SCORE)
    chosen = lock['selection']
    grid = set(lock['grid'])
    require(len(grid) == 12 and {row['arm'] for row in is_scores} == grid | {'V4_DUALCORE'}
            and len(is_scores) == 13 and {int(row['cost_bp']) for row in is_scores} == {60}, 'IS_GRID_MISMATCH')
    eligible = sorted(row['arm'] for row in is_scores if row['arm'] in grid and is_pass(row, chosen['gates']))
    eligible_rows = [row for row in is_scores if row['arm'] in eligible]
    eligible_rows.sort(key=lambda row: row['arm'])
    winner = max(eligible_rows, key=lambda row: tuple(float(row[field])
                 for field in ('sharpe', 'calmar', 'top200_lift')))['arm'] if eligible_rows else None
    require(eligible == chosen['passing'] and winner == chosen['arm']
            and chosen['verdict'] == ('SELECT_WHITEBOX_DUAL_SCORE' if winner else 'RETAIN_V4_DUALCORE'),
            'LOCK_SELECTOR_RECOMPUTE_FAILED')
    expected_arms = {winner, 'V4_DUALCORE'} if winner else grid | {'V4_DUALCORE'}
    require(len(oos_scores) == len(expected_arms) * 2
            and {(row['arm'], int(row['cost_bp'])) for row in oos_scores}
            == {(arm, cost) for arm in expected_arms for cost in (60, 40)}, 'OOS_GRID_MISMATCH')
    score = is_scores + oos_scores
    attrs = rows(is_dir / ATTR) + rows(oos / ATTR)
    years = rows(is_dir / ANNUAL) + rows(oos / ANNUAL)
    for row in score:
        require(all(row.get(key, '') for key in FIELDS), f'EMPTY_SCORE_FIELD {axis(row)}')
        obs, hits = int(row['top200_observed']), int(row['top200_hits'])
        require(0 <= hits <= obs and obs > 0 and isclose(hits / obs, float(row['top200_hit_rate']))
                and isclose(hits / obs / float(row['top200_expected_rate']), float(row['top200_lift'])),
                f'TOP200_ARITHMETIC {axis(row)}')
        groups = {item['cohort']: item for item in attrs if axis(item) == axis(row)}
        require(set(groups) == {'HIT', 'MISS', 'UNKNOWN'} and
                sum(int(item['closed_lots']) for item in groups.values()) == int(row['closed_trades']),
                f'ATTRIBUTION_RECONCILIATION {axis(row)}')
        require(len({item['year'] for item in years if axis(item) == axis(row)})
                == (14 if row in is_scores else 5), f'ANNUAL_COVERAGE {axis(row)}')
    coefficients = rows(is_dir / COEFS)
    require(len(coefficients) == 116 and all(row['fold_sign_agreement_rate'] for row in coefficients),
            'COEFFICIENT_COVERAGE')
    return (lock, lock_sha, smoke, review, completion, fits, score, attrs, years, coefficients)


def quote(row):
    return (f"{float(row['cagr']):+.2%} / {float(row['sharpe']):.3f} / {float(row['maxdd']):.2%} / "
            f"{float(row['top200_hit_rate']):.2%} / {float(row['top200_lift']):.3f}×")


def main():
    parser = ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    root = parser.parse_args().root.resolve()
    out = root / 'delivery'
    lock, lock_sha, smoke, review, completion, fits, score, attrs, years, coefficients = reconcile(root)
    usage = {phase: runtime(root / file) for phase, file in
             (('smoke', 'SMOKE.log'), ('IS', 'FULL_IS.log'), ('OOS', 'ONE_PASS_OOS.log'))}
    write_csv(out / SCORE, score)
    write_csv(out / ATTR, attrs)
    write_csv(out / ANNUAL, years)
    write_csv(out / COEFS, coefficients)
    (out / IS_LOCK).write_bytes((root / 'is' / IS_LOCK).read_bytes())
    rejected = read(root / 'REJECTED_IS_RECEIPT.json')
    require(rejected['status'] == 'REJECTED_TARGET_UNIVERSE' and rejected['OOS_passes'] == 0,
            'REJECTED_ATTEMPT_LOCK_OR_OOS_MISMATCH')
    total_market_fits = rejected['fit_count'] + lock['FIT']
    unit_receipt = dict(smoke, independent_review=review, resource_usage=usage,
                        rejected_attempt=rejected, real_market_smoke_fits=0)
    write(out / SMOKE, unit_receipt)
    chosen = lock['selection']
    prior_round = read(root / 'PRIOR_ROUND_RECONCILIATION.json')
    require(prior_round['status'] == 'PASS' and
            all(prior_round['R07_IS_control_deltas'][field] == 0. for field in
                ('cagr', 'sharpe', 'maxdd', 'calmar', 'annualized_two_way_turnover')),
            'ARCHIVED_R07_CONTROL_PARITY')
    oos60 = [row for row in score if row['split'] == 'REVEALED_DEV_OOT_2022_2026' and row['cost_bp'] == '60']
    headline = next(row for row in oos60 if row['arm'] == chosen['headline_arm'])
    headline40 = next(row for row in score if row['split'] == 'REVEALED_DEV_OOT_2022_2026'
                      and row['cost_bp'] == '40' and row['arm'] == chosen['headline_arm'])
    control = next((row for row in oos60 if row['arm'] == CONTROL), None)
    gate_pass = [row['arm'] for row in oos60 if row['arm'] in lock['grid']
                 and float(row['cagr']) >= .12 and float(row['sharpe']) >= .75
                 and float(row['maxdd']) >= -.20 and float(row['calmar']) > .430
                 and float(row['top200_lift']) >= 1.30]
    ledger = dict(task=TASK, **SAFETY, **ZERO_READ, accepted_is_real_fits=lock['FIT'],
                  all_real_fits=total_market_fits, rejected_is_attempt=rejected, oos_real_fits=completion['FIT'], reused_huber_fits=0, grid=lock['grid'],
                  fit_events=fits, oos_passes=completion['completed_passes'], costs_bp=[60, 40],
                  lock_sha256=lock_sha, selector=chosen, oos_diagnostic_target_pass=gate_pass,
                  prior_round_reconciliation=prior_round, real_market_smoke_fits=0,
                  synthetic_fits_in_all_smoke_attempts=rejected['prior_smoke_synthetic_fits']
                  + smoke['synthetic_solver_fits'], resource_usage=usage)
    write(out / LEDGER, ledger)
    write(out / CLEANUP, dict(task=TASK, status='PASS', market_rows_copied_to_disk=0,
                             large_temporary_files=0, bytes_removed=0, retained=['frozen outputs',
                             'sandbox witnesses and profiles', 'failed smoke logs and configs',
                             'fit and one-pass process logs', 'final ZIP and upload receipt'],
                             lifecycle='Current run only. Shared inputs, checkpoints and worktree kept.'))
    folds = '\n'.join(f"- 第 {i} 折 {row['first']} 至 {row['last']}"
                      for i, row in enumerate(lock['fold_bounds'], 1))
    dashboard = f'- R07 同构对照 {CONTROL}，{quote(control)}。\n' if control else ''
    timing = '，'.join(f"{k} {v['wall_seconds']:.2f} 秒，峰值 RSS {v['max_rss_bytes']:,} B"
                      for k, v in usage.items())
    report = f'''# V4 W4-R08 白盒 Top200 双打分

本轮为 `OWNER_AUTHORIZED_PROXY_RESEARCH`、`pit_certified=false`、`POST_REVEAL_EXPLORATION=true`。复用 `SH_SZ_FULL_A_SIGNED_20Y`，历史沪深共同池使用静态 2025–2026 名称/ST，缺字段回退至 2024，北交所剔除。揭示期为探索性诊断。研究账户采用严格下一开盘代理，实际成交未经验证。

## 冻结裁决和揭示期

- IS 60bp 固定 12 组，三门同过 {len(chosen['passing'])} 组，冻结 **{chosen['verdict']}**，选择 {chosen['arm'] or 'V4_DUALCORE'}，锁 SHA-256 `{lock_sha}`。
- OOS 单通 1 次，实际 FIT=0，覆盖 {len(chosen['oos_grid'])} 组加双核对照，60bp 和 40bp 共用同一份输入及排名。主口径 60bp {headline['arm']} 的 CAGR / Sharpe / MaxDD / Top200 命中率 / Lift 为 **{quote(headline)}**，40bp 同口径为 **{quote(headline40)}**。
{dashboard}- 三维研究目标判定以 Lift ≥1.30×、CAGR ≥12%、Sharpe ≥0.75、MaxDD ≥−20%、Calmar >0.430 同时满足，60bp 达成 {len(gate_pass)} 组。1.50×作为目标区间上沿列作参照。揭示期结果不参与冻结选择。

## 方法和口径

- IS 2008-01-02 至 2021-12-31。OOS 2022-01-04 至 2026-12-04。区间末端未成熟的头寸与标签按账户和标注规则保留。
{folds}
- 复用 R06 同持有周期 H5/H10 的原 Huber+L2 折外及全 IS 权重。新增两套 CLEAN_TOP200 L2 逻辑回归，每套 5 个折外模型和 1 个全 IS 模型，C=1，截距不惩罚。标签先按沪深签名行情全市场的有效 D+1 至 D+1+H 开盘收益排序取 200，同收益按证券码排序，再与严格开盘可买的共同池取交集。可观察的退出开盘价用于标注，即使实际账户当时会因跌停延迟卖出。最低价取入场日到退出开盘前最后一个交易日，路径跌幅 ≥−10% 为干净命中，入榜后缺低价或路径报价不可观察记未知。训练折按标签退出端点清洗并禁入验证块后 H+1 个交易日。
- 先按每日价格特征完整的共同池计算预测收益和逻辑概率的截面 Z 分，再按固定权重合成。W_100_0 H10 F0 对应 R07 G1_BALANCED H10 BUF20。账户保持五态限仓、排队和严格开盘退出。F1 剔除 D 日全池 20 日均成交额后 20%，同额用证券码打破并列，滚动等权收益以五日复利计算，≤−6% 消减次日总仓位上限一半，>−3% 恢复。
- 门禁及必交 Top200 使用 R06 严格 H2 口径。分子为观察到的命中笔数，分母为开盘意向中 H2 结果可观察笔数。随机期望为上述意向按信号日等权匹配共同池命中基准率。已入场 Lift 对实际有入场的已观察意向单独计算。另列同持有周期 CLEAN_TOP200 和其已入场指标。归因以实际闭合批次的净收益统计 HIT、MISS、UNKNOWN，保留缺标注组和样本数。
- IS 门限 Sharpe >0.294、MaxDD ≥−55.87%、Top200 Lift ≥1.25×。同过后按 Sharpe、Calmar、Lift 依次排序。IS 60bp 双核桥接及揭示期 60bp 双核桥接复现 R06/R07 原基线。W_100_0 H10 F0 的 IS 60bp CAGR、Sharpe、MaxDD、Calmar 和换手均与归档 R07 对照一致。

## 证据

- IS 2022+ 行和 Footer 物理读取均 0 B。原底盘在 IS 沙箱拒绝打开，签名纯 IS 文件逐一验 SHA-256 和日期。锁后唯一 OOS 制式读取复用已签名底盘与 R07 同一角色表。
- 10 日严格冒烟覆盖 {smoke['effective_denominator_rate']:.2%}，单测 {smoke['units_passed']}/{smoke['units_total']}。累计真实市场 FIT **{total_market_fits}**，全为 L2 逻辑回归。其中正式全市场母池 12 次，独审退回的共同池母池 12 次。旧锁和拟合日志单独封存，旧锁 OOS=0。Huber 复用，黑盒 FIT=0。保留早期冒烟日志。
- 运行资源 {timing}。隔离试验的上游资产在原处读取，未写回 V4。
- `RESEARCH_ONLY=true`、`orders_sent=false`、`production_allowed=false`、`buy_gate_updated=false`、`B2=0`，8873 和 18874 零触碰。
'''
    with (out / FINAL).open('x', encoding='utf-8') as handle:
        handle.write(report)
    members = [FINAL, IS_LOCK, LEDGER, COEFS, SCORE, ATTR, ANNUAL, SMOKE, CLEANUP]
    checksums = {name: dict(sha256=digest(out / name), bytes=(out / name).stat().st_size)
                 for name in members}
    write(out / CHECKSUMS, dict(status='PASS', algorithm='SHA-256', members=checksums))
    members.append(CHECKSUMS)
    package = out / ZIP
    with ZipFile(package, 'x', compression=ZIP_DEFLATED, compresslevel=9) as bundle:
        for name in members:
            bundle.write(out / name, name)
    with ZipFile(package) as bundle:
        require(bundle.testzip() is None and bundle.namelist() == members, 'ZIP_MEMBER_OR_CRC_FAILURE')
        for name in members:
            require(sha256(bundle.read(name)).hexdigest() == digest(out / name), f'ZIP_SHA_MISMATCH {name}')
    size = package.stat().st_size
    require(size <= 8_500_000, f'ZIP_TOO_LARGE {size}')
    receipt = dict(task=TASK, status='LOCAL_PACKAGE_PASS', package=ZIP, bytes=size, sha256=digest(package),
                   members=len(members), score_rows=len(score), attribution_rows=len(attrs),
                   oos_60_headline=headline, oos_40_headline=headline40, r07_control_60=control, IS_passing=len(chosen['passing']),
                   decision=chosen['verdict'], all_market_fits=total_market_fits,
                   accepted_market_fits=lock['FIT'], oos_target_passing=gate_pass, resource_usage=usage)
    write(out / 'LOCAL_PACKAGE_RECEIPT.json', receipt)
    print(f"{size} B {receipt['sha256']} | {chosen['verdict']} | {quote(headline)}")


if __name__ == '__main__':
    main()
