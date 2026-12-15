"""V5-212 natural slots. Research backfills have no entry through this scheduler."""
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from .drive import BASE, POLICY, TZ, now, require, save, Fault
from .w7_channel import Channel, publish

START_DATE=date(2026,12,16)
OWNER='MAC_PRIMARY'
MODE='NATURAL_RESEARCH_ONLY'


def slot_at(n):
    if n.date()<START_DATE or n.weekday()>=5:
        return 'OFF'
    hm=n.hour*100+n.minute
    if hm in (800,815,820,824,827,828):
        return str(hm).zfill(4)
    if 825<=hm<829:
        return '0825'
    if 829<=hm<833:
        return '0829'
    if 824<=hm<=843:
        return 'FAIL_CLOSED'
    return 'OFF'


EARLY=('0800','0815','0820','0824','0827','0828')


def owned_slot(n,owner):
    from . import night
    if owner=='am':
        ns=night.slot_at(n)
        if ns:
            return ns
    if n.date()<START_DATE or n.weekday()>=5 or n.hour!=8:
        return None
    slot=f'{n.hour:02d}{n.minute:02d}'
    if owner=='pm' and slot in EARLY:
        return slot
    if owner=='am' and slot in ('0825','0829'):
        return slot
    return None


def stem(day,slot):
    return f'MAC_PRIMARY_TOP200_{day:%Y%m%d}_{slot}'


def fresh(channel,day,codes,target):
    key=stem(day,'0825')
    try:
        receipt,_=channel.input(key+'.receipt.json',day)
        fields=dict(**POLICY,trade_date=str(day),producer=OWNER,slot='0825',mode=MODE,
                    count=len(codes),status='PASS',target_sha256=target['sha256'])
        if (receipt.get('schema')!='mac.top200.morning.atomic_receipt.v2'
                or any(receipt.get(k)!=v for k,v in fields.items())):
            return False
        stamp=datetime.fromisoformat(receipt['generated_at']).astimezone(TZ)
        if stamp.date()!=day or slot_at(stamp)!='0825' or stamp>now():
            return False
        data,ref=channel.input(key+'.json',day)
        return (receipt['files']==[ref] and data['target_id']==target['file_id']
                and all(data.get(k)==v for k,v in fields.items())
                and [x['code'] for x in data['rows']]==codes
                and all(x['gaps']==[] and x['em_rows_checked']>0 for x in data['rows']))
    except (OSError,ValueError,TypeError,KeyError,AttributeError,Fault,subprocess.TimeoutExpired):
        return False


def outcome(folder,status,**fields):
    event=dict(**POLICY,status=status,at=now().isoformat(),**fields)
    save(folder/(status+'_'+now().strftime('%H%M%S%f')+'.receipt.json'),event)
    if status=='FAIL_CLOSED':
        print('FAIL_CLOSED',fields.get('reason','unknown'),file=sys.stderr,flush=True)
        return 1
    return 2 if status=='PARTIAL' else 0


def execute(folder,day,slot):
    from .notices import collect
    channel=Channel()
    codes,target=channel.targets(day)
    if slot=='0829' and fresh(channel,day,codes,target):
        return outcome(folder,'SKIP_ALREADY_FRESH',slot=slot,trade_date=str(day),
                       target_sha256=target['sha256'],transport=channel.via)
    result=collect(day,codes)
    complete=(result['status']=='PASS' and result['count']==len(codes)
              and [r['code'] for r in result['rows']]==codes
              and all(not r['gaps'] and r.get('em_rows_checked',0)>0 for r in result['rows']))
    if not complete:
        result.update(source_status=result['status'],status='FAIL_CLOSED',
                      reason='INCOMPLETE_COVERAGE')
    require(now().date()==day and slot_at(now())==slot,'MISSED_CUTOFF')
    result.update(trade_date=str(day),producer=OWNER,slot=slot,mode=MODE,
                  target_sha256=target['sha256'],target_id=target['file_id'])
    if not complete:
        # Keep partial evidence separate from the consumable morning pair.
        save(folder/'partial_evidence.json',{**POLICY,**result})
        return outcome(folder,'FAIL_CLOSED',slot=slot,trade_date=str(day),
                       reason='INCOMPLETE_COVERAGE',target_sha256=target['sha256'])
    ack=publish(channel,folder,stem(day,slot),result)
    return outcome(folder,result['status'],slot=slot,trade_date=str(day),ack=ack)


