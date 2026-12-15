"""Timed read-only observation and derived HKC exports."""
from datetime import datetime,timedelta
from pathlib import Path
import sys

from cases import publish, sha, build, raw, v4_rows
from shadow import INTEREST,POLICY_URL,FROZEN,SOP_SHA
from daily import load, now, radar, window, validate, dump
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode
import math
import journal

def original(source,stamp):
    good=source/stamp/'0842'
    if not (good/'result.json').exists():return None
    assert load(good/'result.json')['status']=='SEALED_RESEARCH_ONLY'
    seal=validate(source/stamp)
    accepted=load(good/'accepted.json')
    assert accepted['sha']==seal['sha']
    c=load(good/'card.json')
    assert c['seal']==seal['sha'] and c['verified']
    return c

def shadow(home,stamp):
    path=home/stamp/'shadow'
    if not (path/'result.json').exists():return None
    rec=load(path/'result.json')
    assert rec['status']=='COMPLETE' and rec['freeze']==FROZEN
    if rec.get('sop_sha256')!=SOP_SHA:return None
    assert rec['card_sha']==sha((path/'card.json').read_bytes())
    c=load(path/'card.json')
    assert c['kind']=='SHADOW_V2_2_RESEARCH'
    assert len(c['watch'])<=18 and c['day'].replace('-','')==stamp
    return c

def codes(card):
    return {r['code'][3:] for r in (card or {}).get('watch',[])}

def theme(rows):
    result={}
    for sector, universe in INTEREST.items():
        items=[]
        for code in universe:
            x=rows.get(code)
            if not x:continue
            hi=float(x.get('high') or 0)
            last=float(x['lasttrade'])
            items.append(dict(code='HK.'+code,pct=float(x['changepercent']),turnover_hkd=float(x['amount']),
                              from_session_high_pct=100*(last/hi-1) if hi and last<=hi else None,
                              S1_at_close=x.get('s1_at_close'),source_tick=x['ticktime']))
        result[sector]=dict(requested=['HK.'+i for i in universe],rows=items,
            observed_turnover_hkd=sum(x['turnover_hkd'] for x in items),
            verified_stock_net_flow_hkd=None,
            coverage='FULL' if len(items)==len(universe) else 'PARTIAL')
    return dict(policy=POLICY_URL,flow_status='NO_VERIFIED_STOCK_NET_FLOW',sectors=result)

def rates(top,main,alt):
    pool={r['symbol'] for r in top}
    assert len(pool)==20
    def single(c):
        if c is None:return dict(status='UNKNOWN',watch_count=None,hit_count=None,hit_rate=None)
        hits=sorted(pool & codes(c))
        return dict(status='VERIFIED_SOURCE',watch_count=len(c['watch']),hit_count=len(hits),hit_rate=len(hits)/20,hit_codes=hits)
    return dict(main=single(main),shadow=single(alt))

def returns(home,source,w):
    p=w.previous.strftime('%Y%m%d')
    sets={'main':original(source,p),'shadow':shadow(home,p)}
    pins={}; cur=radar.snapshot(w.target,True,pins)
    pre=radar.snapshot(w.previous,True,pins)
    result={}
    for name,card in sets.items():
        universe=sorted(codes(card)); vals=[]
        for code in universe:
            k='HK.'+code
            if k not in cur or k not in pre or pre[k]['close']<=0:
                continue
            if not .5<=cur[k]['close']/pre[k]['close']<=1.5:
                continue
            vals.append(dict(code=k,close_to_close_pct=100*(cur[k]['close']/pre[k]['close']-1)))
        result[name]=dict(card_date=str(w.previous),evaluated_date=str(w.target),samples=vals,
                          mean_pct=sum(x['close_to_close_pct'] for x in vals)/len(vals) if vals and len(vals)==len(universe) else None,
                          n=len(vals),denominator=len(universe) if card is not None else None,price_pins=pins)
    return result

def in_close_slot(clock):
    start=clock.replace(hour=16,minute=10,second=0,microsecond=0)
    return clock.utcoffset()==timedelta(hours=8) and start<=clock<=start+timedelta(minutes=25)

