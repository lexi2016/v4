"""V5-128 premarket selection. This entrypoint never opens labels or T-session data."""
from __future__ import annotations

import argparse
import bisect
from collections import Counter, defaultdict
from datetime import date, datetime, time
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import sys
from unicodedata import normalize
from zoneinfo import ZoneInfo


HERE = Path(__file__).resolve()
SOURCE_ROOT = HERE.parents[1] / 'source'
PREVIOUS = Path.home() / 'Desktop/待删除文件夹/V5_127_DATA_AND_B1_20261207/b_diag/freeze_candidates.py'
PREVIOUS_SHA = 'df454c49ecb810d2417b47c2ae8e6b2946d913b5e748b79187f3d9146c82e8f2'
COMMON_READER_SHA = '7028625fa61234813eb12cecc738dbe28d32214c00dcb7c25c189f653ca1ec6f'
CST = ZoneInfo('Asia/Shanghai')
DAY = date(2026, 12, 7)
DIAGNOSTIC = 'DEV_DIAGNOSTIC_1207'
AUCTION_STATUS = 'AUCTION_UNAVAILABLE / NOT_EVALUABLE'
POOLS = ('A1', 'A2')
RULES = {
    'id': 'V5_128_B1V2_PREFROZEN',
    'cap_each_pool': 25,
    'topic_cap': 6,
    'min_source_articles': 2,
    'size_max_yi': 300,
    'missing_size_d1_amount_max_yi': 20,
    'ma20_structure_volume_ratio_min': 1.10,
    'ma20_structure_volume_ratio_max': 1.80,
    'mid_dist_ma20_max': 0.12,
    'mid_dist_ma60_max': 0.15,
    'mid_ret20_max': 0.20,
    'healthy_amount_min_yi': 0.50,
    'healthy_close_range_position_min': 0.50,
    'healthy_d1_return_min': -0.02,
    'score_weights': {'consensus': 30, 'hard_issuer': 20, 'ret1_rank': 15,
                      'ret4_rank': 15, 'abs_log_volume_ratio_rank': 20},
    'rank_reference': 'Uncapped post-size and post-risk domain, pooled across A1/A2; midranks, missing rank=0.',
    'score_order': 'Score descending, hard issuer descending, theme article count descending, exact security code ascending.',
}
# Keep each leaf in exactly one independent economic family. Related themes
# share a single vote/slot, even when the original authors used several tags.
FAMILIES = {
    'DIGITAL_INFRA': ('数字基础设施（算力、半导体、存储、光互联）',
                      ('COMPUTE', 'SEMICONDUCTOR_STORAGE', 'OPTICAL')),
    'QUANTUM_TRUST': ('量子与后量子网络安全', ('QUANTUM_CYBER',)),
    'AUTOMATION_MOBILITY': ('智能装备与出行（机器人、智驾）', ('HUMANOID', 'AUTONOMOUS_DRIVING')),
    'COMMERCIAL_SPACE': ('商业航天与卫星基础设施', ('COMMERCIAL_SPACE',)),
    'DOMESTIC_CONSUMPTION': ('内需消费（食品、零售、文娱）', ('CONSUMPTION',)),
    'ISSUER_EVENTS': ('硬公告与股权变动（仅公告发行人）', ()),
}
CONSUMPTION_EVENTS = (
    ('holiday_film_demand', r'《复仇者联盟5》预售票房突破1亿元'),
)
CONSUMPTION_BLOCKS = {'DAE3': '白酒概念', 'C58D': '预制菜', 'DB70': '乳业', 'D2A5': '无人零售'}
ISSUER_SECTIONS = (
    (r'No\s*4\s*[：:]\s*公告精选', r'No\s*5\s*[：:]'),
    (r'No\s*\.\s*2\s*公告精选', r'本周解禁市值|No\s*\.\s*3|3\s*、\s*股权收购'),
    (r'4\s*、\s*公司公告\s*1\s*[）)]\s*重大事项', r'7\s*[）)]\s*互动平台|5\s*、\s*股指'),
)
ISSUER_TYPES = {
    'CONTROL_OR_EQUITY_TRANSFER': r'协议转让|公开征集转让|(?:控股股东|实际控制人|实控人).{0,35}(?:变更|改变)|无实控人|股权划转|换股.{0,25}权益变动',
    'ACQUISITION_REORGANIZATION': r'收购|发行股份购买|资产重组|定增收购|取得.{0,70}股权',
    'MATERIAL_ASSET_DISPOSAL': r'出售.{0,70}(?:股权|资产)|重大资产出售',
    'MATERIAL_CONTRACT': r'中标|签(?:订|署)(?:合同|协议|订单)|重大合同',
    'CLINICAL_REGULATORY_MILESTONE': r'药品获批|药品注册证书|获批上市|临床试验批准|取得批件',
}
IDENTITY_RISK = {'PRIOR_ST_UNKNOWN', 'ST_OR_DELIST', 'PRIOR_DATE_STOCK_NAME_UNVERIFIED_OR_MISMATCH',
                 'PRIOR_ASOF_QUOTE_MISSING', 'PRIOR_LIMIT_STATUS_UNVERIFIED_OR_CONFLICT'}