def announcement_slot(folder,day,slot):
    from .ann_research import collect
    from . import preopen
    from datetime import datetime
    observed=now()
    v,_,_=preopen.locations()
    prior=preopen.invoke(v,dict(op='calendar',day=day.strftime('%Y%m%d')))['prior']
    require(prior, 'PRIOR_SESSION_UNKNOWN')
    prior=datetime.strptime(prior,'%Y%m%d').date()
    cache,refs=None,[]
    if slot=='0800':
        from . import night
        snapshots,refs=night.verified(day,prior,observed,local_date=day-timedelta(days=1))
        if snapshots:
            cache=snapshots
    result=collect(day,prior,observed,night_cache=cache,em_budget=8,cn_budget=13)
    result['night_cache_refs']=refs
    require(now().date()==day and slot_at(now())==slot,'MISSED_CUTOFF')
    original=save(folder/'ann_research.json',{**POLICY,**result,'slot':slot})
    status={'OBSERVED':'PASS','CACHED':'CACHED'}.get(result['status'])
    if not status:
        return outcome(folder,'FAIL_CLOSED',slot=slot,reason='INCOMPLETE_ANN_RESEARCH')
    from .w7_channel import publish_research
    ack=publish_research(folder,day,slot,'ANN',{**result,'status':status},original)
    return outcome(folder,status,slot=slot,trade_date=str(day),count=len(result['rows']),
                   cninfo_mode=result['cninfo_mode'],night_cache_refs=refs,ack=ack,
                   coverage=('CNINFO_NIGHT_ONLY' if cache else
                             'FRESH_AS_OBSERVED' if result['status']=='OBSERVED' else 'PARTIAL'))


def optional_side(folder,slot,stage,fn):
    try:
        return fn()
    except Exception as exc:
        code=type(exc).__name__
        if not code.isidentifier() or len(code)>64:
            code='UNCLASSIFIED'
        try:
            save(folder/f'jygs_{slot}_{stage}.failure.json',
                 dict(**POLICY,status='SIDE_FAILED',stage=stage,error=code,at=now().isoformat()))
        except Exception:
            pass  # Evidence failure must not alter the primary result.
        return None


def prepare_slot(folder,day,slot):
    if slot in ('0815','0824'):
        def launch_side():
            from .jygs_ann import morning_sidecar
            morning_sidecar(day.strftime('%Y%m%d'),slot)
        optional_side(folder,slot,'late',launch_side)
    from . import preopen
    from .notices import reason
    master,packet,errors=None,None,[]
    try:
        master=preopen.prepare(day,publish=True)
    except Exception as e:
        errors.append('MASTER:' + reason(e))
    try:
        v,_,shared=preopen.locations()
        packet=preopen.invoke(v,dict(op='news',store=str(shared),day=day.strftime('%Y%m%d'),
            master_run_id=master.get('master_run_id') if master else None,
            signal=master.get('signal') if master else None))
        errors.extend(packet['errors'])
    except Exception as e:
        errors.append('NEWS:' + reason(e))
    require(now().date()==day and slot_at(now())==slot,'MISSED_CUTOFF')
    payload=packet['payload'] if packet else None
    obj=dict(**POLICY,trade_date=str(day),slot=slot,observed_at=now().isoformat(),
             master=master,news=payload,errors=errors)
    original=save(folder/'morning_research.json',obj)
    if slot in ('0815','0824'):
        def save_side():
            from .jygs_ann import morning_evidence
            morning_evidence(day.strftime('%Y%m%d'),slot,(payload or {}).get('articles',[]))
        optional_side(folder,slot,'morning',save_side)
    if errors:
        return outcome(folder,'FAIL_CLOSED',slot=slot,reason='INCOMPLETE_MORNING_RESEARCH',errors=errors)
    from .w7_channel import publish_research
    ack=publish_research(folder,day,slot,'MORNING',{**obj,'status':'PASS'},original)
    return outcome(folder,'PASS',slot=slot,trade_date=str(day),ack=ack,
                   article_count=payload['article_count'] if payload else 0,
                   mention_count=payload['mention_count'] if payload else 0,errors=errors)


