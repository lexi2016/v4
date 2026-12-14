"""Bounded local event reconciliation for A-share research. No writer or client."""
from __future__ import annotations

import io
import json
import struct
import zipfile
from decimal import Decimal as D, ROUND_HALF_UP
from functools import lru_cache

from ops import research_panel_factor_cache as fc
from ops._a_share_daily_sync_parts.official_daily_package import parse_package


class Gap(ValueError):
    """Incomplete evidence for one symbol. The original receipt remains excluded."""


def require(condition, code):
    if not condition:
        raise Gap(code)


def money(value):
    return D(str(value)).quantize(D('0.01'), rounding=ROUND_HALF_UP)


def source(ref):
    return fc._source(ref, owner='bound daily recovery input')


def load(ref):
    return json.loads(source(ref).read_bytes())


def adjustment(row, prior, reference, terms):
    """Use exact notice decimals at half-cent boundaries. Never infer a volume factor from a price."""
    code, day, kind, cash, rights_price, bonus, rights = row
    fact = terms.get(f'{code}@{day}', {})
    require(prior > 0 and reference > 0 and rights_price == rights == 0, 'UNSUPPORTED_EVENT')
    if kind == 1:
        require(bonus == 0 and cash > 0, 'NON_CASH')
        if fact:
            require(fact['kind'] == 'cash' and D(fact['nominal']) == cash, 'CASH_TERMS_CHANGED')
            per_share = D(fact['adjusted'])
        else:
            per_share = cash / 10
        require(0 < per_share < prior, 'INVALID_CASH')
        a, b, volume = D(1), -per_share, D(1)
    elif kind == 15 and fact.get('kind') == 'reorganization':
        require(cash == 0 and prior == D(fact['close']) and reference == D(fact['reference']), 'REORG_PRICE')
        base = D(fact['old_shares'])
        issued = D(fact['debt_shares']) + D(fact['investor_shares'])
        require(base > 0 and issued > 0 and bonus * base == issued * 10, 'REORG_SHARES')
        payment = D(fact['debt_value']) + D(fact['investor_cash'])
        require(prior * issued > payment > 0, 'REORG_TRIGGER')
        a, b = base / (base + issued), payment / (base + issued)
        volume = D(1) + bonus / 10
    else:
        raise Gap('SPECIAL_EVENT')
    require(money(a * prior + b) == reference, 'REFERENCE_PRICE_CONFLICT')
    return dict(ex_date=day, a=float(a), b=float(b), volume_a=float(volume))


def effective_rows(descriptor, codes, through):
    import pandas as pd
    import numpy as np
    frame = pd.read_parquet(source(descriptor['derived_parquet']))
    result = {k: [] for k in codes}
    market = {0: 'SZ', 1: 'SH', 2: 'BJ'}
    frame = frame[frame.code.astype(str).str.zfill(6).isin({k[:6] for k in codes})]
    for r in frame.itertuples():
        code = str(r.code).zfill(6) + '.' + market.get(r.market, '?')
        if code not in codes or r.datetime > through or r.category in (5, 9):
            continue
        vals = (r.hongli_panqianliutong, r.peigujia_qianzongguben,
                r.songgu_qianzongguben, r.peigu_houzongguben)
        result[code].append((code, int(r.datetime), int(r.category),
                             *(D(str(np.float32(x))) for x in vals)))
    return {k: sorted(rows) for k, rows in result.items()}


def _quotes(config, codes):
    """Read only the existing official daily package through its immutable binding."""
    day = config['target_date']
    summary = load(config['prequery_sync_ref'])
    original = summary['official_daily_source']
    desc = load(original['input_ref'])
    require(str(summary['target_date']) == str(day) and desc['target_date'] == day
            and desc['source_kind'] == 'TDX_OFFICIAL_G4DAY' and desc['package'] == original['package']
            and str(desc['previous_session']) == str(original['previous_session']), 'DAY_LINEAGE')
    raw = source(desc['package']).read_bytes()
    rows, meta = parse_package(raw, day)
    require(meta['members'] == original['members'], 'DAY_MEMBER')
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        parts = {name: archive.read(name) for name in meta['members'] if name.endswith('.md1')}
    quotes = {}
    for code in codes:
        market = {'SZ': 0, 'SH': 1, 'BJ': 2}[code[-2:]]
        value = rows.get((market, code[:6]))
        if value is None:
            continue
        bar, row, volume = value
        if volume <= 0 or bar['amount'] <= 0 or not (0 < bar['low'] <= min(bar['open'], bar['close'])
                <= max(bar['open'], bar['close']) <= bar['high']):
            continue
        pre = struct.unpack_from('<d', parts[row['md1_member']['name']], row['md1_byte_offset'] + 4)[0]
        quotes[code] = (money(pre), money(bar['close']))
    return int(desc['previous_session']), quotes, desc['package']['sha256']