LEGACY_RISK = {'STATIC_RISK_INPUT_UNVERIFIED', 'EXTENDED_HEAVY_VOLUME_BEAR', 'BROKEN_WEAK_STRUCTURE'}
SIZE_COLUMNS = ('market_cap_yi', 'float_market_cap_yi', 'total_share_10k', 'float_share_10k',
                'finance_source_date', 'static_fundamental_source', 'turnover_rate_status')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def load_base():
    require(sha(PREVIOUS.read_bytes()) == PREVIOUS_SHA, 'V5127_RULE_SOURCE_HASH')
    spec = importlib.util.spec_from_file_location('v5127_premarket_only', PREVIOUS)
    prior = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prior)
    return prior, prior.load_frozen_rules()


def announcement_section(body):
    for start_re, stop_re in ISSUER_SECTIONS:
        start = re.search(start_re, body, flags=re.IGNORECASE)
        if start:
            following = body[start.end():]
            stop = re.search(stop_re, following, flags=re.IGNORECASE)
            return start.end(), following[:stop.start()] if stop else following
    return None


def issuer_events(articles, aliases):
    # Exact issuer prefix of an announcement item. NFKC handles wide punctuation;
    # optional inter-character spaces reflect the owner's flattened article text.
    chinese = re.compile(r'[\u3400-\u9fff]')
    ordered = [x for x in sorted(aliases, key=lambda k: (-len(k), k))
               if len(x) >= 2 and chinese.search(x) and len(aliases[x]) == 1]
    prefix = re.compile(r'(?<![^\s、。；)）])(' + '|'.join(
        r'\s*'.join(re.escape(c) for c in alias) for alias in ordered) + r')\s*[：:]')
    grouped = defaultdict(dict)
    sections = []
    for article in articles:
        aid, body = article['article_id'], normalize('NFKC', article['body'])
        bound = announcement_section(body)
        if bound is None:
            continue
        offset, section = bound
        sections.append({'article_id': aid, 'offset': offset, 'end_offset': offset + len(section),
                         'section_sha256': sha(section.encode())})
        matches = list(prefix.finditer(section))
        for index, match in enumerate(matches):
            stop = matches[index + 1].start() if index + 1 < len(matches) else len(section)
            paragraph = re.split(r'\s+(?:[一二三四五六七八九十]+、|\d+\)|涨停复盘)',
                                 section[match.end():stop], maxsplit=1)[0].strip()
            if not 4 <= len(paragraph) <= 350:
                continue
            alias = re.sub(r'\s+', '', match[1])
            code = next(iter(aliases[alias]))
            text = re.sub(r'\s+', '', paragraph)
            if re.match(r'(?:拟)?(?:终止|撤回|取消|否决|未通过)', text):
                continue
            event_type = next((kind for kind, pattern in ISSUER_TYPES.items() if re.search(pattern, text)), None)
            if not event_type:
                continue
            grouped[(code, event_type)].setdefault(aid, {'offset': offset + match.start(),
                'issuer_alias': alias, 'announcement_sha256': sha(text.encode()),
                'qualifier': 'PROPOSED_OR_PENDING' if re.search(r'拟|筹划|可能|意向', text) else 'ARTICLE_REPORTED'})
    return ([{'event_id': f'issuer:{code}:{kind}', 'ts_code': code, 'event_family': kind, 'support': group}
             for (code, kind), group in sorted(grouped.items())], sections)


