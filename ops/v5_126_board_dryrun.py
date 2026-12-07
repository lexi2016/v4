"""Read-only A-share morning-paper rehearsal. Writes only a local research receipt."""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import math
import re
import statistics
import struct
import sys
import zipfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unicodedata import normalize
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

DESKTOP = Path.home() / 'Desktop'
LEARN = DESKTOP / '学习'
APP = Path.home() / 'Library/Application Support'
BOARD = APP / 'com.lexi.v35.local/state/workspace/v3_shared_data/.runtime/data'
STATE = APP / 'com.lexi.v4.local/state'
PAIRS = STATE / 'storage_governance_v2/paired'
OPENING = STATE / 'data/stage_inputs/native_opening'
DATA = APP / 'com.lexi.v35.local/state/workspace/数据'
DAILY_BINDINGS = DATA / 'runtime/cache/data_layer_daily_formula_increment_update_v1/daily_source_bindings'
OFFICIAL_DAILY_ROOT = APP / 'com.lexi.v35.local/state/research_panel_daily/receipts/a_sync_authority/official_daily'
OFFICIAL_DAILY_ADAPTER = (LEARN / '因子工厂/research/a_daily_update_path_20261029_r1/sop_runtime_r1'
                          / 'candidate_app/ops/_a_share_daily_sync_parts/official_daily_package.py')
OFFICIAL_DAILY_ADAPTER_SHA = 'ff15f25c287e49f554a08038a4c1e503a044b25829fea77a8663f89bd11dd276'
READER = LEARN / 'agents调试/_active_runs/TC_ACT129_LIVE_20261204_20261207/source/research_panel_logical.py'
UPSTREAM = LEARN / 'v4_app/upstreams/v3_shared_data/shared_data'
MASTER = DESKTOP / '待删除文件夹/V5_123_HOTFIX_REPLAY_20261207/security_directory.json'
TRUTH = DESKTOP / '待删除文件夹/V5_122_PIT_REPLAY_20261207/V5_122_1207_JIUYAN_RECON.csv'
MASTER_SHA = '9cace829321ee5e6af9db77899463a1342f56bb4572620fc01c6a2c66c994cd2'
TRUTH_SHA = '0801ada0c5c353c46bbd9758b64562c6b693c06ba4846a4ec05d27001eacfa6f'
CST = ZoneInfo('Asia/Shanghai')
SEALED_START = date(2026, 11, 23)
SEALED_END = date(2026, 11, 27)
GOVERNANCE = dict(RESEARCH_ONLY=True, FIT=0, orders_sent=False, production_allowed=False,
                  buy_gate_updated=False)
SLOTS = {'盘前解读', '盘前纪要', '开盘必读'}
KNOWN_IDS_1207 = {'3fuz859n66d','4esxfxkwq3j','3fuz5b6h2gb'}
CODE = re.compile(r'^[0-9]{6}\.(SH|SZ|BJ)$')
MARKET_SUFFIX = {0:'SZ',1:'SH',2:'BJ'}
HEX = re.compile(r'^[0-9a-f]{64}$')
TAXONOMY = {
    'QUANTUM':r'量子科技|量子计算|后量子|量子纠错|PQC',
    'CYBERSECURITY':r'AI安全|网络安全|数据安全|密码安全|信创安全|密码迁移',
    'COMPUTE':r'国产算力|国产GPU|AIDC|液冷|超节点|算力',
    'CONSUMPTION':r'大消费|食品饮料|白酒|零售|消费',
    'SEMICONDUCTOR':r'半导体|存储芯片|DDR5|HBM|光刻机|先进封装',
    'ROBOTICS':r'机器人|具身智能|灵巧手|Optimus',
    'AEROSPACE':r'商业航天|可回收火箭|火箭发射|卫星互联网',
    'AUTONOMOUS_DRIVING':r'自动驾驶|智能驾驶|无人驾驶|FSD',
    'OPTICAL':r'光通信|光模块|光芯片|CPO|磷化铟',
    'BCI':r'脑机接口',
    'HNB':r'加热卷烟|电子烟|HNB',
    'POWER':r'电网设备|算电协同|数据中心供电|储能',
}
GENERIC = {'线上线下','新城市','机器人','探路者','信息发展','中公教育','中国海洋','科创信息'}
HARD_EVENT = re.compile(r'中标|签订|签署|收购|出售资产|实控人变更|业绩预|重组|回购|药品获批|取得批件|临床|对外授权|重大合同|复牌')
DATE_LINE = re.compile(r'(?P<month>1[0-2]|[1-9])月\s*(?P<day>3[01]|[12][0-9]|[1-9])\s*(?:日|号)')
OPEN_OFFICIAL = re.compile(r'官方|大会|会议|峰会|发布|论坛|展览|展会|实施|听证|审核|上市|开幕|截止')
ALIAS_NEIGHBOR = re.compile(r'[0-9A-Z\u3400-\u9fff]')
AUCTION_FIELDS=('stage_b_auction_gap','stage_b_auction_volume_ratio','stage_b_open_locked',
                'stage_b_observed_executable','stage_b_selected')
OUTCOME_FIELDS=('outcome_open','outcome_high','outcome_low','outcome_close','outcome_pct_chg_native',
                'outcome_close_at_upper_limit_est','outcome_day_one_word_est','outcome_upper_limit_price_est',
                'outcome_open_at_upper_limit_est','outcome_limit_source','outcome_open_to_close',
                'outcome_open_to_close_slippage','outcome_public_board_type','outcome_public_board_price',
                'outcome_public_board_pct','outcome_public_board_first_seal','outcome_open_to_close_eligible',
                'outcome_mark_status','outcome_official_bar_available')
STATIC = ('ts_code','trade_date','market_type','name','open','high','low','close','volume',
          'pre_close','ma20','ma60','is_st_snapshot','is_limit_up_est','limit_board_count_est',
          'price_limit_source')
DAILY = ('ts_code','trade_date','market_type','name','open','high','low','close','pre_close',
         'pct_chg','is_limit_up_est','is_one_word_limit_up_est','limit_up_price_est','price_limit_source')
RULES = {
    'id':'V5_126_BOARD_VOLPRICE_A1_A2_R1',
    'news':'At least 2 exact article mentions, a single-name hard announcement in its contemporaneous announcement section, or direct local theme evidence in a theme appearing in >=2 articles.',
    'st':'Use the exact prior-session TDX security name marker; retain dated selector ST if available. Conflicts and unknown status fail closed.',
    'a1':'Direct non-limit evidence and either a recent build or a current contraction-settle pattern; unknown risk guards fail closed.',
    'a2':'Positive prior limit evidence, solely an observation flag. A2 does not enter the auction decision.',
    'extended_ret20':.20,'extended_dist_ma60':.15,'long_bear_body':-.03,'huge_volume':2.0,
    'weak_ret4':-.05,'building_volume':1.5,'building_up_move':.02,
    'settle_volume':.8,'settle_min_return':-.02,
    'static_volume_baseline':'Four preceding trading sessions only; no direct access to a sealed session.',
    'auction_gap_min':.01,'auction_gap_max':.07,'auction_volume_ratio_min':1.5,
    'hypothetical_slippage_each_side_bps':10,
}

class EvidenceGap(ValueError):
    """A dated input or its witness is missing or inconsistent."""

def require(valid, reason):
    if not valid:
        raise EvidenceGap(reason)

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def canonical(item):
    return json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()

def json_doc(path):
    raw = path.read_bytes()
    return json.loads(raw), sha(raw)

def exact_ref(root, path):
    require(isinstance(path,str) and path and not Path(path).is_absolute(), 'RELATIVE_ARTIFACT_PATH_REQUIRED')
    target = (root / path).resolve()
    require(target.is_relative_to(root.resolve()), 'ARTIFACT_PATH_ESCAPE')
    return target

def aware(value):
    result = datetime.fromisoformat(value)
    require(result.utcoffset() is not None, 'TIMEZONE_AWARE_WITNESS_REQUIRED')
    return result.astimezone(CST)

def guard_date(day):
    require(not SEALED_START <= day <= SEALED_END, 'SEALED_DATE_REJECTED')
    return day

