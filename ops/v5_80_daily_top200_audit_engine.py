#!/usr/bin/env python3
"""Offline, hash-bound V5-80 Top200 audit. Python 3.9+, standard library only.

For roles without a native adapter, provide `v5.80.audit.input.v1` JSON:
  top200: trade_date, role, source_binding, phase=OFFICIAL_POST_CLOSE_TOP200,
          rank_basis, amount_unit, and rows
          with symbol, rank, pct_chg and amount_yuan
  mother: trade_date, role, source_binding, rows with symbol (up to 200)
  final:  trade_date, role, source_binding, phase=DAYTIME_FINAL, rows with
          symbol and selected analytical fields (up to 100), optional
          explicit exclusions with symbol, stage, outcome, rule_code, reason_ref
  Short pools require an explicit PARTIAL status and source-bound hard veto.
  rerank: optional PREOPEN_R02 / PREOPEN_FINAL100 early selection with role
          rerank. Without it final must certify membership has been frozen
          after premarket rerank; absent that Q2 stays unresolved.
Rolling can emit a proposal only against the frozen V4 calendar contract and
a separately pinned inventory {schema, calendar_sha256, sessions}. Each
session maps exactly the input roles used to {sha256, generation} where
generation is mandatory for top200/mother/final. Inputs for each prior audit
are archived outside reproducible caches; rolling replays their exact bytes.

All role envelopes require the research locks and kind ACTUAL. The source
binding names the immutable original with {sha256, generation}. Normalized
inputs must be built from the named authority, not inferred from later ranks.
The V5-74B native ranking can pair with its same-date, same-generation close
artifact to attach actual CNY amounts. The frozen 2026-12-02 mother and R02
pre-open projection are supported only with their exact SHA-256 pins. The
R02 projection is accepted only for pool-only or explicitly synthetic QA.
No API, database or scheduler is used.
"""
from argparse import ArgumentParser, Namespace
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import resource
import time
from typing import NamedTuple

if __package__:
    from . import v5_84_daily_contract as contract
else:
    import v5_84_daily_contract as contract


LOCKS = {'RESEARCH_ONLY': True, 'production_allowed': False,
         'buy_gate_updated': False, 'orders_sent': False, 'FIT': 0}
INPUT_SCHEMA = 'v5.80.audit.input.v1'
AUDIT_SCHEMA = 'v5.80.daily_top200_quadrants.v1'
RANK_BASIS = 'PCT_CHANGE_DESC_COMBINED_SH_SZ_BJ'
AMOUNT_FLOOR = 45_000_000
FROZEN_SESSION = '2026-12-02'
FROZEN_MOTHER_SHA = 'ce0665046ba8a42e35a04ef82dbc7e198c61b062b9ac89b4d228c077cb288615'
FROZEN_R02_SHA = '06bae7967eff4505a7377ebb01b12a82524c47661b81f5e70add18aca5f4dbdf'
FROZEN_MOTHER_DRIVE_ID = '1Au4XpTZkKpHBiPm-2Liu0MYMUk3Z53ox'
FROZEN_R02_DRIVE_ID = '1kxQHRKcGQSG4Xa4_I4V_aNvqJQ8ZFRHt3M1f0TXhlPM'
R02_COLUMNS = ['排名', '代码', '名称', '市场', '观察分栏', '12/01收盘', '冻结白线',
               '冻结失效位', 'WY', '距白线%', '美股映射板块', '隔夜美股方向',
               '早盘主线命中理由', '原分', '美股分', '主线分', '指定复核分',
               '偏离扣分', '综合分', '只观察限制']
R02_ANALYTICAL_COLUMNS = ['12/01收盘', '冻结白线', '冻结失效位', '距白线%',
                          '原分', '美股分', '主线分', '指定复核分', '偏离扣分', '综合分']
Q2_PRIMARY = {
    'BJ_DIVERGENCE': '北交偏离',
    'NARROW_THEME_CROWDING': '窄主线挤出',
    'SOFT_RISK': '软风控',
    'MISSING_US_MAPPING': '缺美股映射',
}
CONTROL_COLUMNS = {
    'symbol', 'ts_code', 'code', 'name', 'market', 'board', 'rank', 'phase',
    'trade_date', 'source', 'source_binding', 'as_of', 'source_ref', 'daytime_final',
    'selected', 'status', 'tier', 'reason', 'decision_trace', 'evidence',
}
SYMBOL_PATTERN = re.compile(r'^\d{6}\.(?:SH|SZ|BJ)$')
SHA_PATTERN = re.compile(r'^[0-9a-f]{64}$')


CANONICAL_CALENDAR_PINS = {
    2026: '9e2638b69e25495478cecb6ed551713178fcb989a63ebb4ecfd59689615f0acb',
}
DAILY_ROLES = ('mother', 'final', 'rerank', 'master', 'taxonomy', 'top200', 'close_amounts')
REQUIRED_ROLES = frozenset({'mother', 'final', 'master', 'taxonomy', 'top200'})


class SourceError(ValueError):
    """A source violates the declared audit input contract."""