def topic_catalog(prior, articles, hard_events):
    leaf, _ = prior.extract_themes(articles)
    leaf_events = {entry['theme']: entry['events'] for entry in leaf}
    for event_id, expression in CONSUMPTION_EVENTS:
        evidence = {}
        for article in articles:
            body = prior.normalize_body(article['body'])
            match = re.search(expression, body)
            if match:
                evidence[article['article_id']] = {'position': match.start(),
                                                 'anchor_sha256': sha(match[0].encode())}
        if evidence:
            leaf_events['CONSUMPTION'].append({'event_id': event_id, 'support': evidence})
    all_rows = []
    for family, (label, components) in FAMILIES.items():
        events = ([e for key in components for e in leaf_events[key]] if components else hard_events)
        evidence = sorted({aid for e in events for aid in e['support']})
        all_rows.append(dict(theme=family, label=label, merged_leaf_themes=list(components),
                             article_ids=evidence, article_count=len(evidence),
                             corroborated_event_count=sum(len(e['support']) >= 2 for e in events),
                             event_count=len(events), events=events))
    ids = [e['event_id'] for row in all_rows for e in row['events']]
    require(len(ids) == len(set(ids)), 'CROSS_FAMILY_EVENT_DOUBLE_COUNT')
    all_rows.sort(key=lambda row: (-row['article_count'], -row['corroborated_event_count'],
                                  -row['event_count'], row['theme']))
    qualified = [row for row in all_rows if row['article_count'] >= RULES['min_source_articles']]
    return all_rows, qualified[:RULES['topic_cap']]


def membership(prior, top, articles, hard_events, master, frozen):
    meta, names, contents = prior.parse_ths_snapshot()
    global_map = defaultdict(dict)
    blocks = {}
    for row in top:
        family = row['theme']
        entries = {}
        if family == 'DOMESTIC_CONSUMPTION':
            entries.update(CONSUMPTION_BLOCKS)
        else:
            for leaf in row['merged_leaf_themes']:
                block = prior.CONCEPTS.get(leaf)
                if block:
                    entries.update(block[1])
        blocks[family] = []
        for block_id, label in entries.items():
            require(names.get(block_id) == label and contents.get(block_id), f'THS_BLOCK_MISMATCH:{block_id}')
            codes = set()
            rejected = 0
            for token in contents[block_id].split(','):
                market, _, code = token.partition(':')
                kind = prior.CONCEPT_MARKETS.get(market)
                if not (kind and len(code) == 6 and code.isascii() and code.isdigit() and code.startswith(kind[1])):
                    rejected += 1
                else:
                    codes.add(f'{code}.{kind[0]}')
            for code in codes:
                global_map[code][family] = row
            blocks[family].append({'block_id': block_id, 'label': label, 'source_members': len(codes),
                                   'non_a_or_empty_tokens': rejected})
        if family == 'DOMESTIC_CONSUMPTION':
            # Dated equities explicitly linked by the author to a consumer
            # theme; avoids relying on the old vendor for retail classification.
            aliases = master[1]
            matcher = re.compile('|'.join(re.escape(x) for x in sorted(aliases, key=lambda x: (-len(x), x))))
            for article in articles:
                consumer = re.search(r'三、大消费.{0,470}?相关个股[：:](.{0,170}?)(?=四、半导体)|'
                                     r'4\s*、\s*消费\s*[（(]\s*\d+\s*[）)]\s*1\s*板[：:](.{0,100}?)(?=事件)',
                                     article['body'], flags=re.DOTALL)
                if not consumer:
                    continue
                picked = sorted(frozen.aliases_in(consumer[1] or consumer[2], matcher, aliases, master[2]))
                for code in picked:
                    global_map[code][family] = row
                blocks[family].append({'direct_context': article['article_id'], 'source_members': len(picked),
                                       'codes': picked})
    hard_row = next(row for row in top if row['theme'] == 'ISSUER_EVENTS') if any(
        row['theme'] == 'ISSUER_EVENTS' for row in top) else None
    for event in hard_events:
        code = event['ts_code']
        global_map[code]
        if hard_row:
            global_map[code]['ISSUER_EVENTS'] = hard_row
    return meta, global_map, blocks


