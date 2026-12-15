"""Run only the requested HK research slots. Ignores missed slots and never rewrites a seal."""
import os,sys,json,subprocess,hashlib
from datetime import datetime,timedelta,date
from pathlib import Path
from funnel import load,dump,now,sha,screen,window,v5,ROOT,radar,HK
from hkc_stage import stage
import card,journal
if not __debug__:raise RuntimeError('checks required')
SLOTS={'0820':(820,825),'0842':(839,859),'1130':(1130,1140),'1430':(1430,1440),'1615':(1615,1629)}
PINS={'hk057_live_job.py':'815e7a43a8cbc8066c12fb43be1d1078d585a70e7bad7bc44b92f7a76ad05919',
      'hk057_official_evidence.py':'dbc485c667161895ae0985598662db1c98384ecb3147daa386b42199e5a84701',
      'hk_premarket_independent_merger.py':'b7ab9dda0a3c44ab64eb817389323f68d3dc9e1465450e1c40f085131f4020fe'}
def witness(w):
    u=radar.APP/'state/_live_premarket_2026'/w.stamp
    job=load(u/'job_receipt.json')
    assert job['trade_date']==str(w.target) and job['prior_session']==str(w.previous)
    assert job['source_code_sha256']==PINS and all(sha((radar.APP/'app'/k).read_bytes())==v for k,v in PINS.items())
    assert job['status'] in {'COMPLETE','EVIDENCED_EMPTY_WATCHLIST'} and job['rc']==0 and job['attempt_number']==1
    assert job['launchd_parent_pid_1'] and job['trigger_context']=='scheduled_run' and not any(job[k] for k in
            ('dry_run','isolated_preflight','recovery_only','production_allowed','orders_sent','FIT','buy_gate_updated'))
    assert job['RESEARCH_ONLY'] and job['WATCH_ONLY'] and job['NO_GO']
    started=datetime.fromisoformat(job['actual_process_observed_hkt'])
    assert w.deadline<=started<w.deadline+timedelta(minutes=1)
    inv=job['invocation_id']
    import re
    assert re.fullmatch('[0-9a-f]{32}',inv)
    audit=load(u/'invocations'/(inv+'.json'))
    assert job==audit
    assert all(job[k]==audit[k] for k in ('trade_date','invocation_id','upstreams','attempt_number','rc','status','actual_process_observed_hkt'))
    p=u/'inputs/commit.json';commit=load(p);key=sha(p.read_bytes())
    assert job['frozen_snapshot_sha256']['inputs']==key and commit['files']==job['upstreams']
    assert commit['trade_date']==str(w.target) and datetime.fromisoformat(commit['cutoff'])==w.deadline
    expected={'HK_SWEEP_'+w.stamp+'.csv','LINE_HK_CATALYST_PREMARKET_'+w.stamp+'.csv',
              'LINE_HK_PREMARKET_'+w.stamp+'.csv','V5_HK_CATALYST_'+w.stamp+'_SHA256_RECEIPT.json'}
    assert set(commit['files'])==expected
    for name,x in commit['files'].items():
        entry=p.parent/name
        assert not entry.is_symlink() and x['source'] not in ('MISSING_AT_0839','LATE_AT_CUTOFF','UNVERIFIED')
        raw=entry.read_bytes()
        assert len(raw)==x['bytes'] and sha(raw)==x['sha256']
    import hk057_live_job as live
    paths=[u/'outputs'/name for name in live.output_name_mapping(w.target).values()]
    assert job.get('delivery_mode')=='HKC_LOCAL' and live.valid_success_receipt(job,w.target,paths)
    assert all(x['source']=='HKC_LOCAL_PAIR' for n,x in commit['files'].items() if not n.startswith('LINE_HK_PREMARKET_'))
    return dict(commit=key,job=sha((u/'job_receipt.json').read_bytes()),invocation_id=inv,status=job['status'])
def bindings(folder):
    return {k:sha((folder/k).read_bytes()) for k in
        ('universe.json','technical.json','titles.json','staged.json','facts.json','ipo.json','card.json')}

def validate(day):
    seal=load(day/'0820/seal.json')
    assert seal['source']==sha((day.parent/'freeze.json').read_bytes())
    assert seal['bindings']==bindings(day/'0820') and seal['bindings']['card.json']==seal['sha']
    assert seal['sha']==load(day/'0820/result.json')['sha']
    return seal