class Record(NamedTuple):
    payload: dict
    bytes: int
    sha256: str
    path: str


def require(condition, message):
    if not condition:
        raise SourceError(message)


def read(path):
    source = Path(path)
    raw = source.read_bytes()
    def reject_constant(value):
        raise SourceError('Non-finite number in JSON: ' + value)
    def reject_duplicate_keys(pairs):
        obj = {}
        for key, value in pairs:
            require(key not in obj, 'Duplicate JSON key: ' + key)
            obj[key] = value
        return obj
    value = json.loads(raw, parse_constant=reject_constant, object_pairs_hook=reject_duplicate_keys)
    require(isinstance(value, dict), str(source) + ': expected JSON object')
    return Record(value, len(raw), hashlib.sha256(raw).hexdigest(), str(source.resolve()))


def day(value):
    if isinstance(value, str) and re.fullmatch(r'\d{8}', value):
        value = f'{value[:4]}-{value[4:6]}-{value[6:]}'
    require(isinstance(value, str) and bool(re.fullmatch(r'\d{4}-\d{2}-\d{2}', value)), 'Invalid session date')
    require(date.fromisoformat(value).isoformat() == value, 'Invalid session date')
    return value


def symbol(value):
    require(isinstance(value, str) and SYMBOL_PATTERN.fullmatch(value), 'Expected canonical SH/SZ/BJ symbol')
    return value


def research_locks(data, role):
    for key, expected in LOCKS.items():
        actual = data.get(key)
        require(type(actual) is type(expected) and actual == expected, f'{role}: research lock {key} missing or false')


def source_reference(source):
    return {key: getattr(source, key) for key in ('bytes', 'sha256', 'path')}


def publication_date(data):
    fields = [day(data[key]) for key in ('trade_date', 'D', 'as_of', 'asof', 'as_of_date') if data.get(key)]
    require(fields and len(set(fields)) == 1, 'Cannot bind one publication date')
    return fields[0]


def row_values(data):
    rows = data.get('rows')
    require(isinstance(rows, list), 'Missing rows')
    if not rows or isinstance(rows[0], dict):
        require(all(isinstance(row, dict) for row in rows), 'Mixed row format')
        return rows
    encoding = data.get('row_encoding')
    if isinstance(encoding, dict) and encoding.get('format') == 'hex_presence_bitmap_then_values':
        columns = encoding['columns']
        require(isinstance(columns, list) and len(set(columns)) == len(columns), 'Invalid bitmap columns')
        decoded = []
        for entry in rows:
            require(isinstance(entry, list) and len(entry) > 1 and
                    isinstance(entry[0], str) and re.fullmatch(r'0x[0-9a-f]+', entry[0]),
                    'Invalid bitmap row')
            bits = int(entry[0], 16)
            require(bits < (1 << len(columns)), 'Out-of-schema bitmap')
            fields = [key for i, key in enumerate(columns) if bits & (1 << i)]
            require(len(fields) == len(entry) - 1, 'Bitmap row width mismatch')
            decoded.append(dict(zip(fields, entry[1:])))
        return decoded
    columns = data.get('columns')
    if isinstance(columns, dict):
        columns = columns.get('rows')
    require(isinstance(columns, list) and len(set(columns)) == len(columns), 'Invalid row columns')
    require(all(isinstance(row, list) and len(row) == len(columns) for row in rows), 'Row width mismatch')
    return [dict(zip(columns, row)) for row in rows]


def by_symbol(rows, role):
    result = {}
    for raw in rows:
        key = symbol(raw.get('symbol', raw.get('ts_code')))
        require(key not in result, f'{role}: duplicate {key}')
        result[key] = raw
    return result


def decimal_number(value, field):
    require(isinstance(value, (float, int, str)) and not isinstance(value, bool), f'Invalid {field}')
    try:
        n = Decimal(str(value))
    except InvalidOperation as error:
        raise SourceError(f'Invalid {field}') from error
    require(n.is_finite(), f'Non-finite {field}')
    return n


def envelope(data, role, trade_date, replay=False):
    require(data.get('schema') == INPUT_SCHEMA and data.get('role') == role, f'{role}: unknown schema/role')
    require(publication_date(data) == trade_date, f'{role}: session mismatch')
    require(data.get('kind') == 'ACTUAL' or
            (replay and role == 'top200' and data.get('kind') == 'SYNTHETIC_REPLAY'),
            f'{role}: only bound actual data accepted')
    research_locks(data, role)
    binding = data.get('source_binding', {})
    require(isinstance(binding, dict) and
            isinstance(binding.get('sha256'), str) and SHA_PATTERN.fullmatch(binding['sha256']) and
            isinstance(binding.get('generation'), str) and binding['generation'],
            f'{role}: missing original SHA-256 or generation')
    return data


