"""Night observations are independent local evidence for the next trading session."""
from datetime import date, datetime, time, timedelta
import json

from .drive import BASE, POLICY, TZ, digest, now, require, save, Fault
from .notices import reason

START = date(2026,12,15)
SCHEMA = 'w7.announcement.night.receipt.v1'
SLOTS = ('2130','2330')


def slot_at(instant):
    if instant.date() < START:
        return None
    return {2130:'2130',2330:'2330'}.get(instant.hour*100+instant.minute)


def context(local_date):
    """Resolve both dates using the existing calendar. Unknown years fail closed."""
    from . import preopen
    v,_,_=preopen.locations()
    result=preopen.invoke(v,dict(op='next_calendar',day=local_date.strftime('%Y%m%d')))
    target,prior=date.fromisoformat(result['target']),date.fromisoformat(result['prior'])
    require(prior<=local_date<target,'NIGHT_CALENDAR_BINDING')
    return target,prior


def capture(folder, local_date, slot, clock=now):
    from .ann_research import collect
    start=clock()
    require(start.date()==local_date and slot_at(start)==slot,'NIGHT_OUTSIDE_SLOT')
    target=prior=None
    try:
        target,prior=context(local_date)
        payload=collect(target,prior,start,clock=clock)
        status='PASS' if payload['status']=='OBSERVED' else 'PARTIAL'
        error=None
    except Exception as exc:
        payload={}
        status,error='FAILED',reason(exc)
    end=clock()
    require(end.date()==local_date and slot_at(end)==slot,'NIGHT_MISSED_CUTOFF')
    obj=dict(**POLICY,schema='w7.announcement.night.v1',status=status,slot=slot,
             calendar_date=str(local_date),trade_date=str(target) if target else None,
             prior_trade_date=str(prior) if prior else None,
             window_start=datetime.combine(prior,time(15),TZ).isoformat() if prior else None,
             observed_at=start.isoformat(),completed_at=end.isoformat(),error=error,collection=payload)
    path=save(folder/'ann_research.json',obj)
    raw=path.read_bytes()
    save(folder/'ann_research.receipt.json',dict(**POLICY,schema=SCHEMA,status=status,slot=slot,
        calendar_date=str(local_date),trade_date=obj['trade_date'],prior_trade_date=obj['prior_trade_date'],
        window_start=obj['window_start'],observed_at=obj['observed_at'],completed_at=obj['completed_at'],
        bytes=len(raw),sha256=digest(raw),error=error))
    return status


def verified(target, prior, instant, *, base=BASE, include_partial=False, local_date=None):
    """Read only exact window paths; incomplete evidence can supply positives only."""
    require(prior<target and (target-prior).days<=15,'NIGHT_WINDOW')
    snapshots,refs=[],[]
    for offset in range((target-prior).days):
        local=prior+timedelta(days=offset)
        if local_date is not None and local != local_date:
            continue
        for slot in SLOTS:
            folder=base/'night'/local.strftime('%Y%m%d')/slot
            try:
                p=folder/'ann_research.json'
                q=folder/'ann_research.receipt.json'
                if p.is_symlink() or q.is_symlink() or not p.is_file() or not q.is_file():
                    continue
                require(0<p.stat().st_size<=9_000_000 and 0<q.stat().st_size<=100_000,'NIGHT_SIZE')
                raw=p.read_bytes()
                obj,receipt=json.loads(raw),json.loads(q.read_bytes())
                start=datetime.fromisoformat(obj['observed_at'])
                end=datetime.fromisoformat(obj['completed_at'])
                window=datetime.combine(prior,time(15),TZ).isoformat()
                require(start.tzinfo is not None and end.tzinfo is not None and
                        start.astimezone(TZ).date()==local and slot_at(start.astimezone(TZ))==slot and
                        start<=end<=instant and slot_at(end.astimezone(TZ))==slot,'NIGHT_CLOCK')
                expected=dict(calendar_date=str(local),trade_date=str(target),
                    prior_trade_date=str(prior),window_start=window,slot=slot,
                    observed_at=obj['observed_at'],completed_at=obj['completed_at'],status=obj['status'])
                require(obj['schema']=='w7.announcement.night.v1' and receipt['schema']==SCHEMA
                    and all(obj.get(k)==v and receipt.get(k)==v for k,v in expected.items())
                    and all(obj.get(k)==v and receipt.get(k)==v for k,v in POLICY.items())
                    and receipt['bytes']==len(raw) and receipt['sha256']==digest(raw),'NIGHT_BINDING')
                data=obj['collection']
                require(data.get('trade_date')==str(target) and data.get('prior_trade_date')==str(prior)
                        and data.get('cninfo_mode')=='FRESH','NIGHT_COLLECTION')
                require(isinstance(data.get('rows'),list) and all(
                    isinstance(r,dict) and isinstance(r.get('codes'),list) and
                    all(isinstance(r.get(k),str) for k in
                        ('article_id','title','source_url','notice_date','observed_at')) and
                    isinstance(r.get('cninfo_matches'),list) for r in data['rows']), 'NIGHT_ROWS')
                complete=(obj['status']=='PASS' and data.get('status')=='OBSERVED' and
                    data.get('eastmoney',{}).get('complete') is True and
                    data.get('eastmoney',{}).get('total',0)>0 and data.get('cninfo_count',0)>0
                    and not data.get('eastmoney_error') and not data.get('cninfo_error') and bool(data.get('rows')))
                if not complete and not (include_partial and obj['status']=='PARTIAL' and data.get('rows')):
                    continue
                snapshots.append(data)
                refs.append(dict(calendar_date=str(local),slot=slot,sha256=digest(raw),bytes=len(raw),
                                 observed_at=obj['observed_at'],completed_at=obj['completed_at'],
                                 complete=complete))
            except (OSError,ValueError,KeyError,TypeError,AttributeError,Fault):
                continue
    return snapshots,refs
