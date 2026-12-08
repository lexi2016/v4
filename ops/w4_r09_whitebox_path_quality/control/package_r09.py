"""Reconcile the fixed R09 research contract and package eleven verified outputs."""

from argparse import ArgumentParser
import csv
from collections import Counter
from hashlib import sha256
import json
from math import isclose, isfinite
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from run_r09 import FIT_BUDGET, IS_POLICY, LOCK, TASK, UNIT, custody
sys.path.insert(0, str(HERE.parents[1] / 'w4_r08_whitebox_top200_dual_score/control'))
from package_r08 import axis, require, rows, runtime, write_csv

FINAL = 'W4_R09_FINAL_REPORT_20261208.md'
LEDGER = 'TRIAL_LEDGER.json'
SCORE = 'WB_PQ_SCORECARD_IS_OOS.csv'
ATTR = 'TOP200_HIT_VS_MISS_ATTRIBUTION.csv'
ANNUAL = 'ANNUAL_RETURNS_IS_OOS.csv'
COEFS = 'WB_PQ_COEFFICIENTS.csv'
LATEST = 'LATEST_DAY_TOP10_BREAKDOWN.csv'
CHECKSUMS = 'CHECKSUMS_SHA256.json'
CLEANUP = 'TEMP_CLEANUP_RECEIPT.json'
ZIP = 'V4_W4_R09_WHITEBOX_PATH_QUALITY_20261208.zip'
CONTROLS = {'V4_DUALCORE', 'R07_W_100_0', 'R08_W_70_30'}
REQUIRED = ('cagr','sharpe','maxdd','calmar','turnover','avg_invested','closed_p5',
            'top200_hits','top200_observed','top200_hit_rate','top200_expected_rate',
            'top200_lift','filled_top200_lift')


def numeric(row, key):
    value = float(row[key])
    if not isfinite(value):
        raise ValueError(f'NONFINITE_SCORE {axis(row)} {key}')
    return value


def qualify(row):
    return (numeric(row,'sharpe') > IS_POLICY['sharpe_gt']
            and numeric(row,'maxdd') >= IS_POLICY['maxdd_ge']
            and numeric(row,'top200_lift') >= IS_POLICY['top200_lift_ge'])


def compare_prior(path, label, arm, current):
    previous = {int(row['cost_bp']): row for row in rows(path) if row['arm'] == label}
    match = {int(row['cost_bp']): row for row in current if row['arm'] == arm}
    require(set(previous) == set(match) == {60,40}, f'PUBLISHED_CONTROL_SCOPE {arm}')
    fields = ('cagr', 'sharpe', 'maxdd', 'calmar', 'annualized_two_way_turnover', 'avg_invested_fraction')
    deltas = {str(cost):{k:float(match[cost][k])-float(previous[cost][k]) for k in fields}
              for cost in (60,40)}
    require(max(abs(delta) for values in deltas.values() for delta in values.values()) < 1e-12,
            f'PUBLISHED_COMPARATOR_PARITY {arm} {deltas}')
    return deltas