def native_pool(source, role, trade_date, mother_binding, preview):
    original = source.payload
    if original.get('schema') == INPUT_SCHEMA:
        return original
    require(trade_date == FROZEN_SESSION, f'{role}: unsupported native source session')
    if role == 'mother':
        require(source.sha256 == FROZEN_MOTHER_SHA and
                original.get('schema') == 'V5_77B_20261202_POOL_200' and
                day(original.get('trade_date')) == trade_date and day(original.get('D')) < trade_date and
                original.get('total_count') == 200, 'Unbound frozen mother artifact')
        research_locks(original, role)
        rows = original['pool']
        current_phase = 'OVERNIGHT_MOTHER'
        binding = {'sha256': source.sha256, 'generation': 'RAW_DRIVE_FILE:' + FROZEN_MOTHER_DRIVE_ID,
                   'drive_id': FROZEN_MOTHER_DRIVE_ID, 'basis': 'TASKBOOK_PINNED_NATIVE_JSON'}
        extra = {'feature_date': day(original['D'])}
    else:
        require(preview and source.sha256 == FROZEN_R02_SHA and original.get('majorDimension') == 'ROWS',
                'Unbound R02 projection or pre-open input passed to realized audit')
        values = original['values']
        require(len(values) == 101 and values[0] == R02_COLUMNS and
                all(len(row) == len(R02_COLUMNS) and type(row[0]) is int and row[0] == i
                    for i, row in enumerate(values[1:], start=1)), 'R02 projection schema/ranks changed')
        rows = []
        for row in values[1:]:
            mapped = dict(zip(R02_COLUMNS, row))
            rows.append({'symbol': mapped['代码'], **{c: mapped[c] for c in R02_ANALYTICAL_COLUMNS}})
        current_phase = 'PREOPEN_R02'
        binding = {'sha256': source.sha256, 'generation': 'DRIVE_VALUES_PROJECTION:' + FROZEN_R02_DRIVE_ID,
                   'drive_id': FROZEN_R02_DRIVE_ID, 'basis': 'TASKBOOK_PINNED_VALUES_PROJECTION'}
        extra = {'mother_source_binding': mother_binding,
                 'analytical_columns': R02_ANALYTICAL_COLUMNS,
                 'mother_link_basis': 'TASKBOOK_COHORT_ANCHORS_AND_SUBSET_CHECK_ONLY'}
    return {'schema': INPUT_SCHEMA, 'trade_date': trade_date, 'role': role,
            'kind': 'ACTUAL', 'source_binding': binding, 'rows': rows, 'phase': current_phase,
            **LOCKS, **extra}


def pool(data, role, trade_date, preview=False):
    bound = envelope(data, role, trade_date)
    if role == 'rerank':
        require(bound.get('phase') in ('PREOPEN_R02', 'PREOPEN_FINAL100'),
                'Rerank input must be PREOPEN_R02 or PREOPEN_FINAL100')
    elif role == 'final':
        require(bound.get('phase') == 'DAYTIME_FINAL' or
                (preview and bound.get('phase') == 'PREOPEN_R02'), 'Final input must be DAYTIME_FINAL')
    elif role == 'mother':
        require(bound.get('phase') == 'OVERNIGHT_MOTHER', 'Mother input must be OVERNIGHT_MOTHER')
    rows = by_symbol(row_values(bound), role)
    contract.seat_status(bound, len(rows), 200 if role == 'mother' else 100, role)
    return rows


def validate_top(rows):
    require(len(rows) == 200, 'Top200 must contain 200 unique symbols')
    previous = None
    for index, row in enumerate(rows.values(), start=1):
        require(type(row.get('rank')) is int and row['rank'] == index, 'Nonconsecutive Top200 ranks')
        score = decimal_number(row.get('pct_chg'), 'pct_chg')
        order = (-score, row['symbol'])
        require(previous is None or order >= previous, 'Top200 must be gain descending, symbol ascending on ties')
        previous = order
        if row.get('amount_yuan') is not None:
            require(decimal_number(row['amount_yuan'], 'amount_yuan') >= 0, 'Negative daily trading amount')
    return rows


def native_top(data, close_data, trade_date):
    require(data.get('schema') == 'v5.74b.top200_daily_gain_pullback.v1' and
            close_data.get('schema') == 'v5.74b.close_features_192.v1', 'Unsupported V5-74B source pair')
    research_locks(data, 'top200')
    research_locks(close_data, 'close amounts')
    require(publication_date(data) == publication_date(close_data) == trade_date, 'Native Top200/close session mismatch')
    bindings = [d.get('source_binding', {}) for d in (data, close_data)]
    require(all(k in b and isinstance(b[k], str) and SHA_PATTERN.fullmatch(b[k])
                for b in bindings for k in ('generation', 'pair_sha256', 'input_sha256')),
            'Native Top200 requires pinned same-session source bindings')
    require(all(bindings[0][k] == bindings[1][k] for k in ('generation', 'pair_sha256', 'input_sha256')),
            'Native Top200/close generation mismatch')
    require(str(data.get('ranking', '')).startswith(
        'Official daily percentage gain descending, symbol ascending on tie, combined SH/SZ/BJ;'),
        'Native Top200 ranking basis is not combined SH/SZ/BJ daily gain')
    x = by_symbol(row_values(close_data), 'official close amounts')
    require('amount' in close_data.get('columns', []), 'Native close amount field absent')
    ranked = data.get('ranking_window', {}).get(trade_date.replace('-', ''), [])
    joined = []
    for row in ranked:
        code = symbol(row['symbol'])
        require(code in x and x[code].get('pct_chg') == row.get('pct_chg'),
                f'Native close rank amount join not exact: {code}')
        joined.append({**row, 'amount_yuan': x[code].get('amount')})
    return validate_top(by_symbol(joined, 'top200'))


