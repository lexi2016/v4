"""HKC-only 14-field cases and V4 readonly snapshots."""
from datetime import date,datetime
from pathlib import Path
import hashlib
import json
import re
import sys

FIELDS=frozenset(("case_id","trade_date","code","name","rank","pct_chg_close","adv20_hkd","adv20_rank",
                 "pos_52w_pct","t1_tech_state","t1_catalyst_pit","funnel_result","lesson_tag","evidence"))

def raw(data):
    return (json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':'))+'\n').encode()

def sha(data):
    return hashlib.sha256(data).hexdigest()

def read(path):
    if path.is_symlink() or path!=path.resolve():
        raise ValueError("invalid input path")
    return json.loads(path.read_bytes())

def publish(home,kind,trade_day,data,generated):
    if kind not in ('mistakes','premarket','postmarket') or date.fromisoformat(trade_day).year!=2026:
        raise ValueError("wrong namespace")
    dest=home/'readonly_exports'/'HKC'/'HK'/kind/trade_day
    dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.exists():
        raise FileExistsError(dest)
    stage=dest.with_name('.'+trade_day+'-staging')
    stage.mkdir()
    name=f'HKC_{trade_day.replace("-","")}_{kind.upper()}_01'
    rows=data.get('rows')
    if not isinstance(rows,list) or any(r['trade_date']!=trade_day or not re.fullmatch(r'HK\.\d{5}',r['code']) for r in rows):
        raise ValueError("HKC snapshot row scope")
    doc=raw(dict(schema_version="hub.readonly.v1",project_id="HKC",market="HK",market_scope="HK_CONNECT",
                 kind=kind,trade_date=trade_day,as_of=generated,RESEARCH_ONLY=True,NO_GO=True,
                 NO_CUTOVER_POLICY="ACTIVE",NO_PARAMETER_TUNING=True,FIT=0,production_allowed=False,
                 buy_gate_updated=False,orders_sent=False,**data))
    if len(doc)>9000000:
        raise ValueError("oversize")
    (stage/'data.json').write_bytes(doc)
    (stage/'data.receipt.json').write_bytes(raw(dict(run_id=name,generated_at=generated,bytes=len(doc),sha256=sha(doc))))
    stage.rename(dest)
    return dest

def lesson(tech,row,covered,risk):
    if not covered:return 'CARD_MISSING'
    if row['match']:return 'HIT'
    if risk:return 'VETO_REVIEW'
    if 'LIQUIDITY' in tech['reasons']:
        if (tech.get('adv20') or 0)<30e6 or (tech.get('close') or 0)<1:return 'LIQUIDITY_FLOOR'
        return 'TOP150_EXCLUDED'
    if row.get('premarket_leads'):return 'CATALYST_REVIEW'
    if tech.get('build') or tech.get('up5',0)>=4:return 'BUILDUP_REVIEW'
    if any(tech.get(k) for k in ('reversal','lower_wick','spring')):return 'REVERSAL_REVIEW'
    if tech.get('trend'):return 'TREND_REVIEW'
    return 'NO_VERIFIED_SETUP'

