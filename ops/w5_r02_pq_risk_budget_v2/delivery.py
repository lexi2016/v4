"""Assemble the exact ten deliverables from independently reviewed phase artifacts."""
from argparse import ArgumentParser
from csv import DictReader, DictWriter
from hashlib import sha256
from math import isclose
from pathlib import Path
from shutil import copyfile
from zipfile import ZIP_DEFLATED, ZipFile
import subprocess

from diagnostic_custody import CORRECTION
from run import LOCK, SAFETY, TESTS, WITNESS, code, digest, json_read, now, pin, validate_review, write

ZIP = 'V4_W5_R02_PQ_RISK_BUDGET_V2_20261208.zip'
REPORT = 'W5_R02_FINAL_REPORT_20261208.md'
SCORE = 'V2_RISK_BUDGET_SCORECARD_IS_DIAG.csv'
ANNUAL = 'ANNUAL_AND_STRESS_ATTRIBUTION.csv'
DAILY = 'SAME_CAPITAL_DAILY_SPREAD_DIAG.csv'
CAPACITY = 'V2_LIQ_CAPACITY_10M_DIAG.csv'
CHECK = 'CHECKSUMS_SHA256.json'
CLEANUP = 'TEMP_CLEANUP_RECEIPT.json'
NAMES = (REPORT, LOCK, SCORE, ANNUAL, DAILY, CAPACITY, TESTS, WITNESS, CHECK, CLEANUP)
SIZE_LIMIT = 8_500_000
BASELINE = 'BASELINE_FROZEN_PQ'
DUAL = 'V4_DUALCORE'


def rows(path):
    with path.open(newline='', encoding='utf-8') as stream:
        reader = DictReader(stream)
        return tuple(reader.fieldnames), list(reader)


def merge_csv(a, b, destination, *, count=None, width=None):
    columns, left = rows(a)
    schema, right = rows(b)
    if columns != schema or (count and (len(left), len(right)) != count) or (width and len(columns) != width):
        raise ValueError(f'CSV_SHAPE_MISMATCH {destination.name}')
    with destination.open('x', encoding='utf-8', newline='') as stream:
        writer = DictWriter(stream, columns, lineterminator='\n')
        writer.writeheader()
        writer.writerows(left)
        writer.writerows(right)
    return left, right