def ranked_input(data, close_data, trade_date, replay=False):
    if data.get('schema') == INPUT_SCHEMA:
        bound = envelope(data, 'top200', trade_date, replay=replay)
        require(bound.get('rank_basis') == RANK_BASIS and bound.get('amount_unit') == 'CNY_YUAN' and
                bound.get('phase') == 'OFFICIAL_POST_CLOSE_TOP200',
                'Top200 must declare official post-close, combined daily gain and explicit CNY-yuan amounts')
        rows = by_symbol(row_values(bound), 'top200')
        require(all('amount_yuan' in r for r in rows.values()), 'Missing declared trading amount field')
        return validate_top(rows)
    require(close_data is not None, 'Native ranked input requires --close-amounts')
    return native_top(data, close_data, trade_date)


def bound_master(data, trade_date):
    require(data.get('schema') == 'v5.78.permanent.1313.master.v1', 'Unsupported permanent ledger schema')
    research_locks(data, 'permanent')
    require(publication_date(data) <= trade_date, 'Permanent ledger is from future relative to replay')
    result = by_symbol(row_values(data), 'permanent')
    require(len(result) == data.get('scope') == 1313, 'Permanent ledger must cover exactly 1313 unique symbols')
    return result


def taxonomy_universe(data, trade_date):
    research_locks(data, 'taxonomy')
    require(publication_date(data) <= trade_date, 'Taxonomy is from future relative to replay')
    return by_symbol(row_values(data), 'taxonomy')


def explanations(code, evidence, mother, taxonomy):
    confirmed = []
    for entry in evidence.get(code, ()):
        if (entry.get('stage') == 'MOTHER_200_TO_FINAL_100' and
                entry.get('outcome') in ('CUT', 'REJECTED', 'EXCLUDED') and
                isinstance(entry.get('rule_code'), str) and entry['rule_code'] and
                isinstance(entry.get('reason_ref'), str) and entry['reason_ref'].strip()):
            item = {'rule_code': entry['rule_code'], 'reason_ref': entry['reason_ref'],
                    'label': Q2_PRIMARY.get(entry['rule_code'], entry['rule_code'])}
            if item not in confirmed:
                confirmed.append(item)
    context = []
    if code.endswith('.BJ'):
        context.append('BJ_SEPARATE_WATCH')
    mapped = taxonomy.get(code, {})
    confidence = mother.get('us_map_confidence', mapped.get('us_map_confidence'))
    if confidence == 'NONE':
        context.append('US_MAPPING_NONE')
    if mother.get('soft_risk_flags'):
        context.append('MOTHER_SOFT_RISK_PRESENT')
    if mother.get('narrow_theme'):
        context.append('MOTHER_NARROW_THEME_PRESENT')
    return {'status': 'CONFIRMED_NATIVE_DECISION' if confirmed else 'CANNOT_CONFIRM_RULE_CAUSALITY',
            'confirmed': confirmed, 'descriptive_context': context}


def blank_or_zero(value):
    return (value is None or (isinstance(value, str) and not value.strip()) or
            (type(value) in (int, float) and value == 0))


def column_quality(final_data, cohort):
    explicit = final_data.get('analytical_columns')
    if explicit is None:
        fields = {key for row in cohort.values() for key in row if key not in CONTROL_COLUMNS}
        candidates = sorted(key for key in fields
                            if all(type(row.get(key)) in (int, float, str, type(None)) for row in cohort.values()))
    else:
        candidates = explicit
        require(isinstance(candidates, list) and len(candidates) == len(set(candidates)),
                'Final analytical columns must be unique')
        require(all(isinstance(c, str) and c not in CONTROL_COLUMNS for c in candidates),
                'Invalid analytical column')
    return {key: {'blank_or_zero': sum(blank_or_zero(r.get(key)) for r in cohort.values()),
                  'observations': len(cohort), 'absent': sum(key not in r for r in cohort.values())}
            for key in candidates}