def accepted(day):
    payload=load(day/'0842/accepted.json')
    assert all(payload.get(k)==v for k,v in validate(day).items())
    assert load(day/'0842/result.json')['status']=='SEALED_RESEARCH_ONLY'
    frozen=day/'0820/card.json'
    assert payload['sha']==sha(frozen.read_bytes())
    return load(frozen)
def files():
    folders=['flow6','radar4','common','notice','ops']
    pins={str(p.relative_to(ROOT)):sha(p.read_bytes()) for folder in folders for p in sorted((ROOT/folder).glob('*.py'))}
    for module in ('v5_freeze_pack_uploader','hk_premarket_independent_merger','hk057_official_evidence'):
        pins['external/'+module+'.py']=sha(Path(sys.modules[module].__file__).read_bytes())
    return pins
def engine_ok(lock):
    # The strategy seal stays immutable. Only these two reviewed bindings migrate.
    changes=load(ROOT/'flow8/engine_pins.json')
    if set(changes)!={'flow6/daily.py','external/hk_premarket_independent_merger.py'}:
        return False
    expected=lock['scripts'].copy()
    for name,pin in changes.items():
        if expected.get(name) not in (pin['before'],pin['after']):return False
        expected[name]=pin['after']
    return files()==expected and all(sha((radar.APP/'app'/k).read_bytes())==h for k,h in PINS.items())

def freeze(home):
    if now()>=datetime(2026,12,15,8,20,tzinfo=HK):raise ValueError('late freeze')
    return dump(home/'freeze.json',dict(timestamp=now().isoformat(),scripts=files(),slots=SLOTS,
           earnings=sha((home/'verified_income.json').read_bytes()),config=sha((home/'config.json').read_bytes()),blind_days=5,market='HK',orders_sent=False,FIT=0))
def inputs_for_day(w,cfg,out):
    deadline=w.cutoff+timedelta(minutes=6)
    if w.target==date(2026,12,15):
        a=Path(cfg['base'])/'eligibility.json'
        assert sha(a.read_bytes())=='1e91cd2d7b54c68233dc1cfb88de0e78669a0fdd7f85da86e279a1edda460867'
        stocks,proof,*_=load(a)
    else:
        # Date-bound official universe. No stale roster substitution.
        raw=v5._sse(deadline)
        pages,diag=v5._szse(w.target,deadline)
        stocks,proof=v5.roster(raw,pages,w.target)
    assert proof['asof_date'] in (str(w.target),str(w.previous))
    dump(out/'universe.json',proof)
    return screen(Path(cfg['base']),w,stocks,proof['asof_date'])
