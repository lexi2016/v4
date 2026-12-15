"""Entry point for the two opt-in W7 LaunchAgents."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from datetime import date, timedelta

from .drive import now, save, preflight, digest, require, Fault, POLICY, BASE


def window(lane,n):
    if n.weekday()>=5:
        return None
    if lane=='am':
        start=n.replace(hour=8,minute=29,second=30,microsecond=0)
        stop=n.replace(hour=8,minute=33,second=0,microsecond=0)
        if start-timedelta(seconds=30)<=n<stop:
            return '082930',start,stop
    if lane=='pm' and n.hour in (16,17) and 30<=n.minute<38:
        start=n.replace(minute=30,second=0,microsecond=0)
        return f'{n.hour}30',start,start+timedelta(minutes=8)
    return None


def merge_pm(obj,prior):
    require(prior['trade_date']==obj['trade_date'] and prior['slot']=='1630' and
            prior['producer']=='MAC_POSTMARKET','BAD_PM_PARENT')
    prev = {r['code']:r for r in prior['rows']}
    order = ['UNKNOWN','EM_BOARD','EM_ANN_5D','CNINFO_5D','EM_FLASH','JYGS_PUBLIC_CHART_OCR','JYGS_ACTION','JYGS_ACTION_AI','JYGS_ACTION_MANUAL']
    for row in obj['rows']:
        old = prev.get(row['code'])
        if not old or old['name']!=row['name']:
            continue
        if order.index(old['driver_source'])>order.index(row['driver_source']):
            for key in ('driver_source','driver_fact','source_url','evidence_type'):
                row[key] = old[key]
            row['evidence_from']='1630'
    from collections import Counter
    obj['coverage']=dict(Counter(r['driver_source'] for r in obj['rows']))


def publish(folder,stem,obj):
    from .w7_channel import post_channel, require_new_names
    # Save the local artifact before checking either external channel.
    payload=save(folder/(stem+'.json'),{**obj,**POLICY})
    channel=post_channel()
    remote=stem+('_1730' if obj['slot']=='1730' else '')
    require_new_names(channel,[remote+'.json',remote+'.receipt.json'],
                      date.fromisoformat(obj['trade_date']))
    ref=channel.send(payload,name=remote+'.json')
    receipt=dict(**POLICY,schema='mac.top200.atomic_receipt.v1',files=[ref],
                 generated_at=now().isoformat(),transport=channel.via,
                 **{k:obj[k] for k in ('trade_date','producer','slot','status','count')})
    return channel.send(save(folder/(stem+'.receipt.json'),receipt),name=remote+'.receipt.json')


def work(lane,slot,day,folder):
    k=day.strftime('%Y%m%d')
    if lane=='am':
        check = preflight(day)
        if check['status']=='NOOP_DOT_OK':
            save(folder/'result.json',{**POLICY,**check,'trade_date':str(day),'at':now().isoformat()})
            return 0
        from .notices import collect
        obj=collect(day,check['codes'])
        obj.update(target_id=check['target_id'],target_sha256=check['target_sha256'],
                   trade_date=str(day),producer='MAC_BACKUP')
        stem='MAC_BACKUP_TOP200_'+k
    else:
        from .movers import collect_post
        obj=collect_post(day)
        stem='MAC_POSTMARKET_MOVERS_DRIVERS_'+k
        evidence={tab:list(rows) for tab,rows in obj['jygs'].get('evidence',{}).items()}
        main=folder.parent/'1630'/(stem+'.json')
        if slot=='1730' and main.is_file():
            raw=main.read_bytes()
            prior=json.loads(raw)
            merge_pm(obj,prior)
            obj['supplements_sha256']=digest(raw)
            for tab,rows in prior.get('jygs',{}).get('evidence',{}).items():
                evidence.setdefault(tab,[]).extend(rows)
        from . import review, preopen
        stocks={r['code']:r for r in obj['rows']}
        def canonical():
            v,_,shared=preopen.locations()
            union=review.union_stocks(stocks,evidence)
            return preopen.invoke(v,dict(op='canonical',store=str(shared),day=k,
                stocks=[dict(code=r['code'],name=r['name']) for r in union.values()]))['mentions']
        obj['review']=review.build(day,stocks,source_evidence=evidence,canonical=canonical)
    obj.update(slot=slot)
    ack=publish(folder,stem,obj)
    save(folder/'result.json',dict(**POLICY,trade_date=str(day),slot=slot,status=obj['status'],
                                    receipt=ack,at=now().isoformat()))
    return 0 if obj['status']=='PASS' else 2


def fail(folder,stage,error):
    obj=dict(**POLICY,status='FAILED',stage=stage,error=error,at=now().isoformat())
    print(json.dumps(obj),file=sys.stderr,flush=True)
    save(folder/'failure.json',obj)
    return 1


def guarded(lane,slot,day,stop,folder):
    start=time.monotonic()
    budget=min(14.8 if lane=='am' else 479, (stop-now()).total_seconds()-.25)
    if budget<=0:
        return fail(folder,'deadline','NO_BUDGET')
    child = subprocess.Popen([sys.executable,'-B','-m','ops.w7_mac.run',lane,'--child',slot],
                             start_new_session=True)
    while child.poll() is None:
        left=min(budget-(time.monotonic()-start),(stop-now()).total_seconds()-.2)
        if left<=0:
            try:
                os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
            return fail(folder,'deadline','HARD_STOP_CHECK_LOCAL_ACKS')
        time.sleep(min(.05,left))
    if child.returncode and not any((folder/f).exists() for f in ['failure.json','result.json']):
        return fail(folder,'child','EXIT_'+str(child.returncode))
    return child.returncode


def main(args):
    os.umask(0o077)
    lane=args[0]
    n=now()
    from . import morning
    if lane=='pm' and (morning.owned_slot(n,'pm') or
            n.weekday()<5 and n.hour==8 and 24<=n.minute<=43):
        return 1 if len(args)>1 else morning.main([],owner='pm')
    require(lane=='pm','WRONG_LABEL')
    slot_info=window(lane,n)
    if not slot_info:
        if len(args)>1:
            return 1
        save(BASE/'skips'/(n.strftime('%Y%m%dT%H%M%S%f')+'_'+lane+'.json'),
             dict(**POLICY,status='NOOP_OFF_WINDOW',at=n.isoformat()))
        return 0
    slot,start,stop=slot_info
    folder=BASE/'archive'/n.strftime('%Y%m%d')/slot
    if len(args)>1:
        require(args[1:]==['--child',slot] and now()>=start and folder.is_dir(),'UNSCHEDULED')
        try:
            return work(lane,slot,n.date(),folder)
        except Exception as e:
            return fail(folder,lane,str(e) if isinstance(e,Fault) else type(e).__name__)
    try:
        folder.mkdir(parents=True,exist_ok=False)
    except FileExistsError:
        save(folder/('skip-'+n.strftime('%H%M%S%f')+'.json'),dict(**POLICY,status='NOOP_ALREADY_CLAIMED'))
        return 0
    if n<start:
        time.sleep((start-n).total_seconds())
    if now()<start or now()>=stop:
        return fail(folder,'schedule','MISSED_SLOT')
    return guarded(lane,slot,n.date(),stop,folder)


if __name__=='__main__':
    sys.exit(main(sys.argv[1:]))