def daily(top, mother, final, final_data, master, taxonomy, rerank, exclusions, decision_source):
    require(set(final) <= set(mother), 'Final100 contains members outside the bound mother pool')
    cohort = set(top)
    require((cohort | set(mother) | set(master)) <= set(taxonomy),
            'Taxonomy does not cover every audit universe member')
    q1 = cohort & final.keys()
    q2 = (cohort & mother.keys()) - rerank.keys() if rerank is not None else set()
    q2_pending = (cohort & mother.keys()) - final.keys() if rerank is None else set()
    q3 = (cohort & master.keys()) - mother.keys()
    q4 = set()
    q4_unknown = set()
    for code in cohort - master.keys():
        amount = top[code].get('amount_yuan')
        if amount is None:
            q4_unknown.add(code)
        elif decimal_number(amount, 'amount_yuan') >= AMOUNT_FLOOR:
            q4.add(code)
    if rerank is None:
        morning = {'stage': contract.MORNING_STAGE, 'status': 'UNKNOWN_EARLY_RERANK_COHORT',
                   'eligible': len(mother), 'retained': None, 'confirmed': 0, 'unknown': None, 'decisions': [],
                   'retained_confirmed': 0, 'retained_unknown': None, 'retained_decisions': []}
    else:
        morning = contract.rejection_evidence(mother, rerank, exclusions, contract.MORNING_STAGE,
                                              decision_source.payload, decision_source.sha256)
    indexed = {decision['symbol']: [dict(reason, stage=contract.MORNING_STAGE, outcome='REJECTED')
                                   for reason in decision['native_reasons']]
               for decision in morning['decisions'] if decision['status'] == 'CONFIRMED_NATIVE_REJECTION'}
    def selected(codes):
        return [{**row, 'symbol': code} for code, row in top.items() if code in codes]
    marked = [{**row, 'q2_attribution': explanations(row['symbol'], indexed, mother[row['symbol']], taxonomy)}
              for row in selected(q2)]
    counts = Counter()
    for row in marked:
        counts.update({item['rule_code'] for item in row['q2_attribution']['confirmed']})
    return {
        'Q1_HIT': selected(q1),
        'Q2_RERANK_ELIMINATED': marked,
        'Q3_BASELINE_MISS': selected(q3),
        'Q4_OUTSIDE_LEDGER': selected(q4),
        'incremental_review_candidates': [code for code in top if code in q4],
        'q4_pending_amount': [code for code in top if code in q4_unknown],
        'quadrant_memberships_overlap': {'Q1_Q2': len(q1 & q2), 'Q1_Q4': len(q1 & q4), 'Q2_Q4': len(q2 & q4)},
        'quadrant_counts': {'Q1': len(q1), 'Q2': len(q2) if rerank is not None else None,
                            'Q3': len(q3), 'Q4': len(q4)},
        'Q2_pending_early_rerank_evidence': [code for code in top if code in q2_pending],
        'unassigned_top200_count': len(cohort - (q1 | q2 | q3 | q4)) if rerank is not None else None,
        'morning_rejection_evidence': morning,
        'q2_rule_counts': dict(sorted(counts.items())),
        'q2_unattributed_count': sum(row['q2_attribution']['status'] != 'CONFIRMED_NATIVE_DECISION' for row in marked),
        'final_column_counts': column_quality(final_data, final),
    }


def official_sessions(calendar):
    require(isinstance(calendar, Record), 'A verified local canonical calendar file is required')
    source = calendar.payload
    year = source.get('year')
    require(type(year) is int and calendar.sha256 == CANONICAL_CALENDAR_PINS.get(year) and
            source.get('schema_version') == f'v3_5.market_calendar_{year}.v1',
            'Calendar bytes differ from the canonical local V4 market calendar pin')
    closure = [(date.fromisoformat(day(period['start'])), date.fromisoformat(day(period['end'])))
               for period in source['markets']['a_share']['holiday_periods']]
    start = date(year, 1, 1)
    return [(start + timedelta(days=i)).isoformat() for i in range((date(year + 1, 1, 1) - start).days)
            if (start + timedelta(days=i)).weekday() < 5 and
            not any(first <= start + timedelta(days=i) <= last for first, last in closure)]


def replay_verified_session(item, pins, evidence_root=None):
    expected = item['trade_date']
    require(isinstance(pins, dict), f'{expected}: independently pinned source inventory missing')
    refs = item.get('source_files', {})
    expected_roles = set(refs) & set(DAILY_ROLES)
    require(REQUIRED_ROLES <= expected_roles and expected_roles == set(pins),
            f'{expected}: source files differ from pinned session inventory')
    verified = {}
    for role in sorted(expected_roles):
        ref = refs[role]
        pin = pins[role]
        require(isinstance(ref, dict) and isinstance(pin, dict) and
                isinstance(ref.get('path'), str) and Path(ref['path']).is_absolute(),
                f'{expected}: missing immutable local source path for {role}')
        path = Path(ref['path'])
        if not path.exists() and evidence_root is not None:
            path = contract.archived_blob(contract.checked_evidence_root(evidence_root), pin.get('sha256'))
        source = read(path)
        require(source.sha256 == ref.get('sha256') == pin.get('sha256') and
                type(ref.get('bytes')) is int and source.bytes == ref['bytes'],
                f'{expected}: exact local artifact checksum mismatch for {role}')
        verified[role] = source
    arguments = Namespace(trade_date=expected, allow_preopen_preview=False, allow_pending_close=False,
                          synthetic_replay=False)
    rebuilt = run(arguments, verified_sources=verified, include_rolling=False)
    require(rebuilt['status'] == item['status'] == 'ACTUAL_COMPLETE' and rebuilt['final_phase'] == 'DAYTIME_FINAL',
            f'{expected}: no complete actual DAYTIME_FINAL / post-close Top200 pair')
    require(all(rebuilt[key] == item[key] for key in ('trade_date', 'q2_rule_counts', 'q2_unattributed_count',
                                                    'final_column_counts', 'quadrant_counts', 'origin_bindings')),
            f'{expected}: daily audit values differ from immutable source replay')
    for key in ('morning_rejection_evidence', 'seat_validation'):
        if key in item:
            require(rebuilt[key] == item[key], f'{expected}: {key} differs from immutable source replay')
    for role in ('mother', 'final', 'top200'):
        origin = rebuilt['origin_bindings'].get(role)
        require(isinstance(origin, dict) and origin.get('generation') == pins[role].get('generation') and
                isinstance(origin.get('generation'), str) and origin['generation'],
                f'{expected}: {role} authority generation not pinned')
    return rebuilt