def process(slot,w,cfg,day,out,home):
    if slot=='0820':
        r=inputs_for_day(w,cfg,out)
        dump(out/'technical.json',r)
        root,prior,model=map(Path,[cfg['root'],cfg['prior'],cfg['model']])
        cache=home/'pdf'
        stage(w,r,root,prior,out,cache)
        timeout=int((w.deadline-timedelta(minutes=10)-now()).total_seconds())
        if timeout<=0:raise TimeoutError('missed card freeze')
        cmd=['/usr/bin/sandbox-exec','-p','(version 1)(allow default)(deny network*)',cfg['cpu'],'-B',
              str(ROOT/'flow6/offline_gate.py'),str(out),str(root),str(prior),str(cache),str(model)]
        subprocess.run(cmd,check=True,timeout=timeout)
        ipo=card.ipo_check(w,r['selected'])
        dump(out/'ipo.json',ipo)
        c=card.build(r,load(out/'facts.json'),w.cutoff.isoformat(),'ISOLATED_PENDING_HK057',ipo)
        if now()>=w.deadline-timedelta(minutes=9):raise TimeoutError('card late')
        key=dump(out/'card.json',c)
        dump(out/'seal.json',dict(sha=key,bindings=bindings(out),at=now().isoformat(),source=sha((home/'freeze.json').read_bytes())))
        return dict(status='ISOLATED_PENDING_HK057',count=len(c['watch']),sha=key)
    if slot=='0842':
        evidence=witness(w)
        seal=validate(day)
        assert seal['sha']==sha((day/'0820/card.json').read_bytes()) and seal['source']==sha((home/'freeze.json').read_bytes())
        assert w.cutoff<=datetime.fromisoformat(seal['at'])<w.deadline-timedelta(minutes=9)
        frozen=load(day/'0820/card.json')
        assert frozen['day']==str(w.target)
        # T-1 membership remains explicitly isolated. Never inject it into the natural batch.
        dump(out/'card.json',dict(**frozen,verified=True,hk057=evidence,seal=seal['sha']))
        dump(out/'accepted.json',dict(**seal,witness=evidence,verified_at=now().isoformat(),research_only=True))
        return dict(status='SEALED_RESEARCH_ONLY',count=len(frozen['watch']))
    has=(day/'0842/accepted.json').is_file()
    c=accepted(day) if has else dict(watch=[])
    top=journal.snapshot(w,slot,out,{r['code'][3:] for r in c['watch']})
    if slot=='1615':
        if not has:raise ValueError('invalid morning card, observations isolated')
        if not (day/'0820/technical.json').is_file():raise ValueError('no frozen D-1 screen')
        r=load(day/'0820/technical.json')
        titles=load(day/'0820/titles.json')
        facts=load(day/'0820/facts.json')
        summary=journal.report(w,top,r,c,titles,facts,out,policy(load(home/'freeze.json'),now()))
        if has:dump(out/'ledger.json',summary)
    if not has:raise ValueError('no verified morning card, observations only')
    if slot!='1615' and load(out/'intraday.json')['missing']:raise ValueError('partial intraday coverage')
    return dict(status='COMPLETE',watch_count=len(c['watch']),top20=len(top))
def policy(lock,clock):
    stamp=datetime.fromisoformat(lock['timestamp'])
    if not (stamp<datetime(2026,12,15,8,20,tzinfo=HK) and stamp<=clock and lock['blind_days']==5
        and lock['market']=='HK' and lock['orders_sent'] is False and lock['FIT']==0
        and lock['slots']=={k:list(v) for k,v in SLOTS.items()}):raise ValueError('invalid research lock')
    dates=[d for d in radar.sessions() if date(2026,12,15)<=d<=date(2026,12,31) and window(d)]
    if clock.date()<dates[0]:raise ValueError('pre-start')
    return 'BLIND' if clock.date() in dates[:5] else 'MONITOR_ONLY'

def main(home,slot,expected):
    clock=now();w=window(clock.date());lo,hi=SLOTS[slot]
    if not w or not lo<=int(clock.strftime('%H%M'))<=hi:
        print(json.dumps(dict(status='NOOP_OUTSIDE_WINDOW',at=clock.isoformat())));return
    pin=home/'freeze.json'
    if sha(pin.read_bytes())!=expected:raise ValueError('freeze mismatch')
    lock=load(pin)
    mode=policy(lock,clock)
    if sha((home/'verified_income.json').read_bytes())!=lock['earnings']:raise ValueError('earnings seal')
    if not engine_ok(lock) or sha((home/'config.json').read_bytes())!=lock['config']:raise ValueError('changed code/config')
    cfg=load(home/'config.json')
    day=home/w.stamp;out=day/slot
    day.mkdir(exist_ok=True)
    if (day/('.'+slot+'-failed')).exists():raise RuntimeError('previous failure held for review')
    if out.exists():
        state=load(out/'result.json')
        if state['status']=='FAILED':raise ValueError('retained failure')
        print(json.dumps(dict(status='NOOP_ALREADY_RECORDED',prior=state['status'])));return
    final=out
    out=day/('.'+slot+'-staging')
    out.mkdir()
    try:
        state=process(slot,w,cfg,day,out,home)
    except Exception as exc:
        dump(out/'result.json',dict(status='FAILED',at=now().isoformat(),type=type(exc).__name__,reason=str(exc)[:160]))
        out.rename(day/('.'+slot+'-failed'))
        raise
    dump(out/'result.json',dict(**state,at=now().isoformat(),phase=mode))
    out.rename(final)
    print(json.dumps(state))
if __name__=='__main__':main(Path(sys.argv[1]),sys.argv[2],sys.argv[3])