def _parents(config, wanted):
    """Follow only the admitted digest chain. A missing receipt never counts as a zero event."""
    by_day = {config['target_date']: config}
    pending = set(wanted)
    for _ in range(12):
        ref = config['previous_metadata']
        try:
            old = load(ref)
        except (fc.QfqGateError, ValueError, KeyError, TypeError, OSError):
            return  # Lost predecessor, retain unresolved routes. Never skip a link.
        day = old['asof_date']
        if (not isinstance(day, int) or day >= config['target_date']
                or old.get('status') not in ('READY_RESEARCH_CACHE', fc.QUALIFIED_NO_PROVIDER_CACHE)
                or old.get('schema') != fc.RESEARCH_CARRY_SCHEMA or old.get('historical_PIT') is not False
                or old.get('RESEARCH_ONLY') is not True
                or any(old.get(k) is not False for k in ('production_allowed','orders_sent','buy_gate_updated'))):
            break
        if old['status'] == fc.QUALIFIED_NO_PROVIDER_CACHE and old.get('no_provider_refresh') is not True:
            return
        try:
            parent = load(old['configuration'])
        except (fc.QfqGateError, ValueError, KeyError, TypeError, OSError):
            return
        if (parent['target_date'] != day or parent['current_detector'] != config['prior_detector']
                or fc.canonical_sha(parent['current_detector']) != old['detector_binding']):
            break
        by_day[day] = parent
        found = {}
        for code in tuple(pending):
            item = old['symbols'].get(code, {})
            if item.get('status') in (fc.RESEARCH_CARRY_LABEL, 'OK', 'EMPTY', 'UNSUPPORTED_MARKET'):
                found[code] = item
                pending.remove(code)
        if found:
            yield day, ref, parent, found, by_day
        if not pending:
            break
        config = parent


def _replay(code, anchor, date, baseline, current, by_day, quotes, terms):
    require(baseline == [r for r in current if r[1] <= anchor], 'HISTORICAL_EVENT_CHANGED')
    recent = [r for r in current if anchor < r[1] <= date]
    require(len({r[1] for r in recent}) == len(recent), 'DUPLICATE_EVENT')
    events, evidence = [], []
    for row in recent:
        ex = row[1]
        fact = terms.get(f'{code}@{ex}', {})
        require(ex in by_day, 'EVENT_SOURCE_MISSING')
        prev, prices, now_sha = quotes(ex)
        if fact.get('kind') == 'reorganization' and prev in by_day and code not in quotes(prev)[1]:
            prev = quotes(prev)[0]
            require(prev == fact['last_session'], 'REORG_SUSPENSION')
        require(prev in by_day and anchor <= prev < ex and code in prices, 'EX_SESSION_UNBOUND')
        _, last, old_sha = quotes(prev)
        require(code in last, 'CLOSE_UNBOUND')
        event = adjustment(row, last[code][1], prices[code][0], terms)
        events.append(event)
        evidence.append(dict(event=event, terms=fact, prior_session=prev, prior_package=old_sha,
                             ex_package=now_sha, reference=str(prices[code][0]), close=str(last[code][1])))
    return events, evidence