def rolling(current, previous, calendar, rule_count_threshold, authority=None, authority_sha=None,
            evidence_root=None):
    if calendar is None:
        return {'status': 'PENDING_EXCHANGE_CALENDAR', 'EVOLUTION_PROPOSAL_READY': False}
    names = official_sessions(calendar)
    require(current['trade_date'] in names, 'Audit session missing from calendar')
    end = names.index(current['trade_date']) + 1
    expected = names[max(0, end - 5):end]
    by_date = {}
    for item in [*previous, current]:
        require(item.get('schema') == AUDIT_SCHEMA, 'Unsupported daily audit history')
        research_locks(item, 'daily audit history')
        d = day(item['trade_date'])
        require(d == item['trade_date'] and d not in by_date and d <= current['trade_date'],
                'Duplicate, noncanonical or future daily audit history')
        by_date[d] = item
    missing = [d for d in expected if by_date.get(d, {}).get('status') != 'ACTUAL_COMPLETE']
    if len(expected) != 5 or missing:
        return {'status': 'PENDING_FIVE_ACTUAL_EXCHANGE_SESSIONS',
                'sessions': expected, 'missing_or_not_actual_complete': missing,
                'EVOLUTION_PROPOSAL_READY': False}
    if authority is None:
        return {'status': 'PENDING_PINNED_LOCAL_ACTUAL_SOURCE_INVENTORY',
                'sessions': expected, 'EVOLUTION_PROPOSAL_READY': False}
    require(isinstance(authority, Record) and isinstance(authority_sha, str) and
            SHA_PATTERN.fullmatch(authority_sha) and authority.sha256 == authority_sha and
            authority.payload.get('schema') == 'v5.80.audit.authority.v1' and
            authority.payload.get('calendar_sha256') == calendar.sha256,
            'Independent rolling source inventory pin or calendar binding failed')
    inventories = authority.payload['sessions']
    require(isinstance(inventories, dict), 'Invalid rolling session inventory')
    window = [replay_verified_session(by_date[d], inventories.get(d), evidence_root) for d in expected]
    for role in ('mother', 'final', 'top200'):
        require(len({item['origin_bindings'][role]['generation'] for item in window}) == 5,
                f'Duplicate {role} generation across sessions')
    result = rolling_arithmetic(window, rule_count_threshold)
    triggered = result.pop('configured_threshold_triggered')
    result.update(status='FIVE_ACTUAL_SESSIONS_COMPLETE' if rule_count_threshold is not None
                  else 'FIVE_ACTUAL_SESSIONS_CONFIG_THRESHOLD_PENDING',
                  EVOLUTION_PROPOSAL_READY=triggered, sessions=expected,
                  verified_source_inventory_sha256=authority.sha256, canonical_calendar_sha256=calendar.sha256)
    return result


def rolling_arithmetic(window, rule_count_threshold):
    require(len(window) == 5, 'Rolling arithmetic requires five rows')
    counts, support = Counter(), Counter()
    shared = set.intersection(*(set(item['final_column_counts']) for item in window))
    quality = {}
    for item in window:
        counts.update(item['q2_rule_counts'])
        support.update(rule for rule, n in item['q2_rule_counts'].items() if n)
    for key in sorted(shared):
        combined = [item['final_column_counts'][key] for item in window]
        denominator = sum(x['observations'] for x in combined)
        numerator = sum(x['blank_or_zero'] for x in combined)
        require(denominator > 0 and 0 <= numerator <= denominator, 'Invalid rolling quality totals')
        quality[key] = {'blank_or_zero': numerator, 'observations': denominator,
                        'ratio': numerator / denominator, 'over_80pct': numerator * 5 > denominator * 4}
    hot_rules = sorted(rule for rule, n in counts.items() if rule_count_threshold is not None and n >= rule_count_threshold)
    hot_columns = [key for key, q in quality.items() if q['over_80pct']]
    return {'q2_rule_counts': dict(sorted(counts.items())), 'rule_support_days': dict(sorted(support.items())),
            'q2_unattributed_count': sum(item['q2_unattributed_count'] for item in window),
            'rule_count_threshold': rule_count_threshold,
            'rule_threshold_status': 'CONFIGURED' if rule_count_threshold is not None else 'CANNOT_CONFIRM_UNSPECIFIED',
            'rule_proposals': hot_rules, 'column_quality': quality, 'column_proposals': hot_columns,
            'configured_threshold_triggered': rule_count_threshold is not None and bool(hot_rules or hot_columns)}