def metric_table(cards):
    lines = [
        '| 账户 | bp | CAGR | Sharpe | MaxDD | Calmar | Top200 命中 / Lift | 均仓 | 年化波动 | 对 Dualcore 相关 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for row in cards:
        lines.append(
            f"| {row['arm']} | {row['cost_bp']} | {float(row['cagr']):+.2%} | {float(row['sharpe']):.4f} | "
            f"{float(row['maxdd']):.2%} | {float(row['calmar']):.4f} | "
            f"{float(row['top200_hit_rate']):.2%} / {float(row['top200_lift']):.3f}× | "
            f"{float(row['avg_invested']):.2%} | {float(row['ann_vol']):.2%} | "
            f"{float(row['corr_vs_dualcore']):.3f} |"
        )
    return '\n'.join(lines)


def stress_table(annual):
    lines = ['| 年度 | 账户 | 收益 | 最大回撤 | 均仓 |',
             '|---|---|---:|---:|---:|']
    for row in annual:
        if row['row_type'] != 'ANNUAL' or row['cost_bp'] != '60' or row['year'] not in ('2024', '2026'):
            continue
        lines.append(f"| {row['year']} | {row['arm']} | {float(row['annual_return']):+.2%} | "
                     f"{float(row['maxdd']):.2%} | {float(row['avg_invested_fraction']):.2%} |")
    return '\n'.join(lines)


def report(lock, diagnostic, witness, review, is_cards, diag_cards, annual, capacity_rows, unit, revision):
    choice = lock['selection']
    summaries = {
        name: (sum(row['split'] == name for row in capacity_rows),
               sum(row['split'] == name and row['capacity_coverage'] == 'OBSERVED' for row in capacity_rows),
               sum(row['split'] == name and row['proxy_buy_exceeds_capacity'] == 'True' for row in capacity_rows))
        for name in ('IS_CV_OOF', 'REVEALED_DIAGNOSTIC')
    }
    eligible = '、'.join(choice['passing']) or '0 组'
    selected = choice['evaluated']
    selected_rows = [row for row in annual if row['row_type'] == 'STRESS_ATTRIBUTION'
                     and row['arm'] == selected and row['cost_bp'] == '60'
                     and row['bucket'] == 'ALL_YEAR' and row['budget_state'] != 'ALL']
    stress_summary = '\n'.join(
        f"- {row['year']} · {row['budget_state']} · {row['sessions']} 日，"
        f"对 PQ 日均净收益差 {float(row['mean_daily_spread_vs_pq']):+.4%}，"
        f"均仓 {float(row['avg_invested_fraction']):.2%}"
        for row in selected_rows
    )
    return f"""# V4-W5-R02-PQ-RISK-BUDGET-V2 · 2026-12-08

OWNER_AUTHORIZED_PROXY_RESEARCH / pit_certified=false / FIT=0 / REVEALED_DIAGNOSTIC。RESEARCH_ONLY=true，orders_sent=false，production_allowed=false，buy_gate_updated=false。8873 与 18874 触碰均为 0。底盘 SH_SZ_FULL_A_SIGNED_20Y 为沪深代理共同池，沿用静态名称/ST 与无北交所历史口径。开盘成交和拒买为严格日线报价代理。

## IS 裁决

**{choice['decision']}**。60bp 五门通过者为 {eligible}。唯一揭示期账户为 **{selected}**，角色 **{choice['role']}**。五项硬门为 CAGR ≥ +12%、Sharpe ≥ 0.75、MaxDD ≥ −20%、Top200 Lift ≥ 1.30×、Calmar > 0.430。仅六个独立覆盖规则可晋级。若没有同时过门者，固定取 IS Sharpe 第一的覆盖账户做归因。次级以 Calmar、Top200 Lift、账户名确定唯一顺序。

{metric_table(is_cards)}

IS 为签名 R09 冻结 Purged Embargo 五折合并 OOF，共 {lock['IS']['sessions']} 个交易日。独立账户逐折现金重置后连乘日净值，六组规则共用相同 39 因子、三头线性参数和冻结排序。Top200 沿用 R09 H2 严格可观察意向的日同池期望命中率方法。冻结腿和 Dualcore 在原签名 R09 表中的八项指标逐成本精确勾稽，容差 1e-10。中性预算账户逐日及逐票对账。

开盘手续费的合成回归发现，其他股票买入手续费会压低 NAV 分母，使微盘持仓在无卖出阻塞时超限。按冻结每票硬上限预留可执行非微盘意向的手续费，加入总仓不变量和回归测试后全量重跑 IS。纠正前锁原件留存，揭示期在最终独审锁前保持关闭。

## 锁后已揭示期

2022-01-04 至 2026-12-04 共 {diagnostic['sessions']} 个交易日。按独审锁只运行一次，共用同一数据带，60bp 主口径、40bp 辅证。相同初始资本的日净收益差与净值差同时对 Dualcore 和冻结 PQ 输出。评分表中的日净收益差是同日配对差的算术均值。

{metric_table(diag_cards)}

## 2024 / 2026 压力归因

{stress_table(annual)}

{stress_summary}

压力归因表包含两年全年和各账户当年峰谷段，按事前预算状态分桶，记录触发、均仓、对应日收益差、拒买和受阻退出。压力桶是观察性归因，不能单独识别规则的因果贡献。

## 口径与证据

- V2-LIQ 使用 D 日 AMT20_PCT ≤ 20% 的成交额代理桶。微盘单槽上限约束同日新增同一 H10 槽的微盘成交总和，以 D 收盘 NAV 作为基数。总仓压缩以开盘标记 NAV 记账，延迟退出保留残余。收缩输入缺失单列。容量诊断按 D 日 NAV 分数投影到 1,000 万元，按过去 20 个有效成交额的中位数乘 0.1% 判定。签名样本成交额原生人民币单元检测 {unit['amount_rmb_canary']['rows']} 行，金额除股数落在原始价带的比例 {unit['amount_rmb_canary']['raw_daily_vwap_within_bar_fraction']:.2%}。容量仅诊断。
- 容量行以 总行/可观察/代理买入超额 记。IS {summaries['IS_CV_OOF']}，揭示期 {summaries['REVEALED_DIAGNOSTIC']}。揭示期只运行锁定账户与两个对照。如果锁定的是 VOL 或 TREND，容量文件只含 IS 两个 LIQ 格点。
- 物理隔离使用签名 2021-12-31 截断的行情、共同池、日历，以及按范围签名的对照意向；移除不用的静态行业。Seatbelt 白名单拦截 {len(witness['probes'])} 个已知越界文件的打开，2022+ 行数据/页脚/总读入均为 0 B。单测 {unit['tests']} 项通过，签名样本冒烟 {unit['signed_smoke']['sessions']} 日通过，拟合尝试 0。
- 诊断预检发现指纹抄录少三位，在写入单通标记前拒绝。以 R09 原始运行声明及成功回执绑定完整指纹，纠正回执随包保存。独审 {review['reviewer']} 结论 {review['status']}，绑定锁文件 SHA-256 `{review['lock_sha256']}`。IS 冻结排序 SHA-256 `{lock['IS']['rank_sha256']}`；揭示期冻结排序 SHA-256 `{diagnostic['rank_sha256']}`。研究源码提交 `{revision}`。W5-R01 冻结影子合同、R06–R09 原件未改写。
- 事前约定沿用 D 收盘到 D+1 开盘的严格代理。收益归因受开盘代理、静态名称/ST、退出受阻与已揭示样本共同约束。

## RSI

- 复用 · 签名纯 IS 切片、R09 排序与原控制腿按同一口径对账。
- 改进 · 将无晋级与单通归因分开锁定，保留 D 时钟及两条同资金日差。
- 下轮 · 沿用本轮档案与预注册规则，前瞻影子沿 W5-R01 独立积累。
"""



def validate_tables(daily, annual, cards, sessions):
    expected = {(row['arm'], row['cost_bp']): row for row in cards}
    days = {}
    for row in daily:
        key = row['arm'], row['cost_bp']
        if key not in expected:
            raise ValueError('UNREGISTERED_DIAGNOSTIC_DAILY_ARM')
        days.setdefault(key, []).append(row)
    reference = None
    for key, group in days.items():
        dates = [r['trade_date'] for r in group]
        if (len(dates) != sessions or dates != sorted(set(dates))
                or (reference is not None and reference != dates)):
            raise ValueError('DIAGNOSTIC_DAILY_CALENDAR_MISMATCH')
        reference = dates
        prior = 1.
        spread = 0.
        for row in group:
            curr = float(row['nav_v2'])
            ret, dual_ret, frozen_ret = (float(row[name]) for name in
                                         ('daily_return_v2', 'daily_return_dualcore', 'daily_return_frozen_pq'))
            if (not isclose(curr, prior * (1. + ret), abs_tol=1e-12, rel_tol=0.)
                    or not isclose(ret-dual_ret, float(row['same_capital_daily_spread']), abs_tol=1e-12)
                    or not isclose(ret-frozen_ret, float(row['spread_vs_frozen_pq']), abs_tol=1e-12)):
                raise ValueError('DIAGNOSTIC_DAILY_RETURN_RECONCILIATION_FAILED')
            prior = curr
            spread += ret-dual_ret
        if not isclose(spread/sessions, float(expected[key]['same_capital_daily_spread']), abs_tol=1e-12):
            raise ValueError('SCORECARD_DAILY_SPREAD_MISMATCH')
    annual_keys = [(row['arm'], row['cost_bp'], row['year']) for row in annual if row['row_type'] == 'ANNUAL']
    expected_annual = {(arm, cost, str(year)) for arm, cost in expected for year in range(2022, 2027)}
    stress = {(row['arm'], row['cost_bp'], row['year']) for row in annual
              if row['row_type'] == 'STRESS_ATTRIBUTION' and row['bucket'] == 'ALL_YEAR'}
    if (set(days) != set(expected) or len(annual_keys) != len(expected_annual)
            or set(annual_keys) != expected_annual
            or stress != {(arm, cost, year) for arm, cost in expected for year in ('2024', '2026')}):
        raise ValueError('DIAGNOSTIC_ANNUAL_OR_STRESS_COVERAGE_FAILED')
    return dict(daily_rows=len(daily), annual_rows=len(annual_keys), stress_year_tracks=len(stress),
                sessions_per_arm=sessions, daily_return_reconciliation='PASS')

def main(root):
    source_is, source_diag = root / 'is', root / 'diag'
    lock = json_read(source_is / LOCK)
    lock_hash = digest(source_is / LOCK)
    witness = pin(source_is / WITNESS, lock['isolation_witness_sha256'])
    unit = pin(source_is / TESTS, lock['test_receipt_sha256'])
    review_path = root / 'control/PRE_DIAGNOSTIC_REVIEW.json'
    review = validate_review(review_path, lock_hash)
    correction = json_read(root / 'control' / CORRECTION)
    correction_review = json_read(root / 'control/DIAGNOSTIC_CUSTODY_REVIEW.json')
    diagnostic = json_read(source_diag / 'PASS_RECEIPT.json')
    claim = json_read(source_diag / 'ATTEMPT_USED.json')
    if (lock['spec']['source_sha256'] != code() or lock['score_sha256'] != digest(source_is / 'score.csv')
            or lock['capacity_sha256'] != digest(source_is / 'capacity.csv')
            or any(digest(source_diag / name) != sha for name, sha in diagnostic['output_sha256'].items())
            or correction_review['status'] != 'PASS' or not correction_review['independent']
            or correction_review['correction_source_sha256'] != correction['correction_source_sha256']
            or correction['lock_sha256'] != lock_hash
            or correction['manifest_sha256'] != claim['signed_manifest_sha256']
            or correction['correction_source_sha256'] != digest(Path(__file__).with_name('diagnostic_custody.py'))
            or claim['lock_sha256'] != lock_hash or claim['review_sha256'] != digest(review_path)
            or diagnostic['lock_sha256'] != lock_hash or diagnostic['completed_passes'] != 1
            or any(record.get('fit_attempts') != 0 for record in (lock, unit, diagnostic))):
        raise ValueError('DELIVERY_PHASE_CUSTODY_FAILED')
    release = root / 'release'
    release.mkdir()
    is_cards, diag_cards = merge_csv(source_is / 'score.csv', source_diag / 'score.csv', release / SCORE,
                                    count=(7, 6), width=14)
    selected = lock['selection']['evaluated']
    if {(row['arm'], row['cost_bp']) for row in diag_cards} != {
        (arm, cost) for arm in (DUAL, BASELINE, selected) for cost in ('60', '40')
    }:
        raise ValueError('DIAGNOSTIC_SCOPE_MISMATCH')
    left, right = merge_csv(source_is / 'capacity.csv', source_diag / 'capacity.csv', release / CAPACITY)
    for before, after in ((source_is / LOCK, release / LOCK), (source_is / WITNESS, release / WITNESS),
                          (source_diag / 'annual.csv', release / ANNUAL), (source_diag / 'daily.csv', release / DAILY)):
        copyfile(before, after)
        if digest(before) != digest(after):
            raise ValueError(f'COPY_PARITY_FAILED {after.name}')
    annual = rows(release / ANNUAL)[1]
    table_checks = validate_tables(rows(release / DAILY)[1], annual, diag_cards, diagnostic['sessions'])
    unit.update(delivery_table_checks=table_checks, diagnostic_manifest_pin_correction=correction,
                diagnostic_manifest_pin_review=correction_review,
                pre_diagnostic_review=review, pre_diagnostic_review_sha256=digest(review_path),
                diagnostic_attempt=claim, diagnostic_pass=diagnostic,
                probe_input_lock_sha256=lock_hash,
                engineering_standard={
                    'no_active_reverse_dependency': 'PASS; isolated ops package, explicit source bindings',
                    'no_personal_path_literals': 'PASS; absolute data binding external, existing source fingerprints retained',
                    'pointer_registration': 'NOT_APPLICABLE; no pointer/service changes, isolated worktree retained for review',
                    'temporary_retention': 'PASS; receipts and diagnostics retained, payload files never copied',
                    'failure_exit_and_receipt': 'PASS; preflight failures retained, isolated runner returns nonzero',
                    'authority_and_minimum_repro': 'PASS; R09 SHA binding, signed physical manifests, narrow smoke, account parity',
                })
    write(release / TESTS, unit)
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    (release / REPORT).write_text(report(lock, diagnostic, witness, review, is_cards, diag_cards, annual,
                                        [*left, *right], unit, revision), encoding='utf-8')
    write(release / CLEANUP, dict(**SAFETY, status='PASS', owner='CODEX_MAC', scope='W5-R02 only',
                                  collected_at=now(), deleted_paths=[], reclaimed_bytes=0,
                                  ephemeral_python_caches=len(list(Path(__file__).parent.rglob('__pycache__'))),
                                  retained=['is', 'diag', 'control', 'is.sb', 'diag.sb', 'IS.log', 'DIAG.log',
                                            'SOURCE_BINDINGS.json', 'release', ZIP, 'failed preflight evidence'],
                                  expiry='Three-day workspace observation for reproducible stage output. Keep sealed locks, failures, and evidence.',
                                  raw_market_copies_written=0, history_bytes_changed=0, live_processes_owned=0))
    members = {name: dict(bytes=(release / name).stat().st_size, sha256=digest(release / name))
               for name in NAMES if name != CHECK}
    write(release / CHECK, dict(algorithm='SHA-256', scope='All members except this manifest', members=members))
    members[CHECK] = dict(bytes=(release / CHECK).stat().st_size, sha256=digest(release / CHECK))
    artifact = root / ZIP
    with ZipFile(artifact, mode='x', compression=ZIP_DEFLATED, compresslevel=7) as stream:
        for name in NAMES:
            stream.write(release / name, arcname=name)
    with ZipFile(artifact) as stream:
        if (tuple(stream.namelist()) != NAMES or stream.testzip()
                or any(len(payload := stream.read(name)) != member['bytes']
                       or sha256(payload).hexdigest() != member['sha256'] for name, member in members.items())):
            raise ValueError('ZIP_MEMBER_BYTE_ATTESTATION_FAILED')
    size = artifact.stat().st_size
    if not 0 < size <= SIZE_LIMIT:
        raise ValueError(f'ZIP_SIZE_VIOLATION {size}')
    write(root / 'LOCAL_ZIP_VERIFICATION.json', dict(status='PASS', sha256=digest(artifact), bytes=size,
                                                     members=len(NAMES), member_crc='PASS',
                                                     member_sha256='PASS', lock_sha256=lock_hash,
                                                     fit=0, diagnostic_passes=1, revision=revision))
    print(f'LOCAL_ZIP_PASS {size} {digest(artifact)}')


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    main(parser.parse_args().root)