def build(close,screen,card,origin,coverage=True):
    day=close['date']
    if date.fromisoformat(day).year!=2026 or screen['day']!=day:
        raise ValueError("date or window mismatch")
    if coverage and (not card or card['day']!=day or len(card['watch'])>18):
        raise ValueError("card mismatch")
    tech={x['code']:x for x in screen['rows']}
    watch={x['code']:x for x in card.get('watch',[])}
    cases=[]
    for i,r in enumerate(close['rows'],1):
        c=r['code']; t=tech.get(c,dict(code=c,reasons=['NO_VERIFIED_ELIGIBILITY']))
        if r['rank']!=i or not re.fullmatch(r'HK\.\d{5}',c):raise ValueError("invalid Top20")
        if coverage and bool(c in watch)!=r['match']:raise ValueError("membership disagreement")
        prior=screen['previous']; risk=[k for k in r.get('veto',[]) if k.startswith(('VETO_', 'LOCK_','UNLOCK_'))]
        cutoff=day+'T08:20:00+08:00'
        leads=r.get('premarket_leads',[])
        if any(not datetime.fromisoformat(x['published'])<datetime.fromisoformat(cutoff) for x in leads):
            raise ValueError("late premarket evidence")
        position=t.get('range_proxy')
        tag=lesson(t,r,coverage,risk)
        outcome=('HIT' if r['match'] else 'MISS') if coverage else 'UNKNOWN'
        row=dict(case_id=f"HKC-{day}-{c[3:]}",trade_date=day,code=c,name=r['name'],rank=i,pct_chg_close=r['pct'],
                 adv20_hkd=t.get('adv20'),adv20_rank=t.get('rank'),
                 pos_52w_pct=None,
                 t1_tech_state=dict(as_of=prior,signal=t.get('signal'),position_2026_proxy_pct=100*position if position is not None else None,
                       depth=t.get('depth'),J=t.get('J'),up5=t.get('up5'),vol5=t.get('vol5'),lower_wick=t.get('lower_wick'),
                       spring=t.get('spring'),build=t.get('build'),reversal=t.get('reversal'),trend=t.get('trend'),s1=t.get('s1')),
                 t1_catalyst_pit=dict(cutoff=cutoff,state='PUBLISHED_TITLE_VERIFIED' if leads else 'NO_CONFIRMED_MATCH',
                                     title_evidence=leads,risk_tags=risk,complete=False),
                 funnel_result=dict(result=outcome,risk_level='VETO' if risk else None,primary_r06_replay=origin=='R06_RETROSPECTIVE',
                                    original_result=('HIT' if r['actual_original'] else 'MISS') if r.get('actual_original') is not None else None,
                                    rejection=r.get('veto',[]),tier=watch.get(c,{}).get('tier')),
                 lesson_tag=tag,evidence=dict(origin=origin,tick_hkt=r['tick'],V4_close=close['V4_close'],
                        chart_ref=None,pit_certified=False,fix_status='OPEN' if tag not in ('HIT','LIQUIDITY_FLOOR') else None))
        if set(row)!=FIELDS:raise ValueError("case schema drift")
        cases.append(row)
    if len(cases)!=20 or len({r['case_id'] for r in cases})!=20:
        raise ValueError("Top20 count")
    return cases

def v4_rows(cases):
    return [dict(**row,market='HK',market_scope='HK_CONNECT',
                 result=row['funnel_result']['result'],risk_level=row['funnel_result']['risk_level'],
                 observed_model_0_2_hit=None,model_0_2_hit=None,stage_union_hit=None,
                 first_stage=None,all_stages=[],classification=None,chart_ref=None,
                 hkc_observation_hit={'HIT':True,'MISS':False,'UNKNOWN':None}[row['funnel_result']['result']])
            for row in cases]

def run(home,source,target_day,generated):
    trade_day=date.fromisoformat(target_day)
    if trade_day.year!=2026:raise ValueError("outside 2026")
    stamp=trade_day.strftime('%Y%m%d')
    if stamp=='20261214':
        names=[source/'20261214_result/top20.json',source/'review14.json',source/'20261214_result/card.json']
        origin='R06_RETROSPECTIVE'
    else:
        names=[source/stamp/'1615/top20.json',source/stamp/'0820/technical.json',source/stamp/'0842/card.json']
        origin='VERIFIED_NATURAL_CARD'
        if read(source/stamp/'0842/result.json')['status']!='SEALED_RESEARCH_ONLY' or (
                read(source/stamp/'1615/result.json')['status']!='COMPLETE'):
            raise ValueError("natural evidence incomplete")
    rows=build(*map(read,names),origin)
    for row in rows:
        row['evidence']['source_sha256']={p.name:sha(p.read_bytes()) for p in names}
    dest=publish(home,'mistakes',target_day,dict(rows=v4_rows(rows),evidence_status=origin),generated)
    target=home/(stamp+'.v4.jsonl')
    with target.open('xb') as f:
        for row in rows:f.write(raw(row))
    print(sha(target.read_bytes()),len(rows),dest.name)
if __name__=='__main__':
    root,source=map(Path,sys.argv[1:3])
    run(root,source,*sys.argv[3:])