def supervise(folder,n,slot,owner,started=None):
    if slot in ('0815','0824','0828'):
        from .preopen import managed_projection
        with managed_projection() as (path,fd):
            return supervise_child(folder,n,slot,owner,projection=(path,fd),started=started)
    return supervise_child(folder,n,slot,owner,started=started)


def supervise_child(folder,n,slot,owner,projection=None,started=None):
    start=time.monotonic() if started is None else started
    from . import night
    is_night=slot in night.SLOTS
    early=slot in ('0800','0815','0820','0824','0827','0828')
    stop=(n.replace(second=0,microsecond=0)+timedelta(minutes=1) if is_night else
          n.replace(hour=8,minute=int(slot[-2:])+1,second=0,microsecond=0) if early else
          n.replace(hour=8,minute=29 if slot=='0825' else 33,second=0,microsecond=0))
    budget=44.5 if early else 60 if is_night else 14.8
    if (stop-now()).total_seconds()<.5:
        return outcome(folder,'FAIL_CLOSED',reason='NO_BUDGET',slot=slot)
    env=os.environ.copy()
    if projection:
        from .preopen import PROJECTION_ENV
        env[PROJECTION_ENV]=str(projection[0])
    child=subprocess.Popen([sys.executable,'-B','-m','ops.w7_mac.morning','child',str(n.date()),slot,owner],
                           start_new_session=True,env=env,pass_fds=(projection[1],) if projection else ())
    try:
        while child.poll() is None:
            left=min(budget-(time.monotonic()-start),(stop-now()).total_seconds()-.2)
            if left<=0:
                try:
                    os.killpg(child.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
                return outcome(folder,'FAIL_CLOSED',slot=slot,reason='DEADLINE_CHECK_LOCAL_ACKS')
            time.sleep(min(.04,left))
        if child.returncode not in (0,2):
            if any(folder.glob('FAIL_CLOSED_*.receipt.json')):
                return child.returncode
            return outcome(folder,'FAIL_CLOSED',reason='CHILD_EXIT_'+str(child.returncode),slot=slot)
        return child.returncode
    finally:
        # Only the process group started above belongs to this supervisor.
        if child.poll() is None:
            try:
                os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()


def main(args,owner='am'):
    started=time.monotonic()
    os.umask(0o077)
    n=now()
    slot=owned_slot(n,owner)
    if not slot:
        if not args and n.date()>=START_DATE and n.weekday()<5 and n.hour==8 and 24<=n.minute<=43:
            return outcome(BASE/'primary'/n.strftime('%Y%m%d'),'FAIL_CLOSED',
                           owner=owner,reason='WRONG_OR_LATE_LABEL',observed_at=n.isoformat())
        return 1 if args else 0
    from . import night
    is_night=slot in night.SLOTS
    base=BASE/('night' if is_night else 'primary')/n.strftime('%Y%m%d')
    folder=base/slot
    try:
        if args:
            require(args==['child',str(n.date()),slot,owner] and folder.is_dir(),'CHILD_OUTSIDE_SLOT')
            if is_night:
                status=night.capture(folder,n.date(),slot)
                return 0 if status=='PASS' else 2 if status=='PARTIAL' else 1
            if slot in ('0800','0820','0827'):
                return announcement_slot(folder,n.date(),slot)
            return (prepare_slot(folder,n.date(),slot) if slot in ('0815','0824','0828')
                    else execute(folder,n.date(),slot))
        try:
            folder.mkdir(parents=True,exist_ok=False)
        except FileExistsError:
            return outcome(folder,'SKIP_ALREADY_CLAIMED',slot=slot,owner=owner)
        return supervise(folder,n,slot,owner,started=started)
    except Exception as e:
        return outcome(folder,'FAIL_CLOSED',slot=slot,reason=str(e) if isinstance(e,Fault) else type(e).__name__)


if __name__=='__main__':
    args=sys.argv[1:]
    sys.exit(main(args,owner=args[-1] if len(args)==4 and args[0]=='child' else 'am'))