def d8(day):
    return day.strftime('%Y%m%d')

def load_module(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    require(spec is not None and spec.loader is not None,f'SOURCE_MODULE_MISSING:{path}')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def board_snapshot(root, day, cutoff):
    key=d8(day)
    latest= root / 'morning_news/latest.json'
    entries, _=json_doc(latest)
    entry=entries.get('entries',{}).get(key)
    require(isinstance(entry,dict) and entry.get('trade_date')==key,f'BOARD_SLOT_MISSING:{key}')
    run_dir=f'morning_news/runs/{key}/{entry.get("run_id")}/'
    paths={}
    for name in ('payload','manifest','receipt'):
        rel=entry.get(f'{name}_relative')
        require(rel == run_dir+name+'.json','BOARD_ARTIFACT_SCOPE_MISMATCH')
        paths[name]=exact_ref(root,rel)
    payload, raw_sha=json_doc(paths['payload'])
    manifest, _=json_doc(paths['manifest'])
    receipt, _=json_doc(paths['receipt'])
    digest=sha(canonical(payload))
    for artifact in (manifest,payload,receipt):
        require(artifact.get('trade_date')==key and artifact.get('schema_version')=='v3_shared_data.morning_news.v1',
                'BOARD_SCHEMA_OR_DATE_MISMATCH')
        require(all(artifact.get(k) is False for k in ('orders_sent','production_allowed','buy_gate_updated')),
                'BOARD_GOVERNANCE_MISMATCH')
    require(digest==entry.get('payload_sha256')==manifest.get('payload_sha256')==receipt.get('payload_sha256'),
            'BOARD_PAYLOAD_SHA_MISMATCH')
    require(sha(canonical(manifest))==receipt.get('manifest_sha256'),'BOARD_MANIFEST_SHA_MISMATCH')
    for field in ('payload_relative','run_id'):
        require(manifest.get(field)==receipt.get(field)==entry[field],f'BOARD_{field.upper()}_MISMATCH')
    for field in ('manifest_relative','receipt_relative'):
        require(receipt.get(field)==entry[field],f'BOARD_{field.upper()}_MISMATCH')
    require(receipt.get('status')==payload.get('status')=='MORNING_NEWS_READY','BOARD_SLOT_UNREADY')
    require(payload.get('source_mode')=='PUBLIC_HTML_SINGLE_OWNER','BOARD_OWNER_UNEXPECTED')
    # The owner's date-specific receipt predates newer updates to latest.json.
    # Its preserved mtime is the legacy publication witness. An explicit
    # receipt clock strengthens it, but cannot backdate late local materialization.
    owner_mtimes={role:datetime.fromtimestamp(path.stat().st_mtime,CST)
                  for role,path in paths.items()}
    publication=(aware(receipt['published_at']) if 'published_at' in receipt else owner_mtimes['receipt'])
    ready_at=max(publication,*owner_mtimes.values())
    require(publication.date()==day and ready_at.date()==day and ready_at<cutoff,
            f'BOARD_LATE_PUBLICATION:{key}@{ready_at.isoformat()}')
    articles=payload.get('articles',[])
    require(len(articles)==payload.get('article_count')==manifest.get('article_count')==receipt.get('article_count')==3
            and {a.get('category') for a in articles}==SLOTS,'BOARD_REQUIRED_ARTICLES_INCOMPLETE')
    parsed=[]
    for row in articles:
        loc=urlsplit(row['url'])
        require(loc.scheme=='https' and loc.netloc=='www.jiuyangongshe.com'
                and bool(re.fullmatch(r'/a/[a-z0-9]+',loc.path)) and not loc.query and not loc.fragment,
                'BOARD_ARTICLE_URL_UNEXPECTED')
        article_id=loc.path.split('/')[-1]
        fetched_at=aware(row['fetched_at'])
        require(fetched_at.date()==day and fetched_at<cutoff,f'BOARD_LATE_ARTICLE:{article_id}@{fetched_at.isoformat()}')
        require(fetched_at<=publication and fetched_at<=owner_mtimes['payload'],
                f'BOARD_CAPTURE_AFTER_PUBLICATION:{article_id}@{fetched_at.isoformat()}')
        original=row.get('capture_time_evidence_sha256')
        require(bool(HEX.fullmatch(str(original))) and original==payload.get('source_hashes',{}).get(row['url'])
                and row.get('capture_time_source')=='SUCCESSFUL_ARTICLE_RESPONSE_BODY_READ',
                f'BOARD_CAPTURE_UNVERIFIED:{article_id}')
        body=row.get('body_text')
        require(row.get('body_status')=='ARTICLE_BODY_READ' and isinstance(body,str) and len(body)>=300,
                f'BOARD_BODY_INCOMPLETE:{article_id}')
        tag_fields=[k for k in ('author_tags','stock_tags','ssr_stocks','article_stock_list') if k in row]
        tags=[]
        for field in tag_fields:
            source=row[field]
            require(isinstance(source,list),'BOARD_TAGS_SCHEMA_UNKNOWN')
            for x in source:
                if isinstance(x,str):
                    tags.append(x)
                elif isinstance(x,dict):
                    tags.append(' '.join(str(x[k]) for k in ('stock_name','name','ts_code','stock_code','code') if x.get(k)))
        parsed.append(dict(article_id=article_id,url=row['url'],category=row['category'],
                           title=row['title'],body=body,body_sha256=sha(body.encode('utf-8')),
                           source_response_sha256=original,fetched_at_cst=fetched_at.isoformat(),
                           source_published_at_raw=row.get('source_published_at_raw'),
                           author_tags=tags,author_tag_status='PRESENT' if tag_fields else 'NOT_STORED'))
    require(len({a['article_id'] for a in parsed})==3,'BOARD_ARTICLE_ID_DUPLICATE')
    if day==date(2026,12,7):
        require({a['article_id'] for a in parsed}==KNOWN_IDS_1207,'BOARD_1207_ARTICLE_ID_MISMATCH')
    return parsed, dict(payload_path=str(paths['payload']),payload_file_sha256=raw_sha,
                        payload_canonical_sha256=digest,manifest_sha256=receipt['manifest_sha256'],
                        publication_cst=publication.isoformat(),ready_at_cst=ready_at.isoformat(),
                        publication_clock_basis=('OWNER_RECEIPT_PUBLISHED_AT' if 'published_at' in receipt
                                                 else 'LEGACY_OWNER_RECEIPT_PRESERVED_MTIME'),
                        upstream_mention_count=payload.get('mention_count'),upstream_gaps=payload.get('cannot_confirm'))

def clean(value):
    return re.sub(r'[\s\u200b\u200c\ufeff]+','',normalize('NFKC',value).upper())

def directory(path):
    raw, digest=json_doc(path)
    names={}
    aliases=defaultdict(set)
    by_number=defaultdict(set)
    require(digest==MASTER_SHA,'SECURITY_MASTER_FILE_SHA_MISMATCH')
    for code,entries in raw['rows'].items():
        if not CODE.fullmatch(code) or not entries:
            continue
        names[code]=entries[0][1]
        by_number[code[:6]].add(code)
        for _,name in entries:
            alias=clean(name)
            if len(alias)>=2:
                aliases[alias].add(code)
    require(len(names)>5000,'A_SHARE_MASTER_INCOMPLETE')
    return names,aliases,by_number,digest

def aliases_in(text, matcher, aliases, by_number, *, tags=False):
    compact=clean(text)
    result=set()
    for match in matcher.finditer(compact):
        alias=match.group()
        if alias in GENERIC or len(aliases[alias])!=1:
            continue
        left=compact[match.start()-1] if match.start() else ''
        right=compact[match.end():match.end()+1]
        short = len(alias)<=3 and not alias.startswith(('*ST','ST'))
        if short and not tags and (ALIAS_NEIGHBOR.match(left) or ALIAS_NEIGHBOR.match(right)):
            continue
        result.update(aliases[alias])
    for match in re.finditer(r'(?<![0-9A-Z.])([0-9]{6})(?:\.(SH|SZ|BJ))?(?![0-9A-Z.])',compact):
        number, exchange=match.groups()
        if exchange and f'{number}.{exchange}' in by_number[number]:
            result.add(f'{number}.{exchange}')
        elif len(by_number[number])==1:
            immediate=compact[max(0,match.start()-4):match.start()]
            wrapped=compact[max(0,match.start()-1):match.start()]=='(' and compact[match.end():match.end()+1]==')'
            if tags or wrapped or immediate.endswith(('代码:', '代码')):
                result.update(by_number[number])
    return result

def article_candidates(articles,master):
    names, aliases, by_number, _=master
    matcher=re.compile('|'.join(re.escape(k) for k in sorted(aliases,key=lambda alias:(-len(alias),alias))))
    found=defaultdict(lambda:dict(ids=set(),routes=set(),themes=set(),events=set(),anchors=set()))
    by_theme=defaultdict(set)
    calendar=[]
    for article in articles:
        aid=article['article_id']
        title, body=article['title'],article['body']
        mainline={k for k,r in TAXONOMY.items() if re.search(r,title+' '+body,re.I)}
        for label in mainline:
            by_theme[label].add(aid)
        # The provider flattened paragraphs. Punctuation and explicit headings
        # are the retained, reproducible context boundaries.
        sections=re.split(r'[。！？；\r\n]+|(?=\s[一二三四五六七八九十]+、)|(?=\s(?:公司公告|公告精选|投资日历|涨停复盘))',body)
        announcement_section=False
        for index,segment in enumerate([title,*sections]):
            leading=segment.strip()[:32]
            if re.match(r'^(?:[一二三四五六七八九十]+、)?(?:公司公告|公告精选|重要公告|公告)(?:[:：\s]|$)',leading):
                announcement_section=True
            elif re.match(r'^[一二三四五六七八九十]+、|^(?:投资日历|涨停复盘|股指、期货|龙虎榜)',leading):
                announcement_section=False
            hit=aliases_in(segment,matcher,aliases,by_number)
            segment_themes={k for k,r in TAXONOMY.items() if re.search(r,segment,re.I)}
            for code in hit:
                item=found[code]
                item['ids'].add(aid)
                item['routes'].add('TITLE' if index==0 else 'BODY')
                item['anchors'].add(f'{aid}:S{index}')
                # Short contexts avoid attributing long compound strings to every stock.
                if len(segment)<=320:
                    item['themes'].update(segment_themes)
                if len(hit)==1 and len(segment)<=260 and announcement_section and HARD_EVENT.search(segment):
                    item['events'].add(aid)
            if index>0 and len(segment)<=450 and OPEN_OFFICIAL.search(segment):
                for mark in DATE_LINE.finditer(segment):
                    start=mark.start()
                    excerpt=segment[max(0,start-8):start+89].strip()
                    calendar.append(dict(article_id=aid,fetched_at_cst=article['fetched_at_cst'],
                                         date_text=mark.group(),month=int(mark['month']),day=int(mark['day']),
                                         text=excerpt,segment_index=index))
        for tag in article['author_tags']:
            for code in aliases_in(tag,matcher,aliases,by_number,tags=True):
                item=found[code]
                item['ids'].add(aid)
                item['routes'].add('AUTHOR_TAG')
                item['anchors'].add(f'{aid}:TAG')
    rows={}
    for code,item in sorted(found.items()):
        matched_themes=sorted(k for k in item['themes'] if len(by_theme[k])>=2)
        count=len(item['ids'])
        rows[code]=dict(ts_code=code,name=names[code],article_count=count,
                        article_ids=sorted(item['ids']),source_routes=sorted(item['routes']),
                        board_source_anchors=sorted(item['anchors']),
                        news_tier=f'{count}/3',news_supported=count>=2 or bool(matched_themes or item['events']),
                        recognized_mainlines=matched_themes,hard_announcement_article_ids=sorted(item['events']))
    theme_rows=[dict(theme=k,count=len(v),article_ids=sorted(v)) for k,v in sorted(by_theme.items())]
    return rows,theme_rows,calendar

def calendar_window(nodes, day, calendar):
    upcoming=[]
    cursor=day
    while len(upcoming)<6:
        state=calendar.evaluate_a_share_trade_date(d8(cursor))
        require(state['status']!='CALENDAR_OUT_OF_RANGE','CALENDAR_OUT_OF_RANGE')
        if state['eligible']:
            upcoming.append(cursor)
        cursor+=timedelta(days=1)
    result=[]
    seen=set()
    for node in nodes:
        year=day.year+int(day.month==12 and node['month']==1)
        try:
            event=date(year,node['month'],node['day'])
        except ValueError:
            continue
        if not day<=event<=upcoming[-1]:
            continue
        key=(node['article_id'],event,node['text'])
        if key in seen:
            continue
        seen.add(key)
        offset=next(i for i,session in enumerate(upcoming) if session>=event)
        result.append(dict(**node,event_date=event.isoformat(),trading_offset=offset,
                           evidence_status='BOARD_ARTICLE_CALENDAR_LOCATOR'))
    return result

def prior_or_outcome_limit_rows(root,day,asof,directory_by_number):
    # Public recap supplies dated price/limit context only. Its attribution
    # text is never selected or fed into the research news gate.
    from bs4 import BeautifulSoup
    key=d8(guard_date(day))
    pointer,_=json_doc(root/'public_fupan/latest.json')
    entry=pointer.get('entries',{}).get(key)
    require(pointer.get('schema_version')=='v3_shared_data.public_fupan_latest.v1'
            and isinstance(entry,dict) and entry.get('status')=='READY',f'PUBLIC_LIMIT_RECAP_MISSING:{key}')
    run=entry['run_id']
    relative=f'public_fupan/runs/{key}/{run}'
    require(entry['run_relative']==relative,'PUBLIC_LIMIT_RECAP_SCOPE_MISMATCH')
    manifest,_=json_doc(exact_ref(root,relative+'/manifest.json'))
    receipt,_=json_doc(exact_ref(root,relative+'/receipt.json'))
    capture=aware(receipt['captured_at'])
    require(capture.date()==day and capture<asof and capture>=datetime.combine(day,time(15),CST)
            and receipt.get('status')=='READY' and receipt.get('owner')=='v3_shared_public_fupan_collector',
            'PUBLIC_LIMIT_RECAP_TIMING_OR_OWNER')
    for d in (manifest,receipt):
        require(d.get('schema_version')=='v3_shared_data.public_fupan_bundle.v1' and d.get('trade_date')==key
                and d.get('run_id')==run and d.get('idempotency_key')==entry.get('idempotency_key')
                and all(d.get(k) is False for k in ('orders_sent','buy_gate_updated','production_allowed')),
                'PUBLIC_LIMIT_RECAP_IDENTITY_MISMATCH')
    require(sha(canonical(manifest))==receipt['manifest_sha256'],'PUBLIC_LIMIT_RECAP_MANIFEST_SHA')
    ref=manifest['files']['lianban.json']
    require(ref['relative']==relative+'/lianban.json','PUBLIC_LIMIT_RECAP_PAYLOAD_SCOPE')
    full_path=exact_ref(root,ref['relative'])
    raw=full_path.read_bytes()
    digest=sha(raw)
    require(digest==ref['sha256'] and len(raw)==ref['size'],'PUBLIC_LIMIT_RECAP_PAYLOAD_SHA')
    page=json.loads(raw)
    require(page.get('result')=='success','PUBLIC_LIMIT_RECAP_PROVIDER_FAILURE')
    soup=BeautifulSoup(page['html'],'html.parser')
    result={}
    for table in soup.select('table.ztlist'):
        header=table.select_one('tr')
        columns=[c.get_text(strip=True) for c in header.find_all(['th','td'])]
        require(columns[:10]==['股票名称','股票代码','股价','涨幅','涨停类型','板数','连板','首次封板','最后封板','开板'],
                'PUBLIC_LIMIT_RECAP_COLUMNS_MISMATCH')
        for row in table.select('tr'):
            tag=row.select_one('span.kline')
            if tag is None:
                continue
            cells=row.find_all('td',recursive=False)
            values=[c.get_text(strip=True) for c in cells[:10]]
            if len(values)<10 or values[1]!=tag.get('code') or len(directory_by_number.get(values[1],()))!=1:
                continue
            name,number,price,pct,kind,span,boards,first,latest,opens=values
            if kind not in ('分歧板','一字板','T字板','强势板','回封板'):
                continue
            code=next(iter(directory_by_number[number]))
            require(code not in result,'PUBLIC_LIMIT_RECAP_DUPLICATE_SYMBOL')
            result[code]=dict(name=name,close=float(price),pct=float(pct.rstrip('%'))/100,
                              board_type=kind,consecutive=int(boards),first_seal=first)
    require(bool(result),'PUBLIC_LIMIT_RECAP_ROWS_EMPTY')
    return result,dict(source='BOARD_PUBLIC_LIMIT_RECAP',asof=day.isoformat(),captured_at_cst=capture.isoformat(),
                       manifest_sha256=receipt['manifest_sha256'],payload_sha256=digest,
                       row_count=len(result),payload_path=str(full_path))

def governed_limit_rows(root,day,asof,by_number):
    try:
        return prior_or_outcome_limit_rows(root,day,asof,by_number)
    except (EvidenceGap,OSError,KeyError,TypeError,ValueError) as error:
        return {},dict(status='CANNOT_CONFIRM',error=f'{type(error).__name__}:{error}')

def dated_g4day_binding(day, cutoff):
    """Use only the exact dated, content-addressed original-owner receipt."""
    key=d8(guard_date(day))
    root=DAILY_BINDINGS/key/'sync'
    eligible=[]
    for path in root.glob('*.json'):
        receipt_seen=datetime.fromtimestamp(path.stat().st_mtime,CST)
        if receipt_seen>=cutoff:
            continue
        document,digest=json_doc(path)
        require(path.stem==sha(canonical(document)) and str(document.get('target_date'))==key,
                f'G4DAY_SYNC_RECEIPT_IDENTITY:{key}')
        receipt=document.get('official_daily_source')
        if not isinstance(receipt,dict) or receipt.get('source_kind')!='TDX_OFFICIAL_G4DAY':
            continue
        require(all(document.get(x) is False for x in ('orders_sent','buy_gate_updated','production_allowed')),
                'G4DAY_SYNC_RESEARCH_BOUNDARY')
        eligible.append((receipt_seen,digest,document))
    require(eligible,f'G4DAY_DATED_SYNC_UNAVAILABLE:{key}')
    selection={entry[2]['official_daily_source']['package']['sha256'] for entry in eligible}
    require(len(selection)==1,f'G4DAY_MULTIPLE_DATED_PACKAGES:{key}')
    seen,digest,result=max(eligible,key=lambda value:(value[0],value[1]))
    witness=result['official_daily_source']
    input_path=OFFICIAL_DAILY_ROOT/key/'input.json'
    require(Path(witness['input_ref']['path'])==input_path and input_path.resolve()==input_path,
            'G4DAY_DATE_INPUT_SCOPE')
    input_doc,input_sha=json_doc(input_path)
    require(input_sha==witness['input_ref']['sha256'] and input_doc['package']==witness['package']
            and str(input_doc.get('target_date'))==key and input_doc.get('source_kind')=='TDX_OFFICIAL_G4DAY'
            and input_doc.get('source_url')==f'https://www.tdx.com.cn/products/data/data/g4day/{key}.zip',
            'G4DAY_DATE_INPUT_HASH')
    path=Path(input_doc['package']['path'])
    require(path.parent==OFFICIAL_DAILY_ROOT/key/'packages' and path.resolve()==path
            and datetime.fromtimestamp(path.stat().st_mtime,CST)<cutoff,'G4DAY_PACKAGE_SCOPE_OR_CLOCK')
    raw=path.read_bytes()
    require(sha(raw)==input_doc['package']['sha256'],'G4DAY_PACKAGE_HASH')
    reconciliation=Counter(row.get('classification') for row in result['symbol_reconciliation'])
    meta=dict(source='TDX_OFFICIAL_G4DAY',date=day.isoformat(),sync_receipt_sha256=digest,
              receipt_local_seen_cst=seen.isoformat(),input_sha256=input_sha,package_sha256=sha(raw),
              owning_adapter_sha256=OFFICIAL_DAILY_ADAPTER_SHA,registered_symbols=len(result['target_keys']),
              reconciliation_counts=dict(reconciliation))
    return raw,result,meta

def receipt_symbol(row):
    return f"{row['symbol']}.{MARKET_SUFFIX[row['market']]}"

def official_day(day, codes, cutoff):
    """Project requested dated native prices and security names, no history copy."""
    raw,receipt,meta=dated_g4day_binding(day,cutoff)
    require(sha(OFFICIAL_DAILY_ADAPTER.read_bytes())==OFFICIAL_DAILY_ADAPTER_SHA,
            'OFFICIAL_DAILY_ADAPTER_BYTES_CHANGED')
    adapter=load_module('v5126_g4day_parser',OFFICIAL_DAILY_ADAPTER)
    prices,package=adapter.parse_package(raw,int(d8(day)))
    require(package['members']==receipt['official_daily_source']['members'],'G4DAY_MEMBER_BINDING')
    allowed={receipt_symbol(row) for row in receipt['symbol_reconciliation']
             if row.get('classification')=='ACCEPTED' and str(row.get('last_date_after'))==d8(day)}
    result={}
    names_only={}
    key=d8(day)[2:]
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for market,suffix in MARKET_SUFFIX.items():
            prefix=suffix.lower()
            symbols={code[:6]:code for code in codes if code.endswith('.'+suffix)}
            if not symbols:
                continue
            cod=archive.read(f'{prefix}{key}.cod')
            md1=archive.read(f'{prefix}{key}.md1')
            for offset in range(0,len(cod),150):
                code=symbols.get(cod[offset:offset+6].decode('ascii',errors='replace'))
                if code is None:
                    continue
                try:
                    name=cod[offset+40:offset+72].split(b'\0',1)[0].decode('gbk').strip()
                except UnicodeDecodeError:
                    continue
                if not name:
                    continue
                require(code not in names_only,'G4DAY_SECURITY_NAME_DUPLICATE')
                names_only[code]=name
                witness=prices.get((market,code[:6]))
                if code not in allowed or witness is None:
                    continue
                bar,member,volume=witness
                require(member['cod_byte_offset']==offset,'G4DAY_PRICE_NAME_RECORD_MISMATCH')
                previous=struct.unpack_from('<d',md1,member['md1_byte_offset']+4)[0]
                if not all(num(bar[k],positive=True) is not None for k in ('open','high','low','close')):
                    continue
                require(bar['low']<=min(bar['open'],bar['close'])<=max(bar['open'],bar['close'])<=bar['high'],
                        'G4DAY_INVALID_OHLC')
                result[code]={k:bar[k] for k in ('open','high','low','close','amount')}
                result[code].update(name=name,volume=volume,pre_close=num(previous,positive=True))
    return result,names_only,dict(**meta,accepted_requested_price_rows=len(result),
                                  dated_requested_name_rows=len(names_only))

def pair_role(asof):
    key=int(d8(guard_date(asof)))
    pointer,pointer_sha=json_doc(PAIRS/'current.json')
    require(pointer.get('schema')=='v4.immutable_pair.v1','PAIR_POINTER_SCHEMA')
    data_root=DATA.resolve()
    for slot in ('rollback','current'):
        ref=pointer.get(slot)
        if not isinstance(ref,dict):
            continue
        path=Path(ref['path'])
        require(path.parent==PAIRS/'generations' and path.name==ref['id']+'.json' and path.resolve()==path,
                'PAIR_MANIFEST_PATH_SCOPE')
        generation,gen_sha=json_doc(path)
        require(gen_sha==ref['sha256'] and generation.get('id')==ref['id']
                and sha(canonical({k:v for k,v in generation.items() if k!='id'}))==ref['id'],
                'PAIR_MANIFEST_SHA_MISMATCH')
        identity=generation['identity']
        if identity.get('asof_date')!=key:
            continue
        basis=identity['market_basis']['A']
        require(basis.get('asof_date')==key and basis.get('price_basis')=='QFQ_ASOF'
                and basis.get('amount_basis')=='RAW_TURNOVER','PAIR_A_BASIS_MISMATCH')
        role=generation['roles']['selector']
        anchor=Path(role['path'])
        require(anchor.resolve()==anchor and anchor.is_relative_to(data_root) and d8(asof) in anchor.name,
                'PAIR_SELECTOR_SCOPE_MISMATCH')
        # The role is a small immutable logical descriptor. Never hash or copy
        # the underlying historical data blocks in this CLI.
        blob=anchor.read_bytes()
        require(blob.startswith(b'V4_LOGICAL_PANEL_V1\n') and sha(blob)==role['sha256'],
                'PAIR_SELECTOR_DIGEST_MISMATCH')
        p=role['producer_receipt']
        prod,prod_sha=json_doc(Path(p['path']))
        require(prod_sha==p['sha256'] and prod.get('generation_id')==identity['generation_id']
                and int(prod.get('asof_date'))==key and prod['candidates']['selector']==str(anchor)
                and prod['candidate_sha256']['selector']==role['sha256'],'PAIR_PRODUCER_WITNESS_MISMATCH')
        return anchor,role['stat'],dict(pointer_slot=slot,pointer_sha256=pointer_sha,pair_generation=ref['id'],
                                        manifest_sha256=gen_sha,selector_sha256=role['sha256'],
                                        producer_receipt_sha256=prod_sha,asof=asof.isoformat(),
                                        price_basis='QFQ_ASOF',anchor=str(anchor),
                                        manifest_local_mtime_cst=datetime.fromtimestamp(path.stat().st_mtime,CST).isoformat())
    raise EvidenceGap(f'PAIR_EXACT_ASOF_NOT_PUBLISHED:{asof.isoformat()}')

def exact_projection(asof, dates, codes, columns):
    import pyarrow as pa
    import pyarrow.dataset as ds
    import pyarrow.fs as fs
    rd=load_module('original_research_panel_logical',READER)
    anchor,stamp,lineage=pair_role(asof)
    require((rd.stamp(anchor)|{'ctime_ns':anchor.stat().st_ctime_ns})==stamp,'PAIR_SELECTOR_STAT_MISMATCH')
    for x in dates:
        guard_date(x)
    requested={int(d8(x)) for x in dates}
    require(max(requested)<=int(d8(asof)), 'PROJECTION_FUTURE_ROW_REFUSED')
    if not codes:
        return {},lineage
    dates_only=sorted(requested)
    sealed_low,sealed_high=int(d8(SEALED_START)),int(d8(SEALED_END))
    def number(value):
        return int(str(value).replace('-',''))
    class Projection(rd.LogicalFile):
        def plan(self):
            self.skipped=0
            prepared={}
            for index,block in enumerate(self.blocks):
                named_dates=re.findall(r'(?:to_|delta_)([0-9]{8})(?=[_/.-])',block['path'])
                if any(sealed_low<=int(n)<=sealed_high for n in named_dates):
                    self.skipped+=1
                    continue
                if block.get('symbols') is not None and codes.isdisjoint(block['symbols']):
                    continue
                if block.get('key_rows') and codes.isdisjoint(block['key_rows']):
                    continue
                self._check(block)
                footer=rd._strict_footer(block['path'],block['stat'])
                date_col=next(i for i in range(footer.num_columns) if footer.schema.column(i).path=='trade_date')
                groups=[]
                for i in range(footer.num_row_groups):
                    group=footer.row_group(i)
                    bounds=group.column(date_col).statistics
                    if group.num_rows==0:
                        continue
                    require(bounds is not None and bounds.has_min_max,'PANEL_DATE_MINMAX_MISSING')
                    lo,hi=number(bounds.min),number(bounds.max)
                    if not any(lo<=n<=hi for n in dates_only):
                        continue
                    if lo<=sealed_high and hi>=sealed_low:
                        self.skipped+=1
                        continue
                    require(hi<=int(d8(asof)), 'PANEL_ROW_GROUP_EXCEEDS_ASOF')
                    groups.append(i)
                if groups:
                    prepared[index]=(groups,footer)
            return prepared

        @contextmanager
        def _file(self,index,*,date_footer=None):
            block=self.blocks[index]
            self._check(block)
            require(date_footer is not None,'PANEL_BOUNDED_READ_ONLY')
            schema=date_footer.schema.to_arrow_schema()
            def read(groups,columns):
                fragment=ds.ParquetFileFormat().make_fragment(
                    block['path'],filesystem=fs.LocalFileSystem(),row_groups=groups,file_size=block['stat']['size'])
                return fragment.to_table(schema=schema,columns=[c for c in columns if c in schema.names],
                                         filter=self.key_expression)
            try:
                yield SimpleNamespace(read_row_groups=read)
            finally:
                self._check(block)

    reader=Projection(anchor)
    dt=reader.schema_arrow.field('trade_date').type
    if pa.types.is_string(dt) or pa.types.is_large_string(dt):
        date_values=[s for x in dates for s in (d8(x),x.isoformat())]
    elif pa.types.is_integer(dt):
        date_values=dates_only
    elif pa.types.is_date(dt):
        date_values=sorted(dates)
    else:
        raise EvidenceGap(f'PANEL_DATE_TYPE_UNSUPPORTED:{dt}')
    symbols=sorted(codes)
    key_filter=[('trade_date','in',date_values),('ts_code','in',symbols)]
    reader.key_expression=ds.field('trade_date').isin(date_values)&ds.field('ts_code').isin(symbols)
    plan=reader.plan()
    fields=[c for c in columns if c in reader.schema_arrow.names]
    records=reader._read(fields,key_filter,row_group_plan=plan).to_pylist()
    result={}
    for row in records:
        actual=number(row['trade_date'])
        code=row['ts_code']
        require(actual in requested and code in codes,'PANEL_PROJECTION_KEY_BREACH')
        if row['market_type'] in ('A_SHARE','BJ'):
            require((code,actual) not in result,'PANEL_PROJECTION_DUPLICATE_KEY')
            result[(code,actual)]=row
    lineage.update(requested_dates=[d.isoformat() for d in dates],
                   projected_rows=len(result),row_groups_read=sum(len(v[0]) for v in plan.values()),
                   sealed_overlapping_payload_groups_skipped=reader.skipped)
    return result,lineage

def num(value, *, positive=False):
    if isinstance(value,(float,int)) and not isinstance(value,bool) and math.isfinite(value):
        if not positive or value>0:
            return float(value)
    return None

def ratio(left,right,*,difference=False):
    a=num(left,positive=True)
    b=num(right,positive=True)
    return None if a is None or b is None else a/b-int(difference)

def prior_sessions(day,count,calendar):
    sessions=[]
    cursor=day
    while len(sessions)<count:
        cursor-=timedelta(days=1)
        status=calendar.evaluate_a_share_trade_date(d8(cursor))
        require(status['status']!='CALENDAR_OUT_OF_RANGE','CALENDAR_OUT_OF_RANGE')
        if status['eligible']:
            sessions.append(cursor)
    return sessions

def conclusive_and(*conditions):
    if False in conditions:
        return False
    return None if None in conditions else True

def conclusive_or(*conditions):
    if True in conditions:
        return True
    return None if None in conditions else False

def compare(value, operation, threshold):
    return operation(value,threshold) if value is not None else None

def continuous_close_reference(bars):
    return all(
        left and right and left.get('close') and right.get('pre_close')
        and abs(left['close']-right['pre_close'])<.005
        for left,right in zip(bars,bars[1:])
    )

def static_stage(news,asof,projected,recent,ret_anchor,prior_limit_rows,official,official_names):
    import operator

    asof_key=int(d8(asof))
    rows=[]
    for key,item in news.items():
        paired=projected.get((key,asof_key),{})
        paired_four=projected.get((key,int(d8(recent[-1]))),{})
        anchor=projected.get((key,int(d8(ret_anchor))),{})
        day=official[asof].get(key,{})
        prior=[official[d].get(key,{}) for d in recent]
        close,op,volume=(day.get(f) for f in ('close','open','volume'))
        paired_close=num(paired.get('close'),positive=True)
        aligned=paired_close is not None and close is not None and abs(paired_close-close)<.005
        values=[num(r.get('volume'),positive=True) for r in prior]
        baseline=statistics.mean(values) if all(v is not None for v in values) else None
        vol_ratio=ratio(volume,baseline)
        d20=ratio(close,paired.get('ma20'),difference=True) if aligned else None
        d60=ratio(close,paired.get('ma60'),difference=True) if aligned else None
        ret20=ratio(close,anchor.get('close'),difference=True) if aligned else None
        ret4=ratio(close,paired_four.get('close'),difference=True) if aligned else None
        ret4_source='PAIRED_QFQ' if ret4 is not None else None
        if ret4 is None and continuous_close_reference([*reversed(prior),day]):
            ret4=ratio(close,prior[-1]['close'],difference=True)
            ret4_source='G4DAY_CONTINUOUS_NATIVE_PRECLOSE'
        body=ratio(close,op,difference=True)
        day_ret=ratio(close,day.get('pre_close'),difference=True)
        st=paired.get('is_st_snapshot')
        limit=prior_limit_rows.get(key)
        limit_price=num(limit.get('close'),positive=True) if limit else None
        observed_lianban=bool(limit_price and num(close,positive=True) and abs(close-limit_price)<.005)
        witnessed_name=official_names.get(key)
        name=clean(witnessed_name) if witnessed_name else None
        risk_name=(name.startswith(('ST','*ST','SST','S*ST','退')) or name.endswith('退')) if name else None
        st_basis='DATED_TDX_OFFICIAL_G4DAY_SECURITY_NAME' if risk_name is not None else None
        dated_st=int(risk_name) if risk_name is not None else None
        name_matches=bool(name and name==clean(item['name']))
        extended=conclusive_or(compare(ret20,operator.ge,RULES['extended_ret20']),
                               compare(d60,operator.ge,RULES['extended_dist_ma60']))
        heavy_bear=conclusive_and(extended,compare(body,operator.le,RULES['long_bear_body']),
                                   compare(vol_ratio,operator.ge,RULES['huge_volume']))
        weak=conclusive_and(compare(d20,operator.lt,0),compare(ret4,operator.le,RULES['weak_ret4']))
        built=[]
        if baseline is not None:
            for d,r in zip([asof,*recent],[day,*prior],strict=True):
                relative=ratio(r.get('volume'),baseline)
                green=ratio(r.get('close'),r.get('open'),difference=True)
                if relative is not None and relative>=RULES['building_volume'] and green is not None and green>=RULES['building_up_move']:
                    built.append(d.isoformat())
        settled=conclusive_and(compare(vol_ratio,operator.le,RULES['settle_volume']),
                                 compare(d20,operator.ge,0),compare(day_ret,operator.ge,RULES['settle_min_return']))
        prev_limit=paired.get('is_limit_up_est') if aligned else None
        limit_source=paired.get('price_limit_source') if prev_limit in (0,1) else None
        board_count=paired.get('limit_board_count_est') if prev_limit==1 else None
        data_conflict=bool(observed_lianban and prev_limit==0)
        if observed_lianban:
            prev_limit=1
            limit_source='PUBLIC_PRIOR_LIMIT_RECAP_NATIVE_PRICE_MATCH'
            board_count=limit['consecutive']
        elif close is not None and close<day['high']-.000001:
            data_conflict=prev_limit==1
            prev_limit=0
            limit_source='TDX_PRIOR_CLOSE_BELOW_PRIOR_TRADED_HIGH'
        filters=[]
        if not item['news_supported']:
            filters.append('SINGLE_NAME_WITHOUT_CONFIRMING_THEME_OR_ANNOUNCEMENT')
        if not day:
            filters.append('PRIOR_ASOF_QUOTE_MISSING')
        if risk_name or st==1:
            filters.append('ST_OR_DELIST')
        if dated_st is None or (st in (0,1) and st!=dated_st):
            filters.append('PRIOR_ST_UNKNOWN')
        if not name_matches:
            filters.append('PRIOR_DATE_STOCK_NAME_UNVERIFIED_OR_MISMATCH')
        if day and (heavy_bear is None or weak is None):
            filters.append('STATIC_RISK_INPUT_UNVERIFIED')
        if heavy_bear is True:
            filters.append('EXTENDED_HEAVY_VOLUME_BEAR')
        if weak is True:
            filters.append('BROKEN_WEAK_STRUCTURE')
        if data_conflict or prev_limit not in (0,1):
            filters.append('PRIOR_LIMIT_STATUS_UNVERIFIED_OR_CONFLICT')
        if prev_limit==0 and not built and settled is not True:
            filters.append('A1_BUILD_OR_SETTLE_NOT_WITNESSED')
        pool='A1' if not filters and prev_limit==0 else 'A2' if not filters and prev_limit==1 else None
        rows.append(dict(**item,authority_prior_date=asof.isoformat(),prior_panel_name=paired.get('name'),prior_witness_name=witnessed_name,prior_name_matches_dictionary=name_matches,
                         prior_open=op,prior_close=close,prior_volume=volume,prior_avg_volume_4=baseline,
                         prior_rel_volume=vol_ratio,prior_candle_open_to_close=body,prior_ret20=ret20,
                         prior_ret4=ret4,prior_ret4_source=ret4_source,prior_dist_ma20=d20,prior_dist_ma60=d60,
                         prior_is_st_snapshot=dated_st,prior_selector_st=st,
                         prior_st_name_marker=risk_name,prior_st_basis=st_basis,prior_limit_up_est=prev_limit,
                         prior_limit_board_count_est=board_count,prior_limit_source=limit_source,
                         prior_public_board_type=limit['board_type'] if observed_lianban else None,
                         prior_pair_bar_found=bool(paired),prior_pair_native_aligned=aligned,
                         prior_g4day_bar_found=bool(day),prior_heavy_bear=heavy_bear,prior_weak=weak,
                         prior_build_sessions=built,prior_volume_settled=settled,
                         stage_a_pool=pool,stage_a_selected=bool(pool),stage_a_drop_reasons=filters))
    return rows

def auction_stage(day, rows, trade_window_ready):
    if not trade_window_ready:
        return dict(status='NOT_DUE',detail='TARGET_AUCTION_WINDOW_NOT_ELAPSED'), {}
    root=OPENING/d8(day)/'STAGE_0925'
    selected={r['ts_code'] for r in rows if r['stage_a_pool']=='A1'}
    start=datetime.combine(day,time(9,25),CST)
    deadline=start+timedelta(seconds=5)
    attempts=[]
    rows_by_code={}
    for path in sorted((root/'attempts').glob('*.json')):
        doc,digest=json_doc(path)
        data=doc.get('payload') or {}
        capture=data.get('captured_at')
        if not capture or doc.get('trade_date')!=d8(day) or doc.get('stage_id')!='STAGE_0925':
            continue
        observed=aware(capture)
        if not start<=observed<=deadline:
            continue
        source=data.get('source') or doc.get('source')
        if source!='NATIVE_A_OPENING_SNAPSHOT':
            continue
        native_rows=data.get('rows') or []
        attempts.append(dict(attempt_id=doc.get('attempt_id'),receipt_sha256=digest,
                             captured_at_cst=observed.isoformat(),error=doc.get('error'),status=doc.get('status'),
                             row_count=len(native_rows),missing_symbol_count=len(data.get('missing_symbols') or doc.get('missing_symbols') or []),
                             error_samples=[
                                 next(e for e in (data.get('errors') or []) if e.startswith(prefix))
                                 for prefix in ('FUTU_BATCH_', 'TDX_QUOTES:', 'BJ_QUOTE_')
                                 if any(e.startswith(prefix) for e in (data.get('errors') or []))]))
        # L1 quote-only native snapshots cannot assert indicative auction ratio,
        # observed lock state, or execution without an explicit contract.
        for raw in native_rows:
            code=raw.get('ts_code')
            if code not in selected or raw.get('auction_evidence_contract')!='A_0925_FINAL_AUCTION_EXECUTABILITY_V1':
                continue
            if doc.get('error') or not raw.get('exchange_snapshot_at') or aware(raw['exchange_snapshot_at'])!=start:
                continue
            op=num(raw.get('auction_open_price'),positive=True)
            upper=num(raw.get('exchange_limit_up_price'),positive=True)
            pclose=num(raw.get('prior_unadjusted_close'),positive=True)
            volume_ratio=num(raw.get('auction_volume_ratio'),positive=True)
            locked=raw.get('opening_locked_upper_limit')
            executable=raw.get('at_open_offer_executable')
            if any(v is None for v in (op,upper,pclose,volume_ratio)) or type(locked) is not bool or type(executable) is not bool:
                continue
            upper_open=abs(op-upper)<=0.000001
            if (locked and (not upper_open or executable)) or (upper_open and not locked and not executable):
                continue
            if code in rows_by_code:
                raise EvidenceGap(f'DUPLICATE_COMPATIBLE_AUCTION_WITNESS:{code}')
            gap=op/pclose-1
            rows_by_code[code]=dict(stage_b_auction_gap=gap,stage_b_auction_volume_ratio=volume_ratio,
                                    stage_b_open_locked=locked,stage_b_observed_executable=executable,
                                    stage_b_selected=not locked and executable and RULES['auction_gap_min']<=gap<=RULES['auction_gap_max']
                                    and volume_ratio>=RULES['auction_volume_ratio_min'])
    if not rows_by_code:
        return dict(status='FAIL_NO_VERIFIED_0925_A_AUCTION',attempts=attempts,coverage=0,
                    selected_count=None,proven_locked_open_count=None), rows_by_code
    status='PASS' if set(rows_by_code)==selected else 'PARTIAL_VERIFIED_SUBSET_ONLY'
    return dict(status=status,attempts=attempts,coverage=len(rows_by_code),
                selected_count=sum(r['stage_b_selected'] for r in rows_by_code.values()),
                proven_locked_open_count=sum(r['stage_b_open_locked'] for r in rows_by_code.values())), rows_by_code

def truth_after_selection(day):
    if day!=date(2026,12,7):
        return {},None
    raw=TRUTH.read_bytes()
    require(sha(raw)==TRUTH_SHA,'JIUYAN_FIXED_DENOMINATOR_SHA_MISMATCH')
    text=raw.decode('utf-8-sig')
    result={x['ts_code']:x for x in csv.DictReader(io.StringIO(text))}
    require(len(result)==95,'JIUYAN_FIXED_DENOMINATOR_ROW_COUNT_MISMATCH')
    return result,TRUTH_SHA

def post_close(day,stage_rows,stage_b,sealed,board_root,by_number,now):
    require(HEX.fullmatch(sealed),'A_B_DECISION_SHA_REQUIRED_BEFORE_OUTCOME')
    truth,truth_sha=truth_after_selection(day)
    codes=set(truth)|{r['ts_code'] for r in stage_rows if r['stage_a_selected']}
    daily,lineage=exact_projection(day,[day],codes,DAILY)
    official,_,native_lineage=official_day(day,codes,now)
    public_limit,limit_lineage=governed_limit_rows(board_root,day,now,by_number)
    prior_key=int(d8(day))
    def describe(code):
        paired=daily.get((code,prior_key),{})
        bar=official.get(code,{})
        op,high,low,close=(num(bar.get(k),positive=True) for k in ('open','high','low','close'))
        paired_close=num(paired.get('close'),positive=True)
        aligned=close is not None and paired_close is not None and abs(close-paired_close)<.005
        upper=num(paired.get('limit_up_price_est'),positive=True) if aligned else None
        public=public_limit.get(code,{})
        recap_aligned=bool(public and close is not None and abs(close-public['close'])<.005)
        if recap_aligned and upper is None:
            upper=public['close']
        upper_open=None if op is None or upper is None else abs(op-upper)<.005
        close_limit=paired.get('is_limit_up_est') if aligned else None
        if recap_aligned:
            close_limit=1
        elif close is not None and close<high-.000001:
            close_limit=0
        observed_flat=bool(bar and abs(high-low)<.000001)
        if bar and not observed_flat:
            all_day_one_word=False
        elif observed_flat and close_limit in (0,1):
            all_day_one_word=bool(close_limit)
        else:
            all_day_one_word=None
        day_pnl=ratio(close,op,difference=True)
        side=RULES['hypothetical_slippage_each_side_bps']/10000
        observed=ratio(close,bar.get('pre_close'),difference=True)
        eligible=day_pnl is not None and all_day_one_word is False
        status=('DAILY_OHLC_DIAGNOSTIC' if eligible else 'EXCLUDED_VERIFIED_DAILY_ONE_WORD' if all_day_one_word
                else 'DAY_LIMIT_AT_FLAT_OHLC_UNVERIFIED' if day_pnl is not None else 'DATED_NATIVE_OHLC_MISSING')
        return dict(outcome_open=op,outcome_high=high,outcome_low=low,outcome_close=close,
                    outcome_pct_chg_native=observed*100 if observed is not None else None,
                    outcome_close_at_upper_limit_est=close_limit,
                    outcome_day_one_word_est=all_day_one_word,
                    outcome_upper_limit_price_est=upper,outcome_open_at_upper_limit_est=upper_open,
                    outcome_limit_source='PUBLIC_LIMIT_RECAP_NATIVE_PRICE_MATCH' if recap_aligned else
                    'TDX_CLOSE_BELOW_REALIZED_HIGH' if close_limit==0 and close is not None and close<high-.000001 else
                    paired.get('price_limit_source') if aligned else None,
                    outcome_public_board_type=public.get('board_type'),outcome_public_board_price=public.get('close'),
                    outcome_public_board_pct=public.get('pct'),outcome_public_board_first_seal=public.get('first_seal'),
                    outcome_open_to_close=day_pnl,
                    outcome_open_to_close_slippage=(close*(1-side)/(op*(1+side))-1) if day_pnl is not None else None,
                    outcome_open_to_close_eligible=eligible,outcome_mark_status=status,
                    outcome_official_bar_available=bool(bar))
    out=[]
    for row in stage_rows:
        code=row['ts_code']
        extra=describe(code) if row['stage_a_selected'] else {}
        truth_row=truth.get(code)
        out.append(row | dict.fromkeys(AUCTION_FIELDS) | stage_b.get(code,{})
                   | dict.fromkeys(OUTCOME_FIELDS) | extra
                   | dict(hit_jiuyan_95=(truth_row is not None) if truth_sha else None,
                          jiuyan_attribution=truth_row.get('jiuyan_attribution') if truth_row else None))
    all_truth=[]
    for code,r in sorted(truth.items()):
        all_truth.append(dict(ts_code=code,name=r['name'],jiuyan_attribution=r['jiuyan_attribution'],**describe(code)))
    return out,all_truth,dict(truth_count=len(truth) if truth_sha else None,truth_sha256=truth_sha,
                              authority=lineage,official_native_outcomes=native_lineage,public_limit_witness=limit_lineage)

def write_json(path,value):
    store_bytes(path,canonical(value)+b'\n')

def store_bytes(path,blob):
    # The enclosing output directory is created exclusively for this run.
    # Rename prevents a consumer from reading a partially generated artifact.
    temporary=path.with_suffix(path.suffix+'.part')
    with temporary.open('xb') as stream:
        stream.write(blob)
    temporary.replace(path)

def csv_bytes(rows, *, fields=None):
    stream=io.StringIO(newline='')
    if fields is None:
        fields=list(dict.fromkeys(k for r in rows for k in r))
    writer=csv.DictWriter(stream,fieldnames=fields)
    writer.writeheader()
    for row in rows:
        writer.writerow({k:'|'.join(map(str,v)) if isinstance(v,list) else '' if v is None else v for k,v in row.items()})
    return stream.getvalue().encode('utf-8-sig')

def new_output(path):
    target=path.resolve()
    permitted=(LEARN/'agents调试/_active_runs').resolve()
    archive=(DESKTOP/'待删除文件夹').resolve()
    own=(Path(__file__).resolve().parent).resolve()
    require(own.is_relative_to(permitted) or own.is_relative_to(archive),'UNAPPROVED_SCRIPT_LOCATION')
    require(target not in (own,permitted) and target.is_relative_to(permitted),'OUTPUT_MUST_BE_ACTIVE_RUN_LOCAL')
    target.mkdir(parents=True,exist_ok=False)
    return target

def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--date',required=True,type=date.fromisoformat)
    ap.add_argument('--cutoff',type=time.fromisoformat)
    ap.add_argument('--board-root',type=Path,default=BOARD)
    ap.add_argument('--out',type=Path)
    ap.add_argument('--board-only',action='store_true')
    ap.add_argument('--stage-a-only',action='store_true')
    ap.add_argument('--skip-outcome',action='store_true')
    args=ap.parse_args(argv)
    day=guard_date(args.date)
    now=datetime.now(CST)
    require(day<=now.date(),'TARGET_DATE_NOT_YET_OBSERVABLE')
    a_cutoff=args.cutoff or (time(8,40) if now.date()==day and now.time()<time(9,15) else time(9,15))
    require(a_cutoff.tzinfo is None and time(8,0)<=a_cutoff<=time(9,15),'UNSUPPORTED_A_CUTOFF')
    requested=datetime.combine(day,a_cutoff,CST)
    # For a live run an unelapsed cutoff can never authorize future observations.
    cutoff=min(requested,now)
    articles,board=board_snapshot(args.board_root,day,cutoff)
    master=directory(MASTER)
    candidates,themes,calendar_nodes=article_candidates(articles,master)
    article_meta=[{k:v for k,v in x.items() if k not in ('body','author_tags')} for x in articles]
    context=dict(governance=GOVERNANCE,trade_date=day.isoformat(),news_cutoff_cst=cutoff.isoformat(),
                 board=board,articles=article_meta,theme_support=themes,calendar_nodes=calendar_nodes,
                 dictionary_sha256=master[3],raw_candidate_count=len(candidates),
                 article_count_distribution=dict(Counter(r['article_count'] for r in candidates.values())))
    if args.board_only:
        print(json.dumps({k:v for k,v in context.items() if k not in ('calendar_nodes','theme_support')},ensure_ascii=False))
        return 0
    calendar=load_module('a_share_market_calendar',UPSTREAM/'market_calendar.py')
    require(calendar.evaluate_a_share_trade_date(d8(day))['eligible'],'TARGET_NOT_TRADING_DAY')
    context['calendar_nodes']=calendar_window(calendar_nodes,day,calendar)
    prior=prior_sessions(day,1,calendar)[0]
    recent=prior_sessions(prior,4,calendar)
    anchor=prior_sessions(prior,20,calendar)[-1]
    projected,lineage=exact_projection(prior,[anchor,*sorted(recent),prior],set(candidates),STATIC)
    require(aware(lineage['manifest_local_mtime_cst'])<cutoff,'PRIOR_PAIR_NOT_WITNESSED_BY_A_CUTOFF')
    prior_limit,limit_lineage=governed_limit_rows(args.board_root,prior,cutoff,master[2])
    official={}
    g4day_witnesses=[]
    official_names={}
    for exact_day in [*sorted(recent),prior]:
        quotes,names,witness=official_day(exact_day,set(candidates),cutoff)
        official[exact_day]=quotes
        g4day_witnesses.append(witness)
        if exact_day==prior:
            official_names=names
    static=static_stage(candidates,prior,projected,recent,anchor,prior_limit,official,official_names)
    watch=sorted([r for r in static if r['stage_a_selected']],
                 key=lambda r:(-r['article_count'],-len(r['hard_announcement_article_ids']),
                               -(r['prior_limit_board_count_est'] or 0),r['ts_code']))
    split={pool:[r for r in watch if r['stage_a_pool']==pool] for pool in ('A1','A2')}
    stage_a=dict(status='PASS' if watch else 'FAIL_NO_STAGE_A_PICKS',authority=lineage,prior_limit_witness=limit_lineage,
                 official_native_witnesses=g4day_witnesses,
                 count=len(watch),codes=[r['ts_code'] for r in watch],
                 pools={pool:dict(count=len(items),codes=[r['ts_code'] for r in items]) for pool,items in split.items()},
                 rules=RULES,rows=static)
    default=LEARN/'agents调试/_active_runs'/f'V5_126_BUGFIX_{d8(day)}'/f'run_{now:%H%M%S_%f}'
    out=new_output(args.out or default)
    write_json(out/'stage_a_frozen.json',dict(context=context,stage_a=stage_a))
    stage_a_sha=sha((out/'stage_a_frozen.json').read_bytes())
    opening_only=args.stage_a_only or a_cutoff<time(9,15)
    b_due=not opening_only and now>=datetime.combine(day,time(9,25,5),CST)
    try:
        b,auction=auction_stage(day,static,b_due)
        if opening_only:
            b={'status':'STAGE_A_ONLY','selected_count':None}
    except (EvidenceGap,OSError,KeyError,TypeError,ValueError) as error:
        b=dict(status='FAIL_AUCTION_WITNESS_INVALID',detail=str(error),selected_count=None)
        auction={}
    write_json(out/'stage_b_frozen.json',dict(governance=GOVERNANCE,stage_a_sha256=stage_a_sha,stage_b=b,rows=auction))
    seal=sha((out/'stage_b_frozen.json').read_bytes())
    outcome_now=now>=datetime.combine(day,time(15),CST)
    truth_rows=[]
    rows=[r | dict.fromkeys(AUCTION_FIELDS) | auction.get(r['ts_code'],{}) | dict.fromkeys(OUTCOME_FIELDS)
          | dict(hit_jiuyan_95=None,jiuyan_attribution=None) for r in static]
    outcome=dict(status='NOT_DUE' if not outcome_now and not opening_only else 'SKIP_REQUESTED')
    if outcome_now and not opening_only and not args.skip_outcome:
        try:
            rows,truth_rows,outcome=post_close(day,static,auction,seal,args.board_root,master[2],now)
            outcome['status']='PASS_DAILY_PANEL_JOIN'
        except (EvidenceGap,OSError,KeyError,TypeError,ValueError) as error:
            outcome=dict(status='FAIL_OUTCOME_UNVERIFIED',detail=str(error))
    store_bytes(out/'candidates.csv',csv_bytes(rows))
    for pool,items in split.items():
        store_bytes(out/f'observation_{pool}.csv',csv_bytes(items,fields=list(static[0])))
    write_json(out/'calendar.json',dict(governance=GOVERNANCE,trade_date=day.isoformat(),nodes=context['calendar_nodes']))
    summary=dict(context=context,stage_a={k:v for k,v in stage_a.items() if k!='rows'},stage_b=b,
                 outcome=outcome,truth=truth_rows,stage_a_frozen_sha256=stage_a_sha,
                 stage_b_frozen_sha256=seal,output_dir=str(out))
    write_json(out/'run_summary.json',summary)
    files={p.name:sha(p.read_bytes()) for p in sorted(out.iterdir()) if p.is_file()}
    write_json(out/'sha256_manifest.json',dict(governance=GOVERNANCE,source_code_sha256=sha(Path(__file__).read_bytes()),files=files))
    full_pass=(b['status']=='PASS' and outcome['status']=='PASS_DAILY_PANEL_JOIN')
    status='FAIL_E2E'
    if watch and opening_only:
        status='PASS_WATCHLIST'
    elif watch and full_pass:
        status='PASS_E2E'
    print(json.dumps(dict(status=status,board_articles=len(articles),raw_candidates=len(rows),a_count=len(watch),
                          A1=len(split['A1']),A2=len(split['A2']),
                          b_status=b['status'],outcome_status=outcome['status'],output_dir=str(out)),ensure_ascii=False))
    return 0 if status.startswith('PASS_') else 2

if __name__=='__main__':
    try:
        sys.exit(main())
    except (EvidenceGap,OSError,KeyError,TypeError,ValueError) as failure:
        print(json.dumps(dict(status='FAIL',error=f'{type(failure).__name__}:{failure}'),ensure_ascii=False),file=sys.stderr)
        sys.exit(2)
