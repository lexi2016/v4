"""V5-127 selection only. Uses no current-day outcomes, attribution or truth labels."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
import hashlib
import re
from pathlib import Path
import sys
from unicodedata import normalize
from zoneinfo import ZoneInfo


SELF = Path(__file__).resolve()
ROOT = SELF.parents[1]
V126_PATH = Path.home() / 'Desktop/待删除文件夹/V5_126_BUGFIX_20261207/source/ops/v5_126_board_dryrun.py'
V126_SHA256 = '9a4ef0ff88be3fce7d89d942b01b4ef5efca243d045256684e1d017ceb00dce1'
THS_PATH = Path.home() / 'Library/Containers/cn.com.10jqka.macstock/Data/Documents/BlockUpdate/block_conception.ini'
THS_SHA256 = 'd0b6aba0847741efbb90e7fa783925c5cb4431472533c9344d2143c5034bdeb0'
CST = ZoneInfo('Asia/Shanghai')
DAY = date(2026, 12, 7)
CUTOFF = datetime(2026, 12, 7, 9, 15, tzinfo=CST)
DIAGNOSTIC = 'DEV_DIAGNOSTIC_1207'
CAPS = {'A1': 25, 'A2': 25}
CONCEPT_MARKETS = {
    '17': ('SH', ('60', '68')), '22': ('SH', ('60', '68')),
    '33': ('SZ', ('00', '30')), '-105': ('BJ', ('92',)), '-111': ('BJ', ('83',)),
}
# Each entry names the same underlying event even if several writers use different wording.
# Price movement and standalone stock recommendations do not vote as theme catalysts.
EVENTS = {
    'QUANTUM_CYBER': (
        ('quantum_error_correction', r'量子纠错领域|量子纠错领域达到'),
        ('openai_anthropic_pqc_timeline', r'(?:Anthropic.{0,40}OpenAI|OpenAI.{0,40}Anthropic).{0,120}(?:后量子密码(?:迁移|\(PQC\)迁移)|提前至2027年上半年完成)'),
        ('browser_p256_trust_cutoff', r'2027年3月15日.{0,36}(?:P256|P-256)'),
        ('boe_pqc_guidance', r'英国央行敦促贷款机构.{0,28}后量子'),
        ('italy_national_pqc_guidance', r'意大利网络安全局同日要求各机构升级加密系统'),
    ),
    'COMPUTE': (
        ('bytedance_seed_local_cards', r'字节Seed(?:团队|管理层)?(?::|表示).{0,12}?(?:国产卡|国内算力卡)未来.{0,35}规模训练'),
        ('wuhan_compute_vouchers', r'武汉1亿元算力券开放申领'),
        ('guangdong_compute_15th_plan', r'广东省算力发展.{0,12}十五五'),
        ('telecom_xing41_aligned_training', r'基于昇腾超节点训练.{0,24}Xing4\.1-Preview'),
        ('indium_server_optical_demand', r'算力金属.{0,18}铟价格大(?:幅上涨|涨350%)'),
        ('shengten_production_inference', r'开源生产级昇腾推理代码'),
    ),
    'SEMICONDUCTOR_STORAGE': (
        ('samsung_ddr5_substrate_quote', r'DDR5封装基板价格上调约15%'),
        ('us_match_equipment_controls', r'Match法案是否落地进入关键节点|管制范围延伸至受控设备的零部件'),
        ('china_bonding_design_controls_report', r'采用键合\(Bonding\)技术的半导体设计技术实施出口限制'),
        ('tsmc_capacity', r'台积电表示,?当前晶圆产能已无额外分配空间'),
        ('sk_lpddr5x_discontinuation_plan', r'SK海力士计划于2027年停止生产24GBLPDDR5X'),
        ('validated_hbm_packaging', r'完成三星电子.{0,30}美光三家HBM认证'),
        ('semi_supply_growth_forecast', r'高盛预计,?2028年晶圆制造设备支出'),
    ),
    'HUMANOID': (
        ('tesla_uk_optimus_display', r'OptimusV2\.5首次面向英国公众开放展示'),
        ('tesla_optimus_scale_timing', r'2027年(?:的)?(?:四季度|第四季度).{0,31}(?:规模化生产|量产|有望实现规模化生产|100万台)'),
        ('optimus_gen3_hand', r'OptimusGen3新款灵巧手曝光'),
    ),
    'COMMERCIAL_SPACE': (
        ('cnsa_reusable_rocket_standard', r'发布《重复使用运载火箭标准体系\(1\.0版\)》'),
        ('cnsa_pilot_platform_directory', r'(?:发布|印发)《?首批?商业航天公共试验与中试验证平台目录|(?:发布|印发)《?商业航天公共试验与中试验证平台目录'),
        ('constellation_capacity_transaction', r'交易金额最高达513亿美元,?卫星互联网与发射产能建设'),
    ),
    'AUTONOMOUS_DRIVING': (
        ('tesla_fsd_china_notice', r'特斯拉FSD辅助驾驶将向中国车主陆续推送|FSD入华点评'),
        ('guangdong_connected_vehicle_hearing', r'广东省智能网联汽车发展促进条例.{0,24}听证会'),
        ('europe_fsd_approval_watch', r'FSD在欧洲的大范围获批'),
    ),
    'CONSUMPTION': (
        ('domestic_consumption_policy_meeting', r'中央经济工作会议.{0,25}坚持内需主导|中央经济工作会议.{0,15}内需政策有望发力'),
        ('deposit_rate_reduction', r'中长期定存挂牌利率普遍下调'),
    ),
    'BCI': (('national_bci_data_centre_project', r'国家级脑机接口数据中心启动筹建'),),
    'HNB': (('hnb_standards_milestone', r'(?:加热不燃烧|加热卷烟|新型烟草|电子烟|HNB).{0,26}(?:国家标准|国标|标准发布)'),),
    'POWER': (('xinjiang_750kv_gis_forecast', r'十五五新疆750KV环网GIS需求量预计为十四五的两倍'),),
    'OPTICAL': (
        ('high_speed_optical_source_sample', r'可满足800G、1\.6T光模块光源需求'),
    ),
}
CONCEPTS = {
    'QUANTUM_CYBER': ('量子与后量子网络安全', {'D6D9': '量子科技', 'DB88': '网络安全'}),
    'COMPUTE': ('国产算力与数据中心', {'C549': '东数西算(算力)', 'C066': '算力租赁', 'CA62': '数据中心(AIDC)', 'C07A': '液冷服务器', 'BFF2': '华为昇腾'}),
    'SEMICONDUCTOR_STORAGE': ('半导体、存储与封装', {'DB14': '芯片概念', 'D005': '存储芯片'}),
    'HUMANOID': ('人形机器人与灵巧手', {'BF29': '人形机器人'}),
    'COMMERCIAL_SPACE': ('商业航天与可复用火箭', {'BCCD': '商业航天'}),
    'AUTONOMOUS_DRIVING': ('自动驾驶与FSD', {'D5D0': '无人驾驶'}),
    'CONSUMPTION': ('内需消费与食品', {'DAE3': '白酒概念', 'C58D': '预制菜'}),
    'OPTICAL': ('光通信', {'BC14': '光纤概念'}),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check(condition, reason):
    if not condition:
        raise SystemExit(reason)


def load_frozen_rules():
    import importlib.util

    check(sha(V126_PATH.read_bytes()) == V126_SHA256, 'V126_RULE_FILE_CHANGED')
    spec = importlib.util.spec_from_file_location('v126_rules', V126_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def normalize_body(body):
    return re.sub(r'\s+', '', normalize('NFKC', body))


def extract_themes(articles):
    texts = {article['article_id']: normalize_body(article['body']) for article in articles}
    rows = []
    event_ids = [event for aliases in EVENTS.values() for event, _ in aliases]
    check(len(event_ids) == len(set(event_ids)), 'DUPLICATE_GLOBAL_EVENT_ID')
    for theme, aliases in EVENTS.items():
        events = []
        for event, pattern in aliases:
            matches = {}
            for article_id, text in texts.items():
                match = re.search(pattern, text, re.IGNORECASE)
                if match:
                    anchor = match.group()
                    matches[article_id] = dict(offset_normalized=match.start(), anchor=anchor[:35], anchor_sha256=sha(anchor.encode('utf8')))
            if matches:
                events.append(dict(event_id=event, support=matches))
        article_ids = sorted({key for event in events for key in event['support']})
        rows.append(dict(theme=theme, label=CONCEPTS.get(theme, (theme,))[0], article_ids=article_ids,
                         article_count=len(article_ids), corroborated_event_count=sum(len(event['support']) >= 2 for event in events),
                         event_count=len(events), events=events))
    priority = lambda row: (-row['article_count'], -row['corroborated_event_count'], -row['event_count'], row['theme'])
    rows.sort(key=priority)
    final = [row for row in rows if row['article_count'] >= 2 and row['corroborated_event_count'] >= 1][:5]
    return rows, final


def parse_ths_snapshot():
    original_stat = THS_PATH.stat()
    raw = THS_PATH.read_bytes()
    latest_stat = THS_PATH.stat()
    check((original_stat.st_mtime_ns, original_stat.st_size, original_stat.st_ino) ==
          (latest_stat.st_mtime_ns, latest_stat.st_size, latest_stat.st_ino), 'THS_SOURCE_MUTATED_DURING_READ')
    check(sha(raw) == THS_SHA256, 'THS_SOURCE_SHA_MISMATCH')
    birth = datetime.fromtimestamp(original_stat.st_birthtime, CST)
    mtime = datetime.fromtimestamp(original_stat.st_mtime, CST)
    body = raw.decode('gb18030')
    match = re.search(r'^ConfigVer=(\d{8})\.(\d{6})\|\d{8}\s*$', body, re.M)
    check(match is not None, 'THS_VENDOR_VERSION_MISSING')
    vendor_time = datetime.strptime(''.join(match.groups()), '%Y%m%d%H%M%S').replace(tzinfo=CST)
    check(max(birth, mtime, vendor_time) < CUTOFF, 'THS_NOT_PREMARKET_KNOWN')
    metadata = dict(path=str(THS_PATH), sha256=sha(raw), vendor_config_version=match.group().strip().split('=', 1)[1],
                    vendor_version_cst=vendor_time.isoformat(), file_birthtime_cst=birth.isoformat(),
                    file_mtime_cst=mtime.isoformat(), local_latest_evidence_cst=max(birth, mtime, vendor_time).isoformat(),
                    market='A', known_version_not_current_membership=True, age_days=(DAY-vendor_time.date()).days)
    _, section = body.split('[BLOCK_NAME_MAP_TABLE]', 1)
    code_names, rows = section.split('[BLOCK_STOCK_CONTEXT]', 1)
    names = dict(line.split('=', 1) for line in code_names.splitlines() if '=' in line)
    contents = dict(line.split('=', 1) for line in rows.splitlines() if '=' in line)
    return metadata, names, contents


def expand_mapping(themes):
    metadata, names, contents = parse_ths_snapshot()
    by_code = defaultdict(list)
    theme_counts = {}
    unmapped_themes = []
    for theme in themes:
        item = CONCEPTS.get(theme['theme'])
        if item is None:
            unmapped_themes.append(theme['theme'])
            continue
        code_list = set()
        block_counts = []
        for block_id, expected_name in item[1].items():
            check(names.get(block_id) == expected_name and contents.get(block_id), f'THS_BLOCK_NOT_AT_FROZEN_ID:{block_id}')
            block = set()
            rejected = []
            tokens = contents[block_id].split(',')
            for token in tokens:
                prefix, _, digits = token.partition(':')
                market = CONCEPT_MARKETS.get(prefix)
                if not (market and digits.isascii() and len(digits) == 6 and digits.isdigit() and digits.startswith(market[1])):
                    rejected.append(token)
                    continue
                block.add(f'{digits}.{market[0]}')
            block_counts.append(dict(block_id=block_id, name=expected_name, raw_members=len(tokens), distinct_a_shares=len(block), rejected_tokens=rejected))
            code_list.update(block)
        for code in code_list:
            by_code[code].append(theme)
        theme_counts[theme['theme']] = dict(distinct_a_shares=len(code_list), blocks=block_counts)
    metadata.update(theme_counts=theme_counts, unmapped_themes=unmapped_themes, distinct_a_shares=len(by_code))
    return metadata, by_code


def comparison_items(b0, mapping, official_names, master_names):
    rows = {}
    for code, matches in sorted(mapping.items()):
        seen = b0.get(code, {})
        strongest = matches[0]
        all_themes = [x['theme'] for x in matches]
        rows[code] = dict(
            ts_code=code, name=seen.get('name') or official_names.get(code) or master_names.get(code) or code,
            article_ids=strongest['article_ids'], article_count=strongest['article_count'],
            source_routes=['DATED_PUBLIC_THS_CONCEPT'],
            board_source_anchors=[event['event_id'] for event in strongest['events']],
            news_tier=f"{strongest['article_count']}/3", news_supported=True,
            recognized_mainlines=all_themes, hard_announcement_article_ids=seen.get('hard_announcement_article_ids', []),
        )
    return rows


def stage_funnel(rows):
    picks = sorted((row for row in rows if row['stage_a_selected']), key=lambda row: (
        -row['article_count'], -len(row['hard_announcement_article_ids']),
        -(row['prior_limit_board_count_est'] or 0), row['ts_code']))
    by_pool = {pool: [row for row in picks if row['stage_a_pool'] == pool] for pool in CAPS}
    finalists = {pool: [row['ts_code'] for row in by_pool[pool][:cap]] for pool, cap in CAPS.items()}
    risk_codes = {'PRIOR_ASOF_QUOTE_MISSING', 'ST_OR_DELIST', 'PRIOR_ST_UNKNOWN',
                  'PRIOR_DATE_STOCK_NAME_UNVERIFIED_OR_MISMATCH', 'STATIC_RISK_INPUT_UNVERIFIED',
                  'EXTENDED_HEAVY_VOLUME_BEAR', 'BROKEN_WEAK_STRUCTURE'}
    after_news = [row for row in rows if row['news_supported']]
    after_identity_quote = [row for row in after_news if all(flag not in row['stage_a_drop_reasons'] for flag in {
        'PRIOR_ASOF_QUOTE_MISSING', 'ST_OR_DELIST', 'PRIOR_ST_UNKNOWN', 'PRIOR_DATE_STOCK_NAME_UNVERIFIED_OR_MISMATCH'})]
    after_risk = [row for row in after_news if not risk_codes.intersection(row['stage_a_drop_reasons'])]
    counts = dict(
        initial_candidate_count=len(rows), news_gate_pass=len(after_news), identity_quote_st_gate_pass=len(after_identity_quote),
        risk_ohlcv_st_gate_pass=len(after_risk), static_pool_pass={k: len(v) for k, v in by_pool.items()},
        missing_official_prior_quote=sum(not row['prior_g4day_bar_found'] for row in rows),
        missing_priorday_security_name=sum(not row['prior_witness_name'] for row in rows),
        drop_reasons=dict(Counter(x for row in rows for x in row['stage_a_drop_reasons'])),
        cap=CAPS, final_counts={k: len(v) for k, v in finalists.items()}, final_codes=finalists,
    )
    for row in rows:
        row['final_pool'] = row['stage_a_pool'] if row['ts_code'] in finalists.get(row['stage_a_pool'], ()) else None
        row['why_not_final'] = [] if row['final_pool'] else row['stage_a_drop_reasons'] or ['FIXED_CANDIDATE_CAP']
    return counts


def run(output, catalog_only):
    v = load_frozen_rules()
    articles, board = v.board_snapshot(v.BOARD, DAY, CUTOFF)
    consensus, top = extract_themes(articles)
    mapping, members = expand_mapping(top)
    if catalog_only:
        for row in consensus:
            print(row['theme'], row['article_count'], row['corroborated_event_count'], row['event_count'])
        print(mapping['distinct_a_shares'], [(k, row['distinct_a_shares']) for k, row in mapping['theme_counts'].items()])
        return
    source = ROOT / 'source'
    common_reader = source / 'infrastructure/shared_morning_news_reader.py'
    common_reader_sha = sha(common_reader.read_bytes())
    sys.path.insert(0, str(source))
    from infrastructure import shared_morning_news_reader

    check(Path(shared_morning_news_reader.__file__).resolve() == common_reader.resolve(), 'COMMON_CLOCK_MODULE_NOT_BOUND')
    authenticated = shared_morning_news_reader.SharedMorningNewsReader(v.BOARD).read(
        '20261207', as_of=CUTOFF, resolve_mentions=False,
    )
    check(sha(common_reader.read_bytes()) == common_reader_sha, 'COMMON_CLOCK_SOURCE_MUTATED_DURING_READ')
    check(isinstance(authenticated.get('source_binding'), dict), 'COMMON_PREMARKET_CLOCK_NOT_BOUND')
    master = v.directory(v.MASTER)
    b0, _, _ = v.article_candidates(articles, master)
    check(len(b0) == 234, 'B0_FROZEN_234_NAMES_MISMATCH')
    codes = set(b0) | set(members)
    calendar = v.load_module('a_share_market_calendar', v.UPSTREAM / 'market_calendar.py')
    prior = v.prior_sessions(DAY, 1, calendar)[0]
    recent = v.prior_sessions(prior, 4, calendar)
    anchor = v.prior_sessions(prior, 20, calendar)[-1]
    projected, panel = v.exact_projection(prior, [anchor, *sorted(recent), prior], codes, v.STATIC)
    check(v.aware(panel['manifest_local_mtime_cst']) < CUTOFF, 'PAIRED_AUTHORITY_NOT_PIT_VISIBLE')
    prior_limit, limits_provenance = v.governed_limit_rows(v.BOARD, prior, CUTOFF, master[2])
    official, native_receipts, official_names = {}, [], {}
    for day in [*sorted(recent), prior]:
        bars, names, witness = v.official_day(day, codes, CUTOFF)
        official[day] = bars
        native_receipts.append(witness)
        if day == prior:
            official_names = names
    # Require exact prior-date exchange and security-name witnesses for the
    # signed Beijing tokens before treating them as a valid membership projection.
    candidates_bj = {code for code in members if code.endswith('.BJ')}
    confirmed_bj = candidates_bj & official_names.keys()
    unresolved_bj = candidates_bj - confirmed_bj
    for code in unresolved_bj:
        del members[code]
    mapping.update(raw_signed_beijing_candidates=len(candidates_bj), prior_dated_beijing_name_matches=len(confirmed_bj),
                   signed_beijing_without_prior_dated_name=sorted(unresolved_bj), distinct_a_shares_after_dated_beijing_check=len(members))
    b1 = comparison_items(b0, members, official_names, master[0])
    results = {}
    branches = {}
    for arm, candidates in [('B0', b0), ('B1', b1)]:
        rows = v.static_stage(candidates, prior, projected, recent, anchor, prior_limit, official, official_names)
        results[arm] = rows
        branches[arm] = stage_funnel(rows)
    check(branches['B0']['static_pool_pass'] == {'A1': 17, 'A2': 33}, 'B0_PRECAP_V126_PARITY_MISMATCH')
    check({row['ts_code'] for row in results['B0']} == set(b0), 'B0_FROZEN_DOMAIN_MISMATCH')
    output.mkdir(exist_ok=False)
    payload = dict(
        diagnostic=DIAGNOSTIC, frozen_at_cst=datetime.now(CST).isoformat(), cutoff_cst=CUTOFF.isoformat(),
        governance=v.GOVERNANCE, data_use=dict(truth_loaded=False, target_day_price_loaded=False, target_day_attribution_loaded=False),
        auction={'B2': 'AUCTION_UNAVAILABLE / NOT_EVALUABLE', 'B3': 'AUCTION_UNAVAILABLE / NOT_EVALUABLE'},
        selection_rule=v.RULES, frozen_rule_sha256=V126_SHA256, freeze_code_sha256=sha(SELF.read_bytes()),
        board=board, common_clock_source_binding=authenticated['source_binding'],
        common_clock_source_sha256=common_reader_sha, consensus=consensus, top5=top,
        theme_mapping=mapping, membership=dict(prior=prior.isoformat(), stocks_with_both_routes=len(set(b0) & set(b1))),
        pit_sources=dict(paired=panel, limit_witness=limits_provenance, prior_native=native_receipts),
        filter_funnels=branches, rows=results,
    )
    out_file = output / 'candidate_freeze_no_outcomes.json'
    v.write_json(out_file, payload)
    summary = {k: payload[k] for k in ('diagnostic', 'frozen_at_cst', 'cutoff_cst', 'data_use', 'auction', 'top5', 'theme_mapping', 'filter_funnels', 'common_clock_source_sha256')}
    summary['frozen_selection_sha256'] = sha(out_file.read_bytes())
    v.write_json(output / 'candidate_freeze_receipt.json', summary)
    print(summary['frozen_selection_sha256'], {key: value['final_counts'] for key, value in branches.items()})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--catalog-only', action='store_true')
    ap.add_argument('--output-name', default='freeze')
    args = ap.parse_args()
    check(bool(re.fullmatch(r'\w+', args.output_name)), 'OUTPUT_NAME_NOT_LOCAL')
    run(SELF.parent / args.output_name, args.catalog_only)


if __name__ == '__main__':
    main()