def recover(plans, config, config_ref, sync, identities, exceptional):
    policy = config['local_event_recovery']
    target = config['target_date']
    require(policy['schema'] == 'a_daily_verified_event_recovery.v1'
            and target >= policy['effective_from'], 'POLICY_TARGET')
    eligible = {'CACHE_MISSING_OR_INVALID','OFFICIAL_FULL_ROW_CHANGE','OFFICIAL_EVENT_EFFECTIVE_WINDOW'}
    wanted = {k for k, item in plans.items() if item['route'] == 'REFRESH_REQUIRED'
              and set(item['reasons']) <= eligible and k not in exceptional
              and sync.get(k, {}).get('classification') == 'ACCEPTED'
              and sync[k].get('target_date_ready') is True and not sync[k].get('quarantine')
              and sync[k].get('last_date_after') == target}
    if not wanted:
        return
    current = effective_rows(config['current_detector'], wanted, target)
    for anchor, ref, parent, records, by_day in _parents(config, wanted):
        @lru_cache(maxsize=12)
        def quotes(date):
            return _quotes(by_day[date], wanted)
        try:
            old_ids = load(parent['current_identities'])
            require(old_ids['asof_date'] == anchor, 'ANCHOR_IDENTITY_DATE')
            before = effective_rows(parent['current_detector'], records, anchor)
        except (fc.QfqGateError, ValueError, KeyError, TypeError, OSError):
            continue
        for code, item in records.items():
            try:
                identity = identities.get(code)
                require(identity == dict(code=code, market=code[-2:], provider_request_code=code[-2:]+'.'+code[:6])
                        and old_ids['symbols'].get(code) == identity, 'ANCHOR_IDENTITY')
                if code.endswith('.BJ'):
                    source(dict(path=sync[code]['path'],sha256=sync[code]['source_sha256_after']))
                    receipt = fc._known_prior_bj_route(code, item, ref, target)
                    require(receipt is not None, 'BJ_PROOF')
                    plans[code] = dict(route='PREQUERY_EXCLUSION', receipt=receipt)
                    continue
                prior_events, prior_basis = [], []
                if item['status'] == fc.RESEARCH_CARRY_LABEL:
                    require(item.get('schema') == fc.RESEARCH_CARRY_SCHEMA
                            and item.get('provider_revision_coverage') == 'CANNOT_CONFIRM'
                            and all(item.get('original_' + key) == item['original_provider_receipt'][key]
                                    for key in ('capture_date','asof_date','queried_at'))
                            and item.get('ts_code') == code and item.get('target_date') == anchor
                            and item.get('identity_binding') == identity and item.get('historical_PIT') is False
                            and item.get('provider_queried_for_this_record') is False
                            and not item.get('historical_official_cash')
                            and item['verification']['current_detector_binding'] == fc.canonical_sha(parent['current_detector']),
                            'ANCHOR_PROOF')
                    original = item['original_provider_receipt']
                    require(item['original_provider_response'] == original['response'], 'ANCHOR_RESPONSE')
                    prior_basis = item.get('local_evidence', [])
                    prior_events = [b['event'] for b in prior_basis]
                else:
                    original = item
                fc._provider_original(original, code)
                require(max(original['asof_date'], original['capture_date']) <= anchor, 'ORIGINAL_DATE')
                raw = load(original['response'])
                require(not fc._event_rows(raw['rows'], target, anchor), 'PROVIDER_EVENT_CONFLICT')
                extra, proof = _replay(code, anchor, target, before[code], current[code], by_day, quotes,
                                       policy['issuer_terms'])
                combined = fc._event_rows(raw['rows'], target, 19000101) + prior_events + extra
                require([i['ex_date'] for i in combined] == sorted({i['ex_date'] for i in combined}), 'EVENT_COLLISION')
                decision = dict(schema=fc.RESEARCH_CARRY_SCHEMA, status=fc.RESEARCH_CARRY_LABEL,
                    label=fc.RESEARCH_CARRY_LABEL, ts_code=code, target_date=target,
                    original_provider_receipt=original, original_provider_response=original['response'],
                    original_capture_date=original['capture_date'],original_asof_date=original['asof_date'],
                    original_queried_at=original['queried_at'],identity_binding=identity,
                    prior_valid_through=anchor,parent_metadata=ref,configuration=config_ref,
                    verification=dict(target_date=target,prior_detector_binding=fc.canonical_sha(parent['current_detector']),
                        current_detector_binding=fc.canonical_sha(config['current_detector']),
                        decision_basis='BOUND_TDX_LOCAL_EVENT_RECONCILIATION',
                        source_capture=config['current_detector']['capture'],
                        source_coverage_end_date=config['current_detector']['coverage_end_date'],
                        original_refresh_reasons=plans[code]['reasons']),
                    local_evidence=prior_basis + proof, provider_queried_for_this_record=False,
                    provider_revision_coverage='CANNOT_CONFIRM',
                    provider_revision_scope_limit=config['provider_only_exception_scope'],
                    historical_PIT=False,RESEARCH_ONLY=True,production_allowed=False,
                    buy_gate_updated=False,orders_sent=False)
                plans[code] = dict(route=fc.RESEARCH_CARRY_LABEL, receipt=decision)
            except (Gap,fc.QfqGateError,KeyError,ValueError,ArithmeticError,TypeError,OSError) as err:
                plans[code]['reasons'].append('LOCAL_EVENT_UNRESOLVED:' + (str(err) if isinstance(err, Gap) else type(err).__name__))

