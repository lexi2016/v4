"""Retrospective evidence joins. A mention, pool membership and causality are separate."""
from collections import Counter
from datetime import datetime, time, timedelta
import json
from pathlib import Path
import re

from .drive import BASE, POLICY, TZ, digest, now, Fault


def read_json(path):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 9_000_000:
        raise ValueError('INVALID_LOCAL_EVIDENCE')
    return json.loads(path.read_bytes())


def lock_for(day, instant, base=BASE):
    root=base.parent/'one-shot'
    paths=list(root.glob(day.strftime('%Y%m%d')+'-*/lock/research_lock.json'))
    if len(paths)!=1:
        return {},dict(status='UNKNOWN',reason='MISSING_OR_AMBIGUOUS_LOCK')
    path=paths[0]
    try:
        obj=read_json(path)
        receipt=read_json(path.with_name('research_lock.receipt.json'))
        raw=path.read_bytes()
        stamp=datetime.fromisoformat(obj['observed_at'])
        roster=obj['roster']
        if (obj['trade_date']!=str(day) or receipt['trade_date']!=str(day)
            or stamp.tzinfo is None or stamp.astimezone(TZ).date()!=day or stamp>instant
            or not time(8,35) <= stamp.astimezone(TZ).time() < time(8,36)
            or receipt['observed_at']!=obj['observed_at'] or receipt['sha256']!=digest(raw)
            or receipt['bytes']!=len(raw) or receipt['count']!=len(roster)
            or obj['status']!='ACCEPTED' or receipt['status']!='ACCEPTED'
            or any(k in obj and obj[k]!=v or k in receipt and receipt[k]!=v for k,v in POLICY.items())
            or any(obj.get(k)!=POLICY[k] or receipt.get(k)!=POLICY[k] for k in
                   ('RESEARCH_ONLY','FIT','production_allowed','buy_gate_updated','orders_sent'))
            or obj.get('market')!='A' or not isinstance(roster,dict)
            or not all(re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',c) and isinstance(v,list)
                       for c,v in roster.items())
            or len({c[:6] for c in roster})!=len(roster)):
            raise ValueError('LOCK_IDENTITY')
        return {c[:6]:v for c,v in roster.items()},dict(status='VERIFIED',sha256=digest(raw),
            observed_at=stamp.isoformat(),signal_date=obj.get('signal_date'))
    except (OSError,ValueError,KeyError,TypeError):
        return {},dict(status='UNKNOWN',reason='INVALID_LOCK')


def local_early(day, base=BASE):
    root=base/'primary'/day.strftime('%Y%m%d')
    mentions, announcements=[],[]
    meta=dict(morning='UNKNOWN',announcements='UNKNOWN',pool='UNKNOWN')
    mention_keys,ann_keys=set(),set()
    for slot in ('0815','0824','0828'):
        try:
            x=read_json(root/slot/'morning_research.json')
            stamp=datetime.fromisoformat(x['observed_at']).astimezone(TZ)
            if x['trade_date']!=str(day) or stamp.date()!=day or stamp.time()>time(8,30):
                continue
            if not x.get('news') or not x['news'].get('stock_mentions'):
                continue
            if meta['morning']=='UNKNOWN':
                meta['morning']=dict(slot=slot,observed_at=x['observed_at'],errors=x.get('errors',[]),
                                     signal=(x.get('master') or {}).get('signal'))
            for m in x['news']['stock_mentions']:
                key=(m.get('stock_code'),m.get('source_url'))
                if key not in mention_keys:
                    mention_keys.add(key)
                    mentions.append({**m,'observed_at':x['observed_at']})
        except (OSError,ValueError,TypeError,KeyError):
            continue
    for slot in ('0800','0820','0827'):
        try:
            x=read_json(root/slot/'ann_research.json')
            stamp=datetime.fromisoformat(x['completed_at']).astimezone(TZ)
            if x['trade_date']!=str(day) or stamp.date()!=day or stamp.time()>time(8,30):
                continue
            if not x.get('rows') and not x.get('cninfo_only'):
                continue
            existing=meta['announcements']
            if (existing=='UNKNOWN' or (x['status']=='OBSERVED' and existing.get('status')!='OBSERVED')):
                meta['announcements']=dict(slot=slot,status=x['status'],completed_at=x['completed_at'],
                                          prior_trade_date=x.get('prior_trade_date'))
            for r in x['rows']:
                key=r['article_id']
                if key not in ann_keys and r.get('available_0830'):
                    ann_keys.add(key)
                    announcements.append(r)
        except (OSError,ValueError,TypeError,KeyError):
            continue
    pool=None
    for slot in ('0829','0825'):
        try:
            x=read_json(root/slot/(f'MAC_PRIMARY_TOP200_{day:%Y%m%d}_{slot}.json'))
            if x['trade_date']!=str(day) or x['slot']!=slot or x['status']!='PASS':
                continue
            pool={r['code'] for r in x['rows']}
            meta['pool']=dict(slot=slot,count=len(pool))
            break
        except (OSError,ValueError,TypeError,KeyError):
            continue
    return mentions,announcements,pool,meta