def close_receipt(src, content, w, clock):
    """Require the actual HKT receipt minute in the approved inclusive recovery window."""
    expected=journal.URL+'?'+urlencode(dict(page=1,num=20,sort='changepercent',asc=0,node='sgt_hk'))
    if src['url']!=expected or sha(content)!=src['sha']:
        raise ValueError('wrong close source or digest')
    received=datetime.fromisoformat(src['received'])
    if not in_close_slot(received) or received.date()!=w.target or received>clock:
        raise ValueError('close receipt outside HKT slot')
    if src.get('server'):
        server=parsedate_to_datetime(src['server'])
        if server.tzinfo is None or abs((received-server).total_seconds())>60:
            raise ValueError('server clock mismatch')
    top=journal.check(content,w,'1615')
    for row in top:
        tick=datetime.strptime(row['ticktime'],'%Y/%m/%d %H:%M:%S').replace(tzinfo=received.tzinfo)
        price=float(row['lasttrade'])
        if tick>received or not math.isfinite(price) or price<=0:
            raise ValueError('invalid close tick or price')
    return top

def close_bars(w,pins):
    try:
        return radar.snapshot(w.target,False,pins)
    except ValueError as exc:
        if str(exc)!='no same-day receipt '+w.stamp:
            raise
        return {}

def finish(home,source,w,out,main,alt):
    previous=source/w.stamp
    slot=previous/'1615'
    if not (slot/'raw.bin').is_file():slot=previous/'.1615-failed'
    src=load(slot/'source.json')
    content=(slot/'raw.bin').read_bytes()
    top=close_receipt(src,content,w,now())
    pins={}
    closed=radar.snapshot(w.target,True,pins)
    for item in top:
        quote=closed.get('HK.'+item['symbol'])
        if not quote or not math.isclose(float(item['lasttrade']),quote['close'],rel_tol=0,abs_tol=.00001):
            raise ValueError('V4 close mismatch '+item['symbol'])
    top20=slot/'top20.json'
    if top20.is_file() and main is not None:
        close=load(top20)
        if len(close['rows'])!=20:raise ValueError("R06 Top20 length")
        for i,(r,source_row) in enumerate(zip(close['rows'],top),1):
            assert (r['rank'],r['code'],r['price'],r['pct'],r['tick'],r['name'])==(
                i,'HK.'+source_row['symbol'],float(source_row['lasttrade']),
                float(source_row['changepercent']),source_row['ticktime'],source_row['name'])
        projection_sha=sha(top20.read_bytes())
    else:
        rows=[]
        for i,x in enumerate(top,1):
            k='HK.'+x['symbol']
            rows.append(dict(rank=i,code=k,name=x['name'],price=float(x['lasttrade']),
                             pct=float(x['changepercent']),tick=x['ticktime'],
                             match=k[3:] in codes(main) if main is not None else None,veto=[],premarket_leads=[]))
        close=dict(date=str(w.target),rows=rows,V4_close=dict(pins))
        projection_sha=sha(raw(close))
    techpath=previous/'0820/technical.json'
    if techpath.is_file():
        tech=load(techpath)
    else:
        candidate=previous/'.0820-failed/technical.json'
        tech=load(candidate) if candidate.is_file() else dict(day=str(w.target),previous=str(w.previous),rows=[])
    cases=build(close,tech,main or {},'VERIFIED_NATURAL_CARD' if main else 'NATURAL_CARD_UNVERIFIED',bool(main))
    for row in cases:
        row['evidence']['source_sha256']=dict(sina_raw=src['sha'],close_projection=projection_sha,technical=sha(raw(tech)))
    (out/'cases.v4.jsonl').write_bytes(b''.join(raw(row) for row in cases))
    compare=rates(top,main,alt)
    compare['previous_card_close_to_close']=returns(home,source,w)
    compare['receiver_case_dedupe']='case_id'
    if (home/w.stamp/'watch_1430/theme.json').is_file():
        compare['sector_snapshot_1430']=load(home/w.stamp/'watch_1430/theme.json')
    previous_close=radar.snapshot(w.previous,True,pins)
    daybars=close_bars(w,pins)
    trail=[]
    dates=[d for d in radar.sessions() if w.previous-timedelta(days=37)<=d<=w.previous][-19:]
    for d in dates if daybars else []:
        try:trail.append(radar.snapshot(d,False,pins))
        except (OSError,ValueError):trail.append({})
    sectors={}
    for code in sorted(set(k for group in INTEREST.values() for k in group)):
        code_hk='HK.'+code
        if code_hk not in closed or code_hk not in previous_close:continue
        row=closed[code_hk]; prev=previous_close[code_hk]; bar=daybars.get(code_hk,{})
        if prev['close']<=0 or (bar and bar['close']!=row['close']):continue
        volumes=[x.get(code_hk,{}).get('volume') for x in trail]
        vol=bar.get('volume')
        s1=None
        if vol and len(volumes)==19 and all(x and x>0 for x in volumes):
            s1=bool(row['close']<bar['open'] and vol>=3.5*sum(volumes[-5:])/5 and vol>=max(volumes))
        sectors[code]=dict(high=bar.get('high'),lasttrade=row['close'],amount=row['amount'],s1_at_close=s1,
                   changepercent=100*(row['close']/prev['close']-1),ticktime=row.get('source_update_time') or row.get('update_time'))
    compare['sector_close']=theme(sectors)
    compare['sector_close']['price_pins']=pins
    compare['sector_close']['daily_bars']='AVAILABLE' if daybars else 'MISSING_HIGH_AND_S1_UNKNOWN'
    dump(out/'comparison.json',compare)
    dump(out/'publication.json',dict(trade_date=str(w.target),main=bool(main),shadow=bool(alt),cases=len(cases)))
    return cases,compare