def number(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def ratio(numerator, denominator):
    a, b = number(numerator), number(denominator)
    return None if a is None or b is None or b <= 0 else a / b


def dated_at_or_before(value, prior):
    try:
        return date.fromisoformat(str(value)[:10]) <= prior
    except ValueError:
        try:
            return datetime.strptime(str(value), '%Y%m%d').date() <= prior
        except ValueError:
            return False


def size_gate(native, paired, prior):
    close = number(native.get('close'))
    amount = ratio(native.get('amount'), 100_000_000)
    paired_close = number(paired.get('close'))
    aligned = close is not None and paired_close is not None and abs(close - paired_close) < .005
    caps = {}
    fundamentals_dated = dated_at_or_before(paired.get('finance_source_date'), prior)
    shares_dated = paired.get('turnover_rate_status') == 'GBBQ_DATED_SNAPSHOT'
    if aligned and fundamentals_dated:
        for label, cap_key, shares_key in (('total', 'market_cap_yi', 'total_share_10k'),
                                          ('float', 'float_market_cap_yi', 'float_share_10k')):
            cap, shares = number(paired.get(cap_key)), number(paired.get(shares_key))
            if cap is not None and cap > 0:
                caps[label] = {'yi': cap, 'basis': 'DATED_SELECTOR_CAP'}
            elif shares is not None and shares > 0:
                caps[label] = {'yi': close * shares / 10_000, 'basis': 'RAW_CLOSE_X_DATED_SELECTOR_SHARES'}
    float_shares = number(paired.get('float_share_10k'))
    if aligned and shares_dated and 'float' not in caps and float_shares is not None and float_shares > 0:
        caps['float'] = {'yi': close * float_shares / 10_000, 'basis': 'RAW_CLOSE_X_GBBQ_DATED_FLOAT_SHARES'}
    if caps:
        ok = all(cap['yi'] <= RULES['size_max_yi'] for cap in caps.values())
        status = 'PASS_KNOWN_DATED_CAP' if ok else 'REJECT_DESCENDING_SIZE_DATED_CAP'
    elif amount is not None and amount > 0:
        ok = amount <= RULES['missing_size_d1_amount_max_yi']
        status = 'PASS_D1_AMOUNT_PROXY' if ok else 'REJECT_D1_AMOUNT_PROXY'
    else:
        ok, status = False, 'REJECT_SIZE_AND_AMOUNT_UNVERIFIABLE'
    return {'size_pass': ok, 'size_gate_status': status, 'd1_caps_yi': caps,
            'd1_amount_yi': amount, 'size_prior_close_aligned': aligned,
            'size_finance_source_date': paired.get('finance_source_date'),
            'size_turnover_rate_status': paired.get('turnover_rate_status')}


def shape_gate(row, native, prior):
    relative, d20 = number(row.get('prior_rel_volume')), number(row.get('prior_dist_ma20'))
    d60, ret20 = number(row.get('prior_dist_ma60')), number(row.get('prior_ret20'))
    ret = ratio(native.get('close'), native.get('pre_close'))
    ret = ret - 1 if ret is not None else None
    close, low, high = map(number, (native.get('close'), native.get('low'), native.get('high')))
    close_position = ((close - low) / (high - low) if close is not None and
                       low is not None and high is not None and high > low else None)
    build_then_settle = bool(any(x < prior.isoformat() for x in row['prior_build_sessions']) and
                             row.get('prior_volume_settled') is True)
    mild = relative is not None and RULES['ma20_structure_volume_ratio_min'] <= relative <= RULES['ma20_structure_volume_ratio_max']
    first = d20 is not None and d20 > 0 and (mild or build_then_settle)
    mid_checks = [x <= limit for x, limit in ((d60, RULES['mid_dist_ma60_max']),
                                               (ret20, RULES['mid_ret20_max'])) if x is not None]
    mid = bool(mid_checks) and all(mid_checks) and d20 is not None and d20 <= RULES['mid_dist_ma20_max']
    healthy = (ret is not None and ret >= RULES['healthy_d1_return_min'] and close_position is not None
               and close_position >= RULES['healthy_close_range_position_min'] and row['d1_amount_yi'] is not None
               and row['d1_amount_yi'] >= RULES['healthy_amount_min_yi'])
    high_consensus = bool(row['qualifying_theme_article_count'] == 3 or row['hard_announcement_event_ids'])
    second = high_consensus and mid and healthy
    return {'d1_ret': ret, 'd1_close_range_position': close_position, 'a1_shape1': first,
            'a1_shape2': second, 'a1_build_then_settle': build_then_settle, 'a1_mild_volume': mild,
            'a1_low_or_middle': mid, 'a1_healthy_liquidity_support': healthy,
            'a1_high_consensus_or_hard_issuer': high_consensus}


def midrank(sorted_values, value):
    if value is None or not sorted_values:
        return 0.0
    lo = bisect.bisect_left(sorted_values, value)
    hi = bisect.bisect_right(sorted_values, value)
    return (lo + hi) / (2 * len(sorted_values))


def rank_funnel(rows):
    domain = [row for row in rows if row['size_pass'] and row['risk_pass']]
    value_fields = {'ret1_rank': 'd1_ret', 'ret4_rank': 'prior_ret4',
                    'abs_log_volume_ratio_rank': 'd1_volume_anomaly'}
    refs = {key: sorted(v for row in domain if (v := number(row[field])) is not None)
            for key, field in value_fields.items()}
    for row in rows:
        row['uncapped_pool'] = None
        row['final_pool'] = None
        row['selection_rank'] = None
        row['selection_score'] = None
        row['selection_score_components'] = None
        if not row['size_pass']:
            row['v2_stage_status'] = 'SIZE'
            continue
        if not row['risk_pass']:
            row['v2_stage_status'] = 'RISK'
            continue
        limit_up = row.get('prior_limit_up_est') == 1
        if not limit_up and not (row['a1_shape1'] or row['a1_shape2']):
            row['v2_stage_status'] = 'A1_SHAPE'
            continue
        row['uncapped_pool'] = 'A2' if limit_up else 'A1'
        row['v2_stage_status'] = 'CAPPED'
        terms = {key: midrank(refs[key], number(row[field])) for key, field in value_fields.items()}
        terms['consensus'] = row['qualifying_theme_article_count'] / 3
        terms['hard_issuer'] = int(bool(row['hard_announcement_event_ids']))
        row['selection_score_components'] = terms
        row['selection_score'] = sum(RULES['score_weights'][key] * val for key, val in terms.items())
    by_pool = {}
    finals = {}
    for pool in POOLS:
        sub = sorted((row for row in domain if row['uncapped_pool'] == pool),
                     key=lambda row: (-row['selection_score'], -bool(row['hard_announcement_event_ids']),
                                      -row['qualifying_theme_article_count'], row['ts_code']))
        for i, row in enumerate(sub, 1):
            row['selection_rank'] = i
            if i <= RULES['cap_each_pool']:
                row['final_pool'] = pool
                row['v2_stage_status'] = 'FINAL'
        by_pool[pool] = [row['ts_code'] for row in sub]
        finals[pool] = by_pool[pool][:RULES['cap_each_pool']]
    return {'mapped': len(rows), 'size_pass': sum(x['size_pass'] for x in rows), 'risk_pass': len(domain),
            'uncapped': {key: len(val) for key, val in by_pool.items()},
            'final': {key: len(val) for key, val in finals.items()},
            'uncapped_codes': by_pool, 'final_codes': finals,
            'size_status': dict(Counter(x['size_gate_status'] for x in rows)),
            'first_fail': dict(Counter(x['v2_stage_status'] for x in rows))}


def run(day, cutoff, out):
    require(day == DAY, 'FIXED_1207_EXPERIMENT_ONLY')
    require(cutoff.time() in {time(8, 40), time(9, 15)}, 'OBSERVATION_OR_REPLAY_CLOCK_REQUIRED')
    out = out.resolve()
    require(not out.exists(), 'OUTPUT_EXISTS')
    prior_rules, v = load_base()
    common_sha_path = SOURCE_ROOT / 'infrastructure/shared_morning_news_reader.py'
    require(sha(common_sha_path.read_bytes()) == COMMON_READER_SHA, 'SHARED_CLOCK_SOURCE_HASH')
    sys.path.insert(0, str(SOURCE_ROOT))
    from infrastructure import shared_morning_news_reader

    require(Path(shared_morning_news_reader.__file__).resolve() == common_sha_path.resolve(), 'SHARED_READER_BASIS')
    authenticated = shared_morning_news_reader.SharedMorningNewsReader(v.BOARD).read(
        '20261207', as_of=cutoff, resolve_mentions=False)
    articles, board = v.board_snapshot(v.BOARD, day, cutoff)
    require(authenticated is not None and isinstance(authenticated['source_binding'], dict), 'BOARD_CLOCK_LINK_MISSING')
    require(authenticated['source_binding']['payload_sha256'] == board['payload_file_sha256'], 'BOARD_PAYLOAD_LINK_MISMATCH')
    master = v.directory(v.MASTER)
    hard, sections = issuer_events(articles, master[1])
    catalog, top = topic_catalog(prior_rules, articles, hard)
    meta, names_map, blocks = membership(prior_rules, top, articles, hard, master, v)
    require(datetime.fromisoformat(meta['local_latest_evidence_cst']) < cutoff, 'THEME_MAPPING_NOT_VISIBLE')
    hard_index = defaultdict(list)
    for event in hard:
        hard_index[event['ts_code']].append(event)
    codes = set(names_map)
    calendar = v.load_module('a_share_market_calendar', v.UPSTREAM / 'market_calendar.py')
    prior = v.prior_sessions(day, 1, calendar)[0]
    recent = v.prior_sessions(prior, 4, calendar)
    anchor = v.prior_sessions(prior, 20, calendar)[-1]
    features, panel = v.exact_projection(prior, [anchor, *sorted(recent), prior], codes, (*v.STATIC, *SIZE_COLUMNS))
    require(datetime.fromisoformat(panel['manifest_local_mtime_cst']) < cutoff, 'PANEL_NOT_VISIBLE')
    prior_limit, limit_proof = v.governed_limit_rows(v.BOARD, prior, cutoff, master[2])
    official = {}
    receipt_roll = []
    official_names = {}
    for session in [*sorted(recent), prior]:
        official[session], names, receipt = v.official_day(session, codes, cutoff)
        receipt_roll.append(receipt)
        if session == prior:
            official_names = names
    unverified_bj = sorted(code for code in codes if code.endswith('.BJ') and code not in official_names)
    for code in unverified_bj:
        del names_map[code]
    by_family = Counter(key for families in names_map.values() for key in families)
    candidates = {}
    for code, sources in sorted(names_map.items()):
        stock_events = hard_index.get(code, ())
        hard_ids = sorted({aid for event in stock_events for aid in event['support']})
        market_sources = [e for key, e in sources.items() if key != 'ISSUER_EVENTS']
        all_ids = sorted({aid for topic in market_sources for aid in topic['article_ids']} | set(hard_ids))
        qualifying_count = max((e['article_count'] for e in market_sources), default=0)
        theme_ids = sorted(key for key in sources)
        events = sorted({e['event_id'] for t in market_sources for e in t['events']}
                        | {e['event_id'] for e in stock_events})
        candidates[code] = dict(ts_code=code, name=official_names.get(code) or master[0].get(code) or code,
                                article_ids=all_ids, article_count=len(all_ids), source_routes=theme_ids,
                                board_source_anchors=events, news_supported=bool(theme_ids or hard_ids),
                                recognized_mainlines=theme_ids, hard_announcement_article_ids=hard_ids,
                                qualifying_theme_article_count=qualifying_count,
                                hard_announcement_event_ids=[e['event_id'] for e in stock_events])
    rows = v.static_stage(candidates, prior, features, recent, anchor, prior_limit, official, official_names)
    for row in rows:
        code = row['ts_code']
        native = official[prior].get(code, {})
        risk = sorted(set(row['stage_a_drop_reasons']) & (IDENTITY_RISK | LEGACY_RISK))
        row['legacy_stage_a_pool'] = row.pop('stage_a_pool')
        row['legacy_stage_a_filter_statuses'] = row.pop('stage_a_drop_reasons')
        row.pop('stage_a_selected')
        row['d1_risk_flags'] = risk
        row['risk_pass'] = not risk
        row.update(size_gate(native, features.get((code, int(v.d8(prior))), {}), prior))
        row.update(shape_gate(row, native, prior))
        rel = number(row.get('prior_rel_volume'))
        row['d1_volume_anomaly'] = abs(math.log(rel)) if rel is not None and rel > 0 else None
    funnel = rank_funnel(rows)
    mapping = {'vendor': meta, 'source_blocks': blocks, 'members_by_theme': dict(by_family),
               'distinct_verified_codes': len(rows), 'unverified_bj_excluded': unverified_bj,
               'hard_issuers': len(hard_index), 'issuer_direct_only': sum(
                   bool(hard_index.get(code)) and not any(k != 'ISSUER_EVENTS' for k in maps)
                   for code, maps in names_map.items())}
    source_binding = {'board': board, 'clock_source': authenticated['source_binding'],
                      'clock_source_sha256': COMMON_READER_SHA, 'dated_selector': panel,
                      'prior_limit_witness': limit_proof, 'native': receipt_roll,
                      'v126_rule_sha256': prior_rules.V126_SHA256, 'v127_rule_sha256': PREVIOUS_SHA}
    summary = dict(diagnostic=DIAGNOSTIC, frozen_at_cst=datetime.now(CST).isoformat(), cutoff_cst=cutoff.isoformat(),
                   date=day.isoformat(), prior_trading_date=prior.isoformat(),
                   governance=v.GOVERNANCE, data_use={'truth_loaded': False, 'target_day_price_loaded': False,
                   'target_day_attribution_loaded': False, 'auction_loaded': False},
                   auction={'B2': AUCTION_STATUS, 'B3': AUCTION_STATUS},
                   selection_rule=RULES, selection_code_sha256=sha(HERE.read_bytes()), source_binding=source_binding,
                   top6=top, theme_mapping=mapping, filter_funnel=funnel)
    detailed = dict(**summary, independent_family_catalog=catalog, issuer_sections=sections, rows=rows)
    out.mkdir(parents=False, exist_ok=False)
    frozen = out / 'candidate_freeze_no_outcomes.json'
    v.write_json(frozen, detailed)
    summary['frozen_selection_sha256'] = sha(frozen.read_bytes())
    v.write_json(out / 'candidate_freeze_receipt.json', summary)
    print(json.dumps({'diagnostic': DIAGNOSTIC, 'selection_sha256': summary['frozen_selection_sha256'],
                      'cutoff': cutoff.isoformat(), 'top': [(r['theme'], r['article_count']) for r in top],
                      'hard': mapping['hard_issuers'], 'funnel': {k: funnel[k] for k in ('mapped', 'size_pass', 'risk_pass', 'uncapped', 'final')}},
                     ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', type=date.fromisoformat, required=True)
    parser.add_argument('--cutoff', type=time.fromisoformat, required=True)
    parser.add_argument('--stage-a-only', action='store_true', required=True)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    run(args.date, datetime.combine(args.date, args.cutoff, CST), args.out)


if __name__ == '__main__':
    main()