def previous(day, signal, base=BASE):
    try:
        prior=datetime.strptime(signal,'%Y%m%d' if len(signal)==8 else '%Y-%m-%d').date()
        if prior>=day:
            return {},'UNKNOWN'
        for slot in ('1730','1630'):
            path=base/'archive'/prior.strftime('%Y%m%d')/slot/f'MAC_POSTMARKET_MOVERS_DRIVERS_{prior:%Y%m%d}.json'
            try:
                x=read_json(path)
                if x['trade_date']==str(prior) and x['slot']==slot and x['producer']=='MAC_POSTMARKET':
                    return {r['code']:r for r in x['rows']},str(prior)
            except (OSError,ValueError,KeyError,TypeError):
                pass
    except (ValueError,TypeError):
        pass
    return {},'UNKNOWN'


def union_stocks(stocks, source_evidence):
    result={c:dict(x) for c,x in stocks.items()}
    for tab in ('manual','ai'):
        for item in (source_evidence or {}).get(tab,[]):
            c=item['code']
            if c not in result:
                result[c]=dict(code=c,name=item['name'],board=None,pools=[],
                    driver_source='JYGS_ACTION_'+tab.upper(),driver_fact=item['summary'],
                    source_url=item['url'])
    return result


def build(day, stocks, *, source_evidence=None, base=BASE, instant=None, canonical=None):
    instant=instant or now()
    em_count=len(stocks)
    stocks=union_stocks(stocks,source_evidence)
    roster,lock=lock_for(day,instant,base)
    mentions,ann,pool,meta=local_early(day,base)
    if canonical and meta['morning']=='UNKNOWN':
        try:
            mentions=canonical()
            meta['morning']='CANONICAL_READ_AT_PM'
        except Exception:
            pass
    morning_meta=meta['morning'] if isinstance(meta['morning'],dict) else {}
    ann_meta=meta['announcements'] if isinstance(meta['announcements'],dict) else {}
    signal=lock.get('signal_date') or morning_meta.get('signal') or ann_meta.get('prior_trade_date')
    old,prior=previous(day,signal,base)
    meta['night']='UNKNOWN'
    if (base/'night').is_dir():
        from . import night
        try:
            from datetime import date
            target,night_prior=night.context(day-timedelta(days=1))
            if target!=day:
                raise ValueError('NIGHT_TARGET')
            snapshots,refs=night.verified(day,night_prior,instant,base=base,include_partial=True)
            if refs:
                meta['night']=dict(refs=refs,coverage='OBSERVED_NIGHT_ONLY')
            merged={}
            for r in [r for x in snapshots for r in x['rows']] + ann:
                if not r['available_0830']:
                    continue
                key=r['article_id']
                if key not in merged or r['observed_at']<merged[key]['observed_at']:
                    merged[key]=r
            ann=list(merged.values())
        except Exception as exc:
            # Night evidence is optional. Preserve independent post-market evidence.
            meta['night']='UNKNOWN'
            code=str(exc) if isinstance(exc,Fault) else ''
            meta['night_error']=code if re.fullmatch(r'[A-Z0-9_]{1,80}',code) else type(exc).__name__
    tabs,sector={},{}
    for tab,items in (source_evidence or {}).items():
        for item in items:
            if item['code'] not in stocks or stocks[item['code']]['name']!=item['name']:
                continue
            if tab not in tabs.setdefault(item['code'],[]):
                tabs[item['code']].append(tab)
            if item.get('sector'):
                sector[item['code']]=item['sector']
    by_mention={}
    for m in mentions:
        by_mention.setdefault(m.get('stock_code'),[]).append(m)
    by_ann={}
    for a in ann:
        for code in a['codes']:
            by_ann.setdefault(code,[]).append(a)
    rows=[]
    themes={}
    for code,stock in stocks.items():
        m=[x for x in by_mention.get(code,[]) if x.get('stock_name')==stock['name']]
        a=by_ann.get(code,[])
        tab=tabs.get(code,[])
        theme=sector.get(code) or stock.get('board') or 'UNKNOWN'
        theme_source='JYGS_SECTOR' if code in sector else ('BOARD_OBSERVATION' if stock.get('board') else 'UNKNOWN')
        prior_hit=(code in old) if prior!='UNKNOWN' else None
        row=dict(code=code,name=stock['name'],pools=stock['pools'],theme=theme,theme_source=theme_source,
                 preopen_mentioned=bool(m) if isinstance(meta['morning'],dict) else None,
                 retrospective_mentioned=bool(m) if meta['morning']=='CANONICAL_READ_AT_PM' else None,
                 locked_pool=code in roster if lock['status']=='VERIFIED' else None,
                 morning_pool=code in pool if pool is not None else None,
                 mentions=[{k:x.get(k) for k in ('source_title','source_url','trigger_basis','logic_excerpt','theme','observed_at',
                                          'published_at','published_timezone_status')} for x in m],
                 announcement_clues=[dict(title=x['title'],source_url=x['source_url'],
                   display_at=x['display_at'],observed_at=x['observed_at'],
                   cninfo_matches=x['cninfo_matches']) for x in a],
                 source_tabs=tab,post_source=stock.get('driver_source'),
                 post_fact=stock.get('driver_fact'),post_url=stock.get('source_url'),
                 prior_pool_hit=prior_hit,causality='CANNOT_CONFIRM')
        rows.append(row)
        count=themes.setdefault(theme,Counter())
        count.update(stocks=1,mentioned=int(bool(m)),announcement_clue=int(bool(a)),
                     prior_pool_hit=int(prior_hit is True))
    universe=set(stocks)
    mentioned={c for c,r in zip(stocks,rows) if r['mentions']}
    announced={c for c,r in zip(stocks,rows) if r['announcement_clues']}
    locked=set(roster) & universe if lock['status']=='VERIFIED' else None
    morning_known=isinstance(meta['morning'],dict)
    ann_known=(isinstance(meta['announcements'],dict) and
               meta['announcements'].get('status')=='OBSERVED')
    counts=dict(unique_stocks=len(universe),eastmoney_unique_stocks=em_count,
        jygs_only_stocks=len(universe)-em_count,
        mentioned=len(mentioned) if morning_known else None,
        retrospective_mentioned=len(mentioned) if meta['morning']=='CANONICAL_READ_AT_PM' else None,
        announcement_clues=len(announced) if isinstance(meta['announcements'],dict) or meta['night']!='UNKNOWN' else None,
        announcement_coverage=('FRESH_AS_OBSERVED' if ann_known else
                               'PARTIAL' if isinstance(meta['announcements'],dict) or meta['night']!='UNKNOWN'
                               else 'UNKNOWN'),
        locked=len(locked) if locked is not None else None,
        locked_total=len(roster) if locked is not None else None,
        mentioned_without_announcement=len(mentioned-announced) if morning_known and ann_known else None,
        announcement_without_mention=len(announced-mentioned) if morning_known and ann_known else None,
        mentioned_without_lock=len(mentioned-locked) if locked is not None and isinstance(meta['morning'],dict) else None,
        mention_or_announcement_without_lock=len((mentioned|announced)-locked)
          if locked is not None and morning_known and ann_known else None,
        universe_without_lock=len(universe-locked) if locked is not None else None,
        lock_outside_universe=len(set(roster)-universe) if locked is not None else None)
    return dict(lock=lock,early=meta,prior_trade_date=prior,rows=rows,counts=counts,
                theme_observations={k:dict(v) for k,v in themes.items()},causality='CANNOT_CONFIRM')