def run(home,source,slot):
    clock=now(); s=clock.strftime('%H%M')
    w=window(clock.date())
    if not w or w.target.year!=2026:return
    windows={'1130':('1130','1139'),'1430':('1430','1439')}
    if slot=='1615':
        if not in_close_slot(clock):return
        # Wait only for the scheduled R06 atomic handoff. Never request a second snapshot.
        import time
        owner=source/w.stamp
        deadline=clock.replace(hour=16,minute=35,second=0,microsecond=0)
        while not any((owner/x).is_dir() for x in ('1615','.1615-failed')):
            remaining=(deadline-now()).total_seconds()
            if remaining<=0:break
            time.sleep(min(5,remaining))
    elif not windows[slot][0]<=s<=windows[slot][1]:return
    day=home/w.stamp
    day.mkdir(exist_ok=True)
    kind='close' if slot=='1615' else 'watch_'+slot
    if (day/kind).exists() or (day/('.'+kind+'-failed')).exists():
        raise FileExistsError('immutable slot already recorded')
    stage=day/('.'+kind+'-staging')
    stage.mkdir()
    try:
        main, alt = original(source,w.stamp), shadow(home,w.stamp)
        if slot=='1615':
            rows,cmp=finish(home,source,w,stage,main,alt)
        else:
            watch=codes(main)|codes(alt)|set(INTEREST['AUTO'])|set(INTEREST['JEWELRY'])
            journal.snapshot(w,slot,stage,watch)
            snap=load(stage/'intraday.json')
            dump(stage/'theme.json',theme(snap['watch']))
        recorded=now().isoformat()
        tradeday=str(w.target)
        if slot=='1615':
            export=home/'export_v2'
            publish(export,'mistakes',tradeday,dict(rows=v4_rows(rows),evidence_status='COMPLETE' if main else 'PARTIAL'),recorded)
            publish(export,'postmarket',tradeday,dict(rows=v4_rows(rows),comparison=cmp),recorded)
            if main or alt:
                profiles=[dict(**r,trade_date=tradeday,card=label,chart_ref=None)
                          for c,label in ((main,'MAIN'),(alt,'SHADOW_V2_2')) if c for r in c['watch']]
                publish(export,'premarket',tradeday,dict(rows=profiles,main=main,shadow=alt),recorded)
        dump(stage/'result.json',dict(status='COMPLETE',slot=slot,at=recorded))
        stage.rename(day/kind)
    except Exception as error:
        dump(stage/'result.json',dict(status='FAILED',error=str(error)[:160]))
        stage.rename(day/('.'+kind+'-failed'))
        raise
    print(str(w.target),slot,len(codes(main)),len(codes(alt)))
if __name__=='__main__':
    run(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