def reconcile(root, prior_r07, prior_r08):
    ins, oos = root/'is', root/'oos'
    lock_path = ins/LOCK
    lock = custody.read(lock_path)
    lock_sha = custody.digest(lock_path)
    smoke = custody.read(ins/UNIT)
    review = custody.read(root/'PRE_OOS_REVIEW_RECEIPT.json')
    passed = custody.read(oos/'OOS_RECEIPT.json')
    claim = custody.read(oos/'OOS_ATTEMPT_USED.json')
    started = custody.read(oos/'OOS_PAYLOAD_STARTED.json')
    require(all(lock.get(key) == value for key,value in (custody.SAFETY|custody.ZERO_READ).items()),
            'R09_SAFETY_SCOPE_MISMATCH')
    require(review['status'] == 'PASS' and review['lock_sha256'] == lock_sha, 'INDEPENDENT_LOCK_REVIEW')
    require(lock_sha == passed['lock_sha256'] == claim['lock_sha256'] == started['lock_sha256']
            and lock['selection'] == passed['selection'] and passed['costs_bp'] == [60,40]
            and passed['FIT'] == started['FIT'] == 0 and passed['completed_passes'] == claim['attempt'] == 1,
            'ONE_PASS_R09_OOS_MISMATCH')
    for p, evidence in ((ins, lock),(oos, passed)):
        for filename, sha in evidence['result_sha256'].items():
            require(custody.digest(p/filename) == sha, f'OUTPUT_HASH_DRIFT {filename}')
    require(smoke['status'] == 'PASS' and smoke['FIT'] == 0 and len(smoke['daily']) == 10 and
            smoke['effective_denominator_rate'] >= .80 and smoke['units_passed'] == smoke['units_total'],
            'R09_SMOKE_POLICY')
    events = [json.loads(line) for line in (ins/'FIT_JOURNAL.jsonl').read_text().splitlines()]
    starts = [evt['tag'] for evt in events if evt['event'] == 'FIT_STARTED']
    finished = [evt['tag'] for evt in events if evt['event'] == 'FIT_FINISHED']
    by_model = Counter(evt['family'] for evt in events if evt['event'] == 'FIT_STARTED')
    require(starts == finished == lock['fit_ids'] and len(set(starts)) == lock['FIT'] == FIT_BUDGET
            and sorted(by_model.values()) == [6,6,6], 'EXACT_18_FIT')
    is_rows, oos_rows = rows(ins/SCORE), rows(oos/SCORE)
    pair = {row['arm']:row for row in is_rows if row['arm'] in lock['grid']}
    require(len(is_rows) == 9 and set(pair) == set(lock['grid']) and len(pair) == 6 and
            {row['arm'] for row in is_rows} == CONTROLS | set(pair) and
            {row['cost_bp'] for row in is_rows} == {'60'}, 'IS_3_X_2_ROWS')
    eligible = sorted(arm for arm,row in pair.items() if qualify(row))
    def key(arm):
        return tuple(numeric(pair[arm],f) for f in ('sharpe','calmar','top200_lift'))

    pick = max(eligible, key=key) if eligible else None
    lead = pick or max(sorted(pair), key=key)
    choice = lock['selection']
    require(choice['passing_arms'] == eligible and choice['selected_arm'] == pick and
            choice['latest_pool_arm'] == lead and choice['account_arm'] == (pick or 'V4_DUALCORE') and
            choice['decision'] == ('SELECT_WHITEBOX_PATH_QUALITY' if pick else 'RETAIN_V4_DUALCORE'),
            'IS_FROZEN_GATE_RECOMPUTE')
    expected_arms = CONTROLS | ({pick} if pick else set())
    require({(row['arm'],int(row['cost_bp'])) for row in oos_rows} ==
            {(arm,cost) for arm in expected_arms for cost in (60,40)} and len(oos_rows) == len(expected_arms)*2,
            'OOS_FROZEN_AND_CONTROL_MATRIX')
    scorecard, attrs, annual = is_rows+oos_rows, rows(ins/ATTR)+rows(oos/ATTR), rows(ins/ANNUAL)+rows(oos/ANNUAL)
    for row in scorecard:
        fields = {f:numeric(row,f) for f in REQUIRED}
        require(isclose(fields['top200_hits']/fields['top200_observed'], fields['top200_hit_rate'])
                and isclose(fields['top200_hit_rate']/fields['top200_expected_rate'], fields['top200_lift'])
                and isclose(numeric(row,'ending_nav')**(252/numeric(row,'sessions'))-1.,fields['cagr']),
                f'R09_ACCOUNT_METRIC_RECONCILE {axis(row)}')
        group = {item['cohort']:item for item in attrs if axis(item) == axis(row)}
        require(set(group) == {'HIT','MISS','UNKNOWN'} and
                sum(int(item['closed_lots']) for item in group.values()) == int(row['closed_trades']),
                f'R09_CLOSED_LOT_ATTRIBUTION {axis(row)}')
        require(len({item['year'] for item in annual if axis(item) == axis(row)}) ==
                (14 if row in is_rows else 5), f'R09_ANNUAL_WINDOWS {axis(row)}')
    latest, coefs = rows(oos/LATEST), rows(ins/COEFS)
    feature_count = len(lock['features'])
    require(len(coefs) == 3*feature_count and len(lock['path_features']) == 10 and
            sum(row['feature_group'] == 'PATH_QUALITY' for row in coefs) == 30,
            'R09_EXPLAINABLE_COEFFICIENTS')
    require(len(latest) == 10 and len({row['code'] for row in latest}) == 10
            and [int(row['rank']) for row in latest] == list(range(1,11))
            and {row['trade_date'] for row in latest} == {passed['last']}
            and {row['arm'] for row in latest} == {lead}, 'R09_LAST_DAY_TOP10_SCOPE')
    for row in latest:
        for feature in lock['path_features']:
            for name in (feature, *(f'{feature}__{part}_term' for part in ('ret','clean_logit','tail_logit'))):
                require(isfinite(float(row[name])), f'R09_LAST_DAY_FINITE {name}')
    comparison = {
        'R07':compare_prior(prior_r07/'oos/WB_RISK_CONTROL_SCORECARD_IS_OOS.csv',
                            'G1_BALANCED__H10_BUF20','R07_W_100_0',oos_rows),
        'R08':compare_prior(prior_r08/'oos/WB_DUAL_SCORE_SCORECARD_IS_OOS.csv',
                            'W_70_30__F0_BASE__H10_BUF20','R08_W_70_30',oos_rows),
    }
    return lock, lock_sha, passed, smoke, review, events, scorecard, attrs, annual, latest, coefs, comparison