def stage_decisions(data):
    exclusions, decisions = data.get('exclusions', []), data.get('selection_decisions', [])
    require(isinstance(exclusions, list) and isinstance(decisions, list), 'Stage decisions must be lists')
    return exclusions + decisions


def run(args, *, verified_sources=None, include_rolling=True):
    sources = verified_sources if verified_sources is not None else {
        key: read(getattr(args, key)) for key in
        (*DAILY_ROLES, 'calendar', 'audit_authority') if getattr(args, key, None)}
    payload = {key: value.payload for key, value in sources.items()}
    trade_date = day(args.trade_date)
    synthetic = payload.get('top200', {}).get('kind') == 'SYNTHETIC_REPLAY'
    preview = args.allow_preopen_preview and (
        ('top200' not in payload and args.allow_pending_close) or
        (synthetic and args.synthetic_replay))
    mother_data = native_pool(sources['mother'], 'mother', trade_date, None, False)
    final_data = native_pool(sources['final'], 'final', trade_date, mother_data.get('source_binding'), preview)
    mother = pool(mother_data, 'mother', trade_date)
    final = pool(final_data, 'final', trade_date, preview=preview)
    link = final_data.get('mother_source_binding')
    require(isinstance(link, dict) and link.get('sha256') == mother_data['source_binding']['sha256']
            and link.get('generation') == mother_data['source_binding']['generation'],
            'Final DAYTIME_FINAL source must bind the exact overnight mother generation and original SHA')
    require(set(final) <= set(mother), 'DAYTIME_FINAL contains symbols outside bound mother')
    exclusions = stage_decisions(final_data)
    decision_source = sources['final']
    seats = {'mother': contract.seat_status(mother_data, len(mother), 200, 'mother'),
             'final': contract.seat_status(final_data, len(final), 100, 'final')}
    rerank = None
    rerank_basis = 'CANNOT_CONFIRM_EARLY_SELECTED_COHORT'
    if 'rerank' in sources:
        rerank_data = native_pool(sources['rerank'], 'rerank', trade_date, mother_data['source_binding'], True)
        rerank = pool(rerank_data, 'rerank', trade_date)
        seats['rerank'] = contract.seat_status(rerank_data, len(rerank), 100, 'rerank')
        require(set(rerank) <= set(mother), 'Early rerank includes symbols outside bound mother')
        rerank_link = rerank_data.get('mother_source_binding')
        require(isinstance(rerank_link, dict) and rerank_link.get('sha256') == link['sha256'] and
                rerank_link.get('generation') == link['generation'], 'Early rerank/mother binding mismatch')
        if 'exclusions' in rerank_data or 'selection_decisions' in rerank_data:
            exclusions = stage_decisions(rerank_data)
            decision_source = sources['rerank']
        rerank_basis = 'EXACT_PREOPEN_RERANK'
    elif final_data['phase'] == 'PREOPEN_R02' or final_data.get('membership_frozen_after_premarket_rerank') is True:
        rerank = final
        rerank_basis = 'PREOPEN_STRUCTURE_PREVIEW' if final_data['phase'] == 'PREOPEN_R02' else 'DECLARED_FROZEN_DAYTIME_ROSTER'
    master = bound_master(payload['master'], trade_date)
    taxonomy = taxonomy_universe(payload['taxonomy'], trade_date)
    require((set(mother) | set(master)) <= set(taxonomy), 'Taxonomy cannot bind all input universe members')
    out = {'schema': AUDIT_SCHEMA, **LOCKS, 'trade_date': trade_date,
           'source_files': {key: source_reference(value) for key, value in sources.items()},
           'origin_bindings': {'mother': mother_data['source_binding'], 'final': final_data['source_binding'],
                               **({'top200': payload['top200'].get('source_binding')} if 'top200' in payload else {})},
           'final_phase': final_data['phase'], 'mother_link_basis': final_data.get('mother_link_basis', 'NATIVE_GENERATION_AND_SHA'),
           'pool_validation': ('PARTIAL_HARD_VETO_SEATS' if any(value['status'] == 'PARTIAL' for value in seats.values())
                               else 'PASS_200_UNIQUE_MOTHER_100_UNIQUE_FINAL_SUBSET'),
           'seat_validation': seats,
           'rerank_cohort_basis': rerank_basis,
           'pool_counts': {'mother': len(mother), 'final': len(final), 'master': len(master), 'taxonomy': len(taxonomy)},
           'daily_rank_basis': RANK_BASIS, 'Q4_day_amount_floor_yuan': AMOUNT_FLOOR,
           'proposal_safety': 'RECOMMENDATION_ONLY_NO_RULE_WRITES'}
    if 'top200' not in payload:
        require(args.allow_pending_close, 'Actual Top200 missing. Use --allow-pending-close to produce a pool-only self-check.')
        pending = 'PENDING_ACTUAL_POST_CLOSE_TOP200'
        if final_data['phase'] != 'DAYTIME_FINAL':
            pending = 'PENDING_ACTUAL_DAYTIME_FINAL_AND_POST_CLOSE_TOP200'
        out.update(status=pending, quadrants=None,
                   rolling={'status': pending, 'EVOLUTION_PROPOSAL_READY': False})
        return out
    top = ranked_input(payload['top200'], payload.get('close_amounts'), trade_date, replay=args.synthetic_replay)
    day_audit = daily(top, mother, final, final_data, master, taxonomy, rerank, exclusions, decision_source)
    out.update(day_audit)
    unresolved = []
    if rerank is None:
        unresolved.append('EARLY_RERANK_COHORT')
    if day_audit['q4_pending_amount']:
        unresolved.append('DAILY_AMOUNT')
    out['unresolved'] = unresolved
    out['status'] = 'SYNTHETIC_REPLAY' if synthetic else ('ACTUAL_PARTIAL' if unresolved else 'ACTUAL_COMPLETE')
    evidence_root = getattr(args, 'evidence_root', None)
    if evidence_root is not None and not synthetic:
        archived_refs, out['replay_archive'] = contract.archive_replay_sources(
            {role: record for role, record in sources.items() if role in DAILY_ROLES},
            out['origin_bindings'], trade_date, evidence_root, getattr(args, 'cache_root', None))
        out['source_files'].update(archived_refs)
    if include_rolling:
        history = [read(p) for p in args.history]
        out['rolling_history_sources'] = [source_reference(p) for p in history]
        out['rolling'] = rolling(out, [p.payload for p in history], sources.get('calendar'), args.rule_count_threshold,
                                 sources.get('audit_authority'), getattr(args, 'audit_authority_sha256', None), evidence_root)
    return out


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--trade-date', required=True)
    for key in ('mother', 'final', 'master', 'taxonomy'):
        parser.add_argument('--' + key, required=True, type=Path)
    parser.add_argument('--rerank', type=Path, help='Early 200-to-100 selection, required unless final membership is certified frozen')
    parser.add_argument('--top200', type=Path)
    parser.add_argument('--close-amounts', type=Path, help='Required for legacy V5-74B native Top200 input')
    parser.add_argument('--calendar', type=Path, help='Canonical V4 market calendar JSON, checked against the frozen SHA-256')
    parser.add_argument('--audit-authority', type=Path,
                        help='Independent local v5.80.audit.authority.v1 source inventory for rolling proposals')
    parser.add_argument('--audit-authority-sha256',
                        help='SHA-256 of independently frozen source inventory resolved outside the engine')
    parser.add_argument('--history', action='append', default=[], type=Path)
    parser.add_argument('--rule-count-threshold', type=int)
    parser.add_argument('--allow-pending-close', action='store_true')
    parser.add_argument('--allow-preopen-preview', action='store_true',
                        help='Allow hash-pinned pre-open R02 only for pool or synthetic self-check')
    parser.add_argument('--synthetic-replay', action='store_true', help='Permit an explicitly synthetic Top200 for self-checks only')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--evidence-root', type=Path, default=contract.REPLAY_ROOT,
                        help='Durable content-addressed replay evidence directory')
    parser.add_argument('--cache-root', type=Path,
                        help='Reproducible cache root, which must be disjoint from replay evidence')
    args = parser.parse_args()
    if bool(args.audit_authority) != bool(args.audit_authority_sha256):
        parser.error('--audit-authority and --audit-authority-sha256 must be supplied together')
    if args.rule_count_threshold is not None and args.rule_count_threshold < 1:
        parser.error('--rule-count-threshold must be positive')
    declared_inputs = [args.mother, args.final, args.rerank, args.master, args.taxonomy, args.top200,
                       args.close_amounts, args.calendar, args.audit_authority, *args.history]
    if args.output.resolve() in {p.resolve() for p in declared_inputs if p is not None}:
        parser.error('Output may not replace an input')
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        result = run(args)
        result['compute'] = {'wall_seconds': time.perf_counter() - wall,
                             'cpu_seconds': time.process_time() - cpu,
                             'peak_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                             'processes': 1}
        with args.output.open('x', encoding='utf-8') as file:
            json.dump(result, file, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
            file.write('\n')
    except (ValueError, KeyError, OSError, TypeError) as error:
        parser.exit(2, f'AUDIT_INPUT_REJECTED: {error}\n')
    print(json.dumps({'status': result['status'], 'output': str(args.output),
                      'quadrant_counts': result.get('quadrant_counts'), 'compute': result['compute']},
                     ensure_ascii=False, separators=(',', ':')))


if __name__ == '__main__':
    main()