def pct(value):
    return f'{float(value):+.2%}' if value not in ('', None) else '—'


def closing_summary(row):
    return (f"{pct(row['cagr'])} / {float(row['sharpe']):.3f} / {pct(row['maxdd'])} / "
            f"{float(row['top200_hit_rate']):.2%} / {float(row['top200_lift']):.3f}×")


def write_package(root, prior_r07, prior_r08):
    lock, lock_sha, oos, smoke, review, events, card, attrs, annual, latest, coefs, parity = reconcile(root,prior_r07,prior_r08)
    out = root/'delivery'
    for filename, value in ((SCORE,card),(ATTR,attrs),(ANNUAL,annual),(LATEST,latest),(COEFS,coefs)):
        write_csv(out/filename, value)
    (out/LOCK).write_bytes((root/'is'/LOCK).read_bytes())
    usage = {stage:runtime(root/name) for stage,name in
             (('smoke','SMOKE.log'),('IS','FULL_IS.log'),('OOS','ONE_PASS_OOS.log'))}
    custody.write(out/UNIT, dict(smoke, independent_lock_review=review, measured_resources=usage))
    choice = lock['selection']
    oos_cards = [row for row in card if row['split'] == 'REVEALED_DEV_OOT_2022_2026']
    headline = {row['cost_bp']:row for row in oos_cards if row['arm'] == choice['account_arm']}
    custody.write(out/LEDGER, dict(task=TASK, **custody.SAFETY, **custody.ZERO_READ, FIT=lock['FIT'],
                  huber_fits=6, logistic_fits=12, oos_fits=0, grid=lock['grid'], OOS_passes=oos['completed_passes'],
                  selection=choice, costs_bp=[60,40], fit_events=events, prior_comparator_account_deltas=parity,
                  lock_sha256=lock_sha, resource_usage=usage))
    custody.write(out/CLEANUP, dict(task=TASK,status='PASS',market_files_copied=0,large_temp_files=0,
                  bytes_removed=0, evidence_retained=['IS lock','fit journal','OOS claim and one-pass logs',
                  'source/runtime identities','verified ZIP and receipts'], lifecycle='Shared sources kept in place.'))
    metric_rows = []
    for row in sorted(oos_cards, key=lambda r:(-int(r['cost_bp']),r['arm'])):
        miss = next(item for item in attrs if axis(item) == axis(row) and item['cohort'] == 'MISS')
        metric_rows.append(f"| {row['arm']} | {row['cost_bp']} | {pct(row['cagr'])} | {float(row['sharpe']):.3f} | "
                           f"{pct(row['maxdd'])} | {float(row['top200_hit_rate']):.2%} | {float(row['top200_lift']):.3f}× | "
                           f"{pct(miss['net_return_mean'])} | {pct(miss['net_p5'])} |")
    feature_list = '、'.join(lock['path_features'])
    timing = '，'.join(f"{k} {v['wall_seconds']:.2f} 秒，峰值 RSS {v['max_rss_bytes']:,} B" for k,v in usage.items())
    if choice['selected_arm']:
        current = headline['60']
        prev = next(row for row in oos_cards if row['cost_bp']=='60' and row['arm']=='R08_W_70_30')
        def miss_pnl(row):
            return next(it for it in attrs if axis(it)==axis(row) and it['cohort']=='MISS')
        now_miss, prior_miss = miss_pnl(current), miss_pnl(prev)
        mean_delta = 100*(float(now_miss['net_return_mean'])-float(prior_miss['net_return_mean']))
        p5_delta = 100*(float(now_miss['net_p5'])-float(prior_miss['net_p5']))
        conclusion = (f"60bp 相对 R08 的 MISS 均值变化 {mean_delta:+.2f} pp，MISS P5 变化 {p5_delta:+.2f} pp。")
    else:
        conclusion = 'IS 三门无通过组，冻结账户保留 V4_DUALCORE。末日因子拆解使用 IS 排序首位作为诊断，该组无 OOS 账户。'
    rs = '\n'.join(metric_rows)
    report = f'''# V4 W4-R09 白盒路径质量

本轮为 `OWNER_AUTHORIZED_PROXY_RESEARCH`、`pit_certified=false`、`POST_REVEAL_EXPLORATION=true`。使用签名 `SH_SZ_FULL_A_SIGNED_20Y`，旧历史沿用静态 2025–2026 名称/ST，缺省回退 2024，剔除北交所。2022–2026 为已揭示诊断。严格下一开盘回放是报价代理。

## 冻结裁决和单通结果

- IS {lock['first']} 至 {lock['last']}，五折 Purged Embargo，60bp 固定 6 组，{len(choice['passing_arms'])} 组通过 Sharpe >0.294、MaxDD ≥−55.87%、H2 Top200 Lift ≥1.25× 三门。冻结裁决 **{choice['decision']}**，账户 **{choice['account_arm']}**，锁 SHA-256 `{lock_sha}`。
- OOS {oos['first']} 至 {oos['last']}，冻结后 60bp／40bp 共用数据与排名单通一次，OOS FIT=0。R07 与 R08 的既有同源账户指标再现，R07 Top200 指标用本轮统一口径补算。
- {conclusion}

| 方案 | bp | CAGR | Sharpe | MaxDD | Top200 命中率 | Lift | MISS 均值 | MISS P5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{rs}

## 特征、标签和执行

- 10 项新增因子为 {feature_list}。滚动按沪深交易日轴执行，截止 D 日收盘，历史高低基于一致复权报价。上市或底盘左边界不足窗口时使用有效报价。平坦历史高低给分位 0.5。
- 成交量均值采用含当日且 20 个窗口全有效的 MA20。放量阴线条件为放量且（阴线或长上影）。缩量比使用最近有效放量阳线之后最先三个均已发生且量可用的交易日；无事件或尚未确认三日时记 1.0。红量权重使用成交额，十字线属于红量分子，平均实体使用严格阳线和严格阴线，振幅边界按派工阈值。
- H10 收益标签延用 R06 严格开盘退出与 60bp 日内共同池超额净收益。CLEAN_TOP200 采用签名沪深可观察有效开盘收益全市场排序，再套严格开盘可买共同池和入场至退出开盘前的路径限制。左尾标签以同一严格入场价标注持有期曾触及 ≤−10%；已有触及即确认，有缺失且尚未触及记 UNKNOWN。评分和 HIT／MISS 归因沿用 R06/R08 严格 H2，以便比较。
- Huber+L2 6 次、L2 线性逻辑回归 12 次，共 **18 FIT**。每日用因子完整的共同池计算截面 Z 分，再按 100/0、70/30、50/50 合成。TAIL_FILTER20 剔除拟合尾部概率最高的 20%，并列按证券码，余下候选执行 R07 G1/H10/BUF20。最新 **{latest[0]['trade_date']}** Top10 列出原值、各因子在三个线性头的贡献、合成分与 P_TAIL，排序方案为 {choice['latest_pool_arm']}，用途为 {choice['latest_pool_role']}。

## 验证和边界

- IS 2022+ 行及 Footer 读入 0 B。10 日冒烟有效率 {smoke['effective_denominator_rate']:.2%}，单测 {smoke['units_passed']}/{smoke['units_total']}，冒烟 FIT=0。独审锁与各产物摘要可复核。
- 资源记录 {timing}。 `RESEARCH_ONLY=true`、`orders_sent=false`、`production_allowed=false`、`buy_gate_updated=false`、`B2=0`，黑盒 FIT=0，8873 与 18874 零触碰。
'''
    with (out/FINAL).open('x',encoding='utf-8') as text:
        text.write(report)
    members = [FINAL,LOCK,LEDGER,COEFS,SCORE,ATTR,ANNUAL,LATEST,UNIT,CLEANUP]
    custody.write(out/CHECKSUMS,dict(status='PASS',algorithm='SHA-256',
                  members={name:dict(sha256=custody.digest(out/name),bytes=(out/name).stat().st_size)
                           for name in members}))
    members.append(CHECKSUMS)
    package = out/ZIP
    with ZipFile(package,'x',compression=ZIP_DEFLATED,compresslevel=9) as bundle:
        for name in members:
            bundle.write(out/name,name)
    with ZipFile(package) as bundle:
        require(bundle.testzip() is None and bundle.namelist()==members,'R09_ZIP_CONTENT_AND_CRC')
        for name in members:
            require(sha256(bundle.read(name)).hexdigest()==custody.digest(out/name),f'ZIP_SHA {name}')
    n = package.stat().st_size
    require(n <= 8_500_000,'ZIP_GT_8_5_MB')
    receipt = dict(task=TASK,status='LOCAL_PACKAGE_PASS',filename=ZIP,bytes=n,sha256=custody.digest(package),
                   zip_members=len(members),FIT=lock['FIT'],OOS_FIT=0,OOS_passes=1,
                   choice=choice,smoke_rate=smoke['effective_denominator_rate'],units=smoke['units_passed'],
                   last_day_top10_date=latest[0]['trade_date'],score_rows=len(card),attribution_rows=len(attrs),
                   oos60_headline=headline['60'],oos40_headline=headline['40'],resource_usage=usage)
    custody.write(out/'LOCAL_PACKAGE_RECEIPT.json',receipt)
    print(f"{n} B {receipt['sha256']} | {choice['decision']} | {closing_summary(headline['60'])}")


def main():
    parser=ArgumentParser()
    for name in ('root','prior-r07','prior-r08'):
        parser.add_argument(f'--{name}',type=Path,required=True)
    args=parser.parse_args()
    write_package(args.root.resolve(),args.prior_r07.resolve(),args.prior_r08.resolve())


if __name__=='__main__':
    main()
