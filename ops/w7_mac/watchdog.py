"""08:30 research watchdog. Importing this module has no operational side effects."""
from datetime import datetime, time, timedelta
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import time as monotime

from .drive import BASE, POLICY, TZ, W7, Fault, digest, now, require, save

LABEL='com.top200.w7.v5.watchdog.0830'


def config(release, python):
    require(re.fullmatch('[a-f0-9]{12}',release),'BAD_RELEASE')
    exe=Path(python).relative_to(Path.home()).as_posix()
    runtime=(BASE/'releases'/release).relative_to(Path.home()).as_posix()
    require(re.fullmatch(r'[\w /.\-]+',exe) and '..' not in exe.split('/'),'BAD_PYTHON')
    cmd=f'cd "$HOME/{runtime}" && exec "$HOME/{exe}" -B -m ops.w7_mac.watchdog'
    return dict(Label=LABEL,ProgramArguments=['/bin/sh','-c',cmd],
                EnvironmentVariables=dict(TZ='Asia/Shanghai',PYTHONDONTWRITEBYTECODE='1'),
                StartCalendarInterval=[dict(Weekday=w,Hour=8,Minute=30) for w in range(1,6)],
                RunAtLoad=False,KeepAlive=False,ProcessType='Background')


def gate(n):
    return n.date()>=__import__('datetime').date(2026,12,16) and n.weekday()<5 and n.hour==8 and n.minute==30 and n.second<=30


def deadline(n):
    return min(n+timedelta(seconds=90),n.replace(hour=8,minute=32,second=0,microsecond=0))


def read(path):
    path.stat()  # Preserve FileNotFoundError for missing evidence.
    require(not path.is_symlink() and path.is_file() and 0<path.stat().st_size<=9_000_000,'BAD_LOCAL')
    raw=path.read_bytes()
    return json.loads(raw),raw


def ref_ok(ref,name,raw):
    from .w7_channel import ID
    return (isinstance(ref,dict) and bool(ID.fullmatch(ref.get('file_id',''))) and
            ref.get('file_name')==name and ref.get('parent')==W7 and
            ref.get('bytes')==len(raw) and ref.get('sha256')==digest(raw))


def policy_ok(obj):
    return isinstance(obj,dict) and all(obj.get(k)==v for k,v in POLICY.items())


def natural(body,receipt,raw,day,slot,codes,target,instant):
    from . import morning
    name=morning.stem(day,slot)+'.json'
    if not policy_ok(body) or not policy_ok(receipt):
        return False
    try:
        stamp=datetime.fromisoformat(receipt['generated_at']).astimezone(TZ)
        observed=datetime.fromisoformat(body['observed_until']).astimezone(TZ)
        minute=int(slot[-2:])
        start=datetime.combine(day,time(8,minute),TZ)
        end=start+timedelta(minutes=1)
        return (slot in ('0825','0829') and receipt['schema']=='mac.top200.morning.atomic_receipt.v2'
            and receipt['files'] and len(receipt['files'])==1 and ref_ok(receipt['files'][0],name,raw)
            and all(obj.get(k)==v for obj in (body,receipt) for k,v in
                dict(trade_date=str(day),producer='MAC_PRIMARY',slot=slot,status='PASS',
                     mode='NATURAL_RESEARCH_ONLY',count=len(codes),target_sha256=target['sha256']).items())
            and body['target_id']==target['file_id'] and start<=observed<=stamp<end and stamp<=instant
            and (stamp-observed).total_seconds()<=15
            and [r['code'] for r in body['rows']]==codes
            and all(r['gaps']==[] and r['em_rows_checked']>0 for r in body['rows']))
    except (KeyError,ValueError,TypeError,AttributeError):
        return False


def research(original,summary,receipt,raw_original,raw_summary,day,slot,kind,instant):
    try:
        from .w7_channel import research_summary
        stamp=datetime.fromisoformat(receipt['generated_at']).astimezone(TZ)
        observed=datetime.fromisoformat(original['observed_at']).astimezone(TZ)
        start=datetime.combine(day,time(8,int(slot[-2:])),TZ)
        end=start+timedelta(minutes=1)
        completed=(datetime.fromisoformat(original['completed_at']).astimezone(TZ)
                   if kind=='ANN' else observed)
        if not start<=observed<=completed<=stamp<end or (stamp-observed).total_seconds()>45:
            return False
        expected=dict(trade_date=str(day),slot=slot,kind=kind,status='PASS',
                      original_sha256=digest(raw_original),original_bytes=len(raw_original))
        name=f'MAC_RESEARCH_{kind}_{day:%Y%m%d}_{slot}.json'
        return (all(policy_ok(o) for o in (original,summary,receipt))
            and summary.get('evidence')==research_summary(kind,original)
            and summary['schema']=='w7.research.summary.v1'
            and receipt['schema']=='w7.research.atomic_receipt.v1'
            and all(o.get(k)==v for o in (summary,receipt) for k,v in expected.items())
            and original['trade_date']==str(day) and original['slot']==slot
            and len(receipt['files'])==1 and ref_ok(receipt['files'][0],name,raw_summary)
            and stamp.date()==day and stamp<=instant
            and (original.get('status')=='OBSERVED' if kind=='ANN' else
                 not original.get('errors') and bool(original['news']['stock_mentions'])))
    except (KeyError,ValueError,TypeError,AttributeError):
        return False


class Backend:
    """Read and publish to W7. An existing DriveFS item without an ID is pending."""
    def __init__(self):
        from .w7_channel import output_channel
        self.channel=output_channel()
        self.events=[] if self.channel.root else ['INITIAL_GWS_PROTECTED']

    def lookup(self,name,day):
        from . import drive, w7_channel as c
        require(re.fullmatch(r'[A-Za-z0-9_.-]+',name),'BAD_NAME')
        root=self.channel.root
        if root:
            c.validate(root)
            p=root/name
            if p.exists() or p.is_symlink():
                require(not p.is_symlink(),'DRIVEFS_PENDING')
                obj,ref=c.local_input(root,name)
                return obj,p.read_bytes(),ref
            return None  # Validated DriveFS directory is authoritative for a new write.
        q=f"'{W7}' in parents and trashed=false and name = '{name}'"
        page=drive.call('list',dict(q=q,pageSize=100,fields='nextPageToken,incompleteSearch,files(id,name,size,sha256Checksum)'))
        require(not page.get('nextPageToken') and not page.get('incompleteSearch'),'INPUT_AMBIGUOUS')
        items=page['files']
        require(len(items)<=1,'DUPLICATE_NAME')
        if not items:
            return None
        m=items[0]
        argv,env=drive.protected_command('files','get',dict(fileId=m['id'],alt='media'))
        r=subprocess.run(argv,env=env,capture_output=True,timeout=4,check=True,stdin=subprocess.DEVNULL)
        raw=r.stdout
        require(len(raw)==int(m['size']) and digest(raw)==m['sha256Checksum'],'INPUT_SHA')
        return json.loads(raw),raw,dict(file_id=m['id'],file_name=name,bytes=len(raw),sha256=digest(raw),parent=W7)

    def confirm_absent(self,name,day):
        # A natural producer may have used GWS. Check it only for an
        # unacknowledged pre-existing local body, never for a new watchdog name.
        from . import drive
        require(re.fullmatch(r'[A-Za-z0-9_.-]+',name),'BAD_NAME')
        q=f"'{W7}' in parents and trashed=false and name = '{name}'"
        page=drive.call('list',dict(q=q,pageSize=100,fields='nextPageToken,incompleteSearch,files(id,name)'))
        require(not page.get('nextPageToken') and not page.get('incompleteSearch') and not page['files'],
                'DELIVERY_PENDING')

    def fetch(self,name,day):
        result=self.lookup(name,day)
        require(result is not None,'MISSING_TARGETS' if name.startswith('TOP200_DOT_TARGETS_') else 'REMOTE_MISSING')
        return result

    def send(self,path):
        from . import drive, w7_channel as c
        c.require_new_names(self.channel,[path.name],None)
        def switch_before_write(reason):
            c.validate(self.channel.root)
            c.require_new_names(self.channel,[path.name],None)
            self.channel.switch()
            meta=drive.call('get',dict(fileId=W7,fields='id,capabilities(canAddChildren)'))
            require(meta.get('id')==W7 and meta.get('capabilities',{}).get('canAddChildren') is True,
                    'W7_NOT_WRITABLE')
            c.require_new_names(self.channel,[path.name],None)
            self.events.append(reason)
            print(reason,file=sys.stderr,flush=True)
        if self.channel.root:
            c.validate(self.channel.root)
            try:
                running=c.drive_running()
            except (OSError,subprocess.TimeoutExpired):
                running=False
            if not running:
                switch_before_write('DRIVEFS_PREFLIGHT_OFFLINE_TRANSPORT_GWS')
        via=self.channel.via
        try:
            ref=self.channel.send(path,wait=14)
        except Fault as exc:
            if not self.channel.root or str(exc)!='DRIVEFS_STOPPED_BEFORE_WRITE':
                raise
            switch_before_write('DRIVEFS_STOPPED_BEFORE_WRITE_TRANSPORT_GWS')
            via=self.channel.via
            ref=self.channel.send(path,wait=14)
        event=dict(via=via,preflight_fallback=bool(self.events and via=='GWS'))
        try:
            save(path.with_name(path.name+'.transport.json'),event)
        except (OSError,Fault):
            print('TRANSPORT_LOG_WRITE_FAILED',file=sys.stderr,flush=True)
        return ref


def local_ack(path):
    try:
        obj,_=read(path.with_name(path.name+'.ack.json'))
        require(ref_ok(obj,path.name,path.read_bytes()),'ACK_MISMATCH')
        return {k:v for k,v in obj.items() if k!='via'}
    except FileNotFoundError:
        return None


def delivered(path,backend,day):
    ack=local_ack(path)
    if ack:
        return ack
    found=backend.lookup(path.name,day)
    if found:
        require(found[1]==path.read_bytes() and ref_ok(found[2],path.name,found[1]),'REMOTE_MISMATCH')
        return found[2]
    return None


def send_once(path,backend,day):
    ref=delivered(path,backend,day)
    if ref:
        return ref
    attempt=path.with_name(path.name+'.attempt')
    require(not attempt.exists(),'DELIVERY_PENDING')
    # Persist intent before the only write. A timeout never permits a second write.
    with attempt.open('x') as f:
        f.write(digest(path.read_bytes()))
        f.flush()
        os.fsync(f.fileno())
    ref=backend.send(path)
    require(ref_ok(ref,path.name,path.read_bytes()),'ACK_MISMATCH')
    if not path.with_name(path.name+'.ack.json').exists():
        save(path.with_name(path.name+'.ack.json'),ref)
    return ref


def morning_evidence(original):
    news=original.get('news') or {}
    master=original.get('master') or {}
    from urllib.parse import urlparse
    urls=[a.get('url','') for a in news.get('articles',[])]
    source=[u for u in urls if urlparse(u).hostname=='www.jiuyangongshe.com']
    require(source and all(a.get('body_text') for a in news.get('articles',[]))
            and news.get('stock_mentions') and not original.get('errors')
            and master.get('master_run_id') and master.get('count',0)>0,'MORNING_SOURCE_UNVERIFIED')
    return dict(source='JIUYAN_PUBLIC_HTML',article_count=len(urls),jiuyan_article_count=len(source),
                observed_stock_mentions=len(news['stock_mentions']),master_run_id=master['master_run_id'],
                master_count=master['count'],coverage='OBSERVED_PUBLIC_ARTICLES_A_REGISTRY',
                exhaustive_all_a=False)


def publish_recovery(folder,day,kind,data,target,backend):
    stem=f'V5_WATCHDOG_RECOVERY_{day:%Y%m%d}_{kind}'
    path=folder/(stem+'.json')
    receipt=folder/(stem+'.receipt.json')
    if not path.exists():
        save(path,dict(**POLICY,schema='w7.watchdog.recovery.v1',trade_date=str(day),kind=kind,
                       mode='RECOVERY_RESEARCH_ONLY',target=target,data=data,observed_at=now().isoformat()))
    body,raw=read(path)
    require(policy_ok(body) and body['trade_date']==str(day) and body['kind']==kind
            and body['target']==target and body['data']==data,'RECOVERY_CONFLICT')
    body_ref=send_once(path,backend,day)
    expected=dict(**POLICY,schema='w7.watchdog.recovery_receipt.v1',trade_date=str(day),kind=kind,
                  status='PASS',files=[body_ref],target=target)
    if not receipt.exists():
        save(receipt,expected)
    rec,_=read(receipt)
    require(rec==expected,'RECOVERY_RECEIPT_MISMATCH')
    receipt_ref=send_once(receipt,backend,day)
    return dict(source='RECOVERY_DELIVERED',body=body_ref,receipt=receipt_ref)


def repaired_receipt(folder,day,kind,slot,body_ref,target,original_sha,original_bytes,backend):
    # This is a new recovery receipt. It never claims to be the natural slot receipt.
    path=folder/f'V5_WATCHDOG_REPAIR_{day:%Y%m%d}_{kind}_{slot}.receipt.json'
    fields=dict(**POLICY,schema='w7.watchdog.recovered_receipt.v1',trade_date=str(day),
                kind=kind,source_slot=slot,status='PASS',mode='RECOVERY_RESEARCH_ONLY',
                files=[body_ref],target=target,original_sha256=original_sha,original_bytes=original_bytes)
    if not path.exists():
        save(path,dict(**fields,generated_at=now().isoformat()))
    obj,_=read(path)
    require(all(obj.get(k)==v for k,v in fields.items()),'RECOVERY_RECEIPT_MISMATCH')
    rr=send_once(path,backend,day)
    return dict(source='RECOVERED_RECEIPT_DELIVERED',body=body_ref,receipt=rr)


def research_body_ok(original,summary,raw_original,day,slot,kind):
    from .w7_channel import research_summary
    return (policy_ok(summary) and summary.get('schema')=='w7.research.summary.v1'
            and all(summary.get(k)==v for k,v in dict(trade_date=str(day),slot=slot,kind=kind,
                status='PASS',original_sha256=digest(raw_original),original_bytes=len(raw_original)).items())
            and summary.get('evidence')==research_summary(kind,original))


def natural_pair(folder,body_name,receipt_name,backend,day,validate):
    bp,rp=folder/body_name,folder/receipt_name
    if not bp.exists() and not rp.exists():
        return None
    require(bp.exists(),'RECEIPT_WITHOUT_BODY')
    body,raw=read(bp)
    if not rp.exists():
        br=delivered(bp,backend,day)
        if not br:
            backend.confirm_absent(body_name,day)
        return None
    receipt,_=read(rp)
    require(validate(body,receipt,raw),'NATURAL_RECEIPT_INVALID')
    br=delivered(bp,backend,day)
    require(br is not None,'RECEIPT_BODY_DELIVERY_UNKNOWN')
    require(receipt['files']==[br],'RECEIPT_BODY_ID_MISMATCH')
    rr=delivered(rp,backend,day)
    if not rr:
        backend.confirm_absent(receipt_name,day)
        rr=send_once(rp,backend,day)
    return dict(source='NATURAL_DELIVERED',body=br,receipt=rr)


def clean_expired_primary(root,instant):
    audit={}
    for slot,deadline_minute in [('0825',26),('0829',30)]:
        p=root/slot
        if not p.exists():
            continue
        if instant.hour!=8 or instant.minute<deadline_minute:
            audit[slot]='WITHIN_DEADLINE'
            continue
        import stat
        st=p.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid() or any(p.iterdir()):
            audit[slot]='PRESERVED'
            continue
        # Existing morning supervisors do not take a directory flock. Require
        # a successful process inventory with no morning process before rmdir.
        r=subprocess.run(['/bin/ps','-axo','command='],capture_output=True,timeout=2)
        if r.returncode or b'ops.w7_mac.morning' in r.stdout:
            audit[slot]='ACTIVE_OR_UNKNOWN'
            continue
        if p.lstat().st_ino!=st.st_ino:
            audit[slot]='CHANGED'
            continue
        try:
            p.rmdir()
            audit[slot]='EXPIRED_EMPTY_REMOVED'
        except OSError:
            audit[slot]='PRESERVED'
    return audit


def directional_body_ok(body,day,slot,codes,target,instant):
    try:
        stamp=datetime.fromisoformat(body['observed_until']).astimezone(TZ)
        lower=datetime.combine(day,time(8,int(slot[-2:])),TZ)
        upper=datetime.combine(day,time(8,26 if slot=='0825' else 30),TZ)
        return (lower<=stamp<upper and stamp<=instant and body.get('slot')==slot
            and body.get('producer')=='MAC_PRIMARY' and body.get('mode')=='NATURAL_RESEARCH_ONLY'
            and policy_ok(body) and body.get('trade_date')==str(day)
            and body.get('target_id')==target['file_id'] and body.get('target_sha256')==target['sha256']
            and body.get('status')=='PASS' and [r['code'] for r in body['rows']]==codes
            and all(not r['gaps'] and r.get('em_rows_checked',0)>0 for r in body['rows']))
    except (KeyError,ValueError,TypeError,AttributeError):
        return False


def remote_directional(stem,day,backend,validate,body_validate):
    body=backend.lookup(stem+'.json',day)
    receipt=backend.lookup(stem+'.receipt.json',day)
    if not body and not receipt:
        return None
    require(body is not None,'DELIVERY_PENDING')
    obj,raw,br=body
    require(ref_ok(br,stem+'.json',raw),'REMOTE_NATURAL_INVALID')
    if not receipt:
        require(body_validate(obj),'REMOTE_NATURAL_INVALID')
        return dict(source='REMOTE_BODY_ONLY',body=br,sha256=digest(raw),bytes=len(raw))
    rec,rr_raw,rr=receipt
    require(ref_ok(rr,stem+'.receipt.json',rr_raw)
            and validate(obj,rec,raw) and rec['files']==[br],'REMOTE_NATURAL_INVALID')
    return dict(source='REMOTE_NATURAL_DELIVERED',body=br,receipt=rr)


def run_checks(day,instant,base,backend,collect=None):
    from . import morning, drive
    require(instant.date()==day and instant.weekday()<5 and instant.hour==8 and 30<=instant.minute<32,'OUTSIDE_SLOT')
    target_obj,target_raw,target=backend.fetch(f'TOP200_DOT_TARGETS_{day:%Y%m%d}.json',day)
    require(ref_ok(target,f'TOP200_DOT_TARGETS_{day:%Y%m%d}.json',target_raw),'TARGET_REF_INVALID')
    codes=drive.targets(target_obj,str(day))
    root=base/'primary'/day.strftime('%Y%m%d')
    recovery=base/'watchdog'/day.strftime('%Y%m%d')/'0830'
    evidence={'lock_audit':clean_expired_primary(root,instant),'slot_errors':{}}
    bad=set()
    uncertain=False
    def rejected(key,exc):
        nonlocal uncertain
        code=safe_error(exc)
        evidence['slot_errors'][key]=code
        # Only known invalid evidence may be bypassed. Unknown transport,
        # missing IDs and timeouts can represent an in-flight write.
        if key.startswith(('ANN_','MORNING_')) and code=='NATURAL_RECEIPT_INVALID':
            uncertain=True  # A bad receipt may still accompany a delivered body.
        if code not in ('NATURAL_RECEIPT_INVALID','RECEIPT_BODY_ID_MISMATCH',
                        'REMOTE_NATURAL_INVALID','DIRECTIONAL_LOCAL_INVALID',
                        'RESEARCH_LOCAL_INVALID',
                        'ANN_SOURCE_UNVERIFIED','MORNING_SOURCE_UNVERIFIED'):
            uncertain=True
    for slot in ('0825','0829'):
        folder=root/slot
        stem=morning.stem(day,slot)
        validate=lambda b,r,raw: natural(b,r,raw,day,slot,codes,target,instant)
        try:
            pair=natural_pair(folder,stem+'.json',stem+'.receipt.json',backend,day,validate)
            if not pair and not (folder/(stem+'.json')).exists() and not (folder/(stem+'.receipt.json')).exists():
                pair=remote_directional(stem,day,backend,validate,
                    lambda b: directional_body_ok(b,day,slot,codes,target,instant))
            if pair:
                if pair['source']=='REMOTE_BODY_ONLY':
                    pair=repaired_receipt(recovery,day,'DIRECTIONAL',slot,pair['body'],target,
                                          pair['sha256'],pair['bytes'],backend)
                evidence['directional']=pair
                break
        except (Fault,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
            bad.add(slot)
            rejected('DIRECTIONAL_'+slot,exc)
    if 'directional' not in evidence:
        require(not uncertain,'DIRECTIONAL_DELIVERY_UNRESOLVED')
        data=None
        for slot in ('0825','0829'):
            if slot in bad:
                continue
            p=root/slot/(morning.stem(day,slot)+'.json')
            if not p.exists():
                continue
            try:
                body,raw=read(p)
                stamp=datetime.fromisoformat(body['observed_until']).astimezone(TZ)
                lower=datetime.combine(day,time(8,int(slot[-2:])),TZ)
                upper=datetime.combine(day,time(8,26 if slot=='0825' else 30),TZ)
                require(lower<=stamp<upper and stamp<=instant and body.get('slot')==slot
                        and body.get('producer')=='MAC_PRIMARY' and body.get('mode')=='NATURAL_RESEARCH_ONLY'
                        and policy_ok(body) and body.get('trade_date')==str(day)
                        and body.get('target_id')==target['file_id']
                        and body.get('target_sha256')==target['sha256']
                        and body.get('status')=='PASS' and [r['code'] for r in body['rows']]==codes
                        and all(not r['gaps'] and r.get('em_rows_checked',0)>0 for r in body['rows']),
                        'DIRECTIONAL_LOCAL_INVALID')
                ref=delivered(p,backend,day)
                data=dict(source='EXISTING_LOCAL_BODY',original_sha256=digest(raw),original_delivery_ref=ref)
                if not ref:
                    data['body']=body
                break
            except (Fault,OSError,ValueError,KeyError,TypeError) as exc:
                rejected('DIRECTIONAL_LOCAL_'+slot,exc)
        if data is None:
            require(not uncertain,'DIRECTIONAL_DELIVERY_UNRESOLVED')
            if collect is None:
                from .notices import collect
            body=collect(day,codes)
            require(body['status']=='PASS' and body['count']==len(codes) and
                    [r['code'] for r in body['rows']]==codes and
                    all(not r['gaps'] and r.get('em_rows_checked',0)>0 for r in body['rows']),
                    'RECOVERY_INCOMPLETE')
            data=dict(source='RECOVERY_OBSERVED',body=body)
        if data.get('original_delivery_ref'):
            evidence['directional']=repaired_receipt(recovery,day,'DIRECTIONAL',slot,
                data['original_delivery_ref'],target,data['original_sha256'],
                data['original_delivery_ref']['bytes'],backend)
        else:
            evidence['directional']=publish_recovery(recovery,day,'DIRECTIONAL',data,target,backend)
    for kind,slots in [('ANN',('0827','0820','0800')),('MORNING',('0828','0824','0815'))]:
        candidates=[]
        uncertain=False
        for slot in slots:
            folder=root/slot
            stem=f'MAC_RESEARCH_{kind}_{day:%Y%m%d}_{slot}'
            original_path=folder/('ann_research.json' if kind=='ANN' else 'morning_research.json')
            try:
                if not original_path.exists():
                    has_local=(folder/(stem+'.json')).exists() or (folder/(stem+'.receipt.json')).exists()
                    remote_body=backend.lookup(stem+'.json',day)
                    remote_receipt=backend.lookup(stem+'.receipt.json',day)
                    require(not has_local and not remote_body and not remote_receipt,'RESEARCH_ORIGINAL_MISSING')
                    continue
                original,raw=read(original_path)
                stamp=datetime.fromisoformat(original['observed_at']).astimezone(TZ)
                require(stamp.date()==day and stamp<=instant and stamp.hour==8
                        and stamp.minute==int(slot[-2:]) and policy_ok(original)
                        and original.get('trade_date')==str(day) and original.get('slot')==slot,
                        'RESEARCH_LOCAL_INVALID')
                if kind=='MORNING':
                    proof=morning_evidence(original)
                else:
                    completed=datetime.fromisoformat(original['completed_at']).astimezone(TZ)
                    require(stamp<=completed<=instant and completed.date()==day and completed.hour==8
                            and completed.minute==int(slot[-2:]),'RESEARCH_LOCAL_INVALID')
                    require(original.get('status')=='OBSERVED' and original.get('rows'),'ANN_SOURCE_UNVERIFIED')
                    proof=dict(source='EASTMONEY_CNINFO',observed_at=original.get('observed_at'))
                bp,rp=folder/(stem+'.json'),folder/(stem+'.receipt.json')
                local=bp.exists()
                require(local or not bp.with_name(bp.name+'.ack.json').exists(),
                        'RESEARCH_BODY_DELIVERY_UNKNOWN')
                found=None if local else backend.lookup(bp.name,day)
                if local:
                    summary,sraw=read(bp)
                    br=delivered(bp,backend,day)
                elif found:
                    summary,sraw,br=found
                    require(ref_ok(br,bp.name,sraw),'REMOTE_MISMATCH')
                else:
                    summary=sraw=br=None
                if summary is not None:
                    require(research_body_ok(original,summary,raw,day,slot,kind),'NATURAL_RECEIPT_INVALID')
                    local_receipt=rp.exists()
                    remote_receipt=None if local_receipt else backend.lookup(rp.name,day)
                    if br is None:
                        require(local and not local_receipt and not remote_receipt
                                and not bp.with_name(bp.name+'.attempt').exists(),
                                'RESEARCH_BODY_DELIVERY_UNKNOWN')
                        backend.confirm_absent(bp.name,day)
                        br=send_once(bp,backend,day)
                    if local_receipt:
                        rec,_=read(rp)
                        rr=delivered(rp,backend,day)
                    elif remote_receipt:
                        rec,rraw,rr=remote_receipt
                        require(ref_ok(rr,rp.name,rraw),'REMOTE_MISMATCH')
                    else:
                        rec=rr=None
                    if rec is not None:
                        require(research(original,summary,rec,raw,sraw,day,slot,kind,instant)
                                and rec['files']==[br],'NATURAL_RECEIPT_INVALID')
                        if rr:
                            evidence[kind]=dict(source='NATURAL_DELIVERED',body=br,receipt=rr)
                            break
                        backend.confirm_absent(rp.name,day)
                        require(local_receipt,'RESEARCH_RECEIPT_DELIVERY_UNKNOWN')
                        rr=send_once(rp,backend,day)
                        evidence[kind]=dict(source='NATURAL_DELIVERED',body=br,receipt=rr)
                        break
                    evidence[kind]=repaired_receipt(recovery,day,kind,slot,br,target,digest(raw),len(raw),backend)
                    break
                require(not rp.exists() and backend.lookup(rp.name,day) is None,'RECEIPT_WITHOUT_BODY')
                candidates.append((original,raw,proof))
            except (Fault,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
                rejected(kind+'_'+slot,exc)
        if kind in evidence:
            continue
        require(not uncertain,'RESEARCH_DELIVERY_UNRESOLVED')
        require(candidates,'MISSING_LOCAL_'+kind)
        from .w7_channel import research_summary
        original,raw,proof=candidates[0]
        data=dict(summary=research_summary(kind,original),original_sha256=digest(raw),proof=proof)
        evidence[kind]=publish_recovery(recovery,day,kind,data,target,backend)
    evidence['transport_events']=getattr(backend,'events',[])
    return evidence


def safe_error(exc):
    value=str(exc) if isinstance(exc,Fault) else type(exc).__name__
    return value if re.fullmatch('[A-Za-z0-9_]{1,80}',value) else 'UNCLASSIFIED'


def lock_slot(path,instant):
    """Only remove an old, empty, owned directory after acquiring its lock."""
    import fcntl
    path.parent.mkdir(parents=True,exist_ok=True)
    require(path.parent.resolve()==path.parent,'LOCK_PATH')
    audit='NEW'
    try:
        path.mkdir()
    except FileExistsError:
        st=path.lstat()
        import stat
        require(stat.S_ISDIR(st.st_mode) and st.st_uid==os.getuid(),'LOCK_OWNER')
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise Fault('LOCK_ACTIVE')
            require(instant.timestamp()-st.st_mtime>120,'LOCK_RECENT')
            require(not any(path.iterdir()),'LOCK_NONEMPTY')
            require(os.stat(path).st_ino==st.st_ino,'LOCK_CHANGED')
            path.rmdir()
            path.mkdir()
            audit='STALE_EMPTY_REMOVED'
        finally:
            os.close(fd)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd,audit


def bounded(argv,seconds):
    import tempfile
    env=os.environ.copy()
    env['W7_WATCHDOG_PARENT']=str(os.getpid())
    with tempfile.TemporaryFile() as log:
        child=subprocess.Popen([sys.executable,'-B','-m','ops.w7_mac.watchdog',*argv],
             start_new_session=True,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=log)
        end=monotime.monotonic()+max(0,seconds)
        try:
            while child.poll() is None:
                left=end-monotime.monotonic()
                wall=now()
                if left<=0 or str(wall.date())!=argv[1] or wall.hour!=8 or not 30<=wall.minute<32 or (wall.minute==30 and wall.second<30):
                    kill_group(child)
                    error='TIMEOUT'
                    break
                monotime.sleep(min(.05,left))
            else:
                error=None if child.returncode==0 else 'CHILD_FAILED'
            log.seek(0,2)
            log.seek(max(0,log.tell()-2048))
            # Only allow known stage/error tokens from this child's actual log.
            tokens=re.findall(rb'\b(?:MISSING_TARGETS|INPUT_AMBIGUOUS|INPUT_SHA|'
                rb'DRIVEFS_PENDING|DELIVERY_PENDING|GWS_[A-Za-z0-9_]{1,40}|'
                rb'RECOVERY_INCOMPLETE|MORNING_SOURCE_UNVERIFIED|ANN_SOURCE_UNVERIFIED|'
                rb'DIRECTIONAL_LOCAL_INVALID|RECEIPT_BODY_ID_MISMATCH|'
                rb'REMOTE_MISSING|CALENDAR_UNKNOWN|CHILD_FAILED|DRIVEFS_PREFLIGHT_OFFLINE_TRANSPORT_GWS|DRIVEFS_STOPPED_BEFORE_WRITE_TRANSPORT_GWS)\b',log.read())
            return error,[x.decode() for x in tokens[-8:]]
        finally:
            if child.poll() is None:
                kill_group(child)


def kill_group(child):
    try:
        os.killpg(child.pid,signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()


def slot_folder(day,base=BASE):
    return base/'watchdog'/day.strftime('%Y%m%d')/'0830'


def child_allowed(args,n):
    if len(args)!=2 or args[0] not in ('--work','--receipt'):
        return False
    return (os.environ.get('W7_WATCHDOG_PARENT')==str(os.getppid()) and n.weekday()<5
            and n.date()>=__import__('datetime').date(2026,12,16)
            and args[1]==str(n.date()) and n.hour==8
            and (n.minute==31 or n.minute==30 and n.second>=30))


def main(args,clock=now,base=BASE):
    if args:
        if not child_allowed(args,clock()):
            return 1
        day=clock().date()
        folder=slot_folder(day,base)
        if folder.resolve()!=folder or not folder.is_dir():
            return 1
        try:
            if args[0]=='--work':
                from . import preopen
                v,_,_=preopen.locations()
                state=preopen.invoke(v,dict(op='calendar',day=day.strftime('%Y%m%d')))
                require(state.get('prior'),'CALENDAR_UNKNOWN')
                result=run_checks(day,clock(),base,Backend())
                save(folder/'decision.json',dict(**POLICY,status='PASS',evidence=result,at=clock().isoformat()))
            else:
                names=list(folder.glob(f'V5_{day:%Y%m%d}_0830_WATCHDOG_*.receipt.json'))
                require(len(names)==1,'RECEIPT_PATH')
                send_once(names[0],Backend(),day)
            return 0
        except Exception as exc:
            code=safe_error(exc)
            print(code,file=sys.stderr,flush=True)
            if args[0]=='--work' and not (folder/'worker_failure.json').exists():
                save(folder/'worker_failure.json',dict(error=code,at=clock().isoformat()))
            return 1
    n=clock()
    if not gate(n):
        return 0
    trigger=n.replace(second=30,microsecond=0)
    if n<trigger:
        monotime.sleep((trigger-n).total_seconds())
    n=clock()
    if n<trigger or n>=trigger+timedelta(seconds=1) or n.date()!=trigger.date():
        return 0
    stop=deadline(trigger)
    mono_stop=monotime.monotonic()+min(90,max(0,(stop-n).total_seconds()))
    def remaining():
        wall=clock()
        if wall<trigger or wall.date()!=trigger.date():
            return 0
        return max(0,min((stop-wall).total_seconds(),mono_stop-monotime.monotonic()))
    lock=slot_folder(n.date(),base).with_name('0830.lock')
    fd=None
    try:
        fd,audit=lock_slot(lock,n)
        folder=slot_folder(n.date(),base)
        if folder.exists():
            return 1  # Existing artifacts belong to the earlier attempt.
        folder.mkdir(parents=True)
        error,tail=bounded(['--work',str(n.date())],max(0,remaining()-16))
        decision={}
        if not error:
            try:
                decision,_=read(folder/'decision.json')
                require(decision.get('status')=='PASS','BAD_DECISION')
            except (OSError,ValueError,Fault):
                error='MISSING_DECISION'
        if error and (folder/'worker_failure.json').is_file():
            failure,_=read(folder/'worker_failure.json')
            error=failure.get('error',error)
        status='FAIL_CLOSED' if error else 'PASS'
        path=save(folder/f'V5_{n:%Y%m%d}_0830_WATCHDOG_{status}.receipt.json',
            dict(**POLICY,schema='w7.watchdog.receipt.v1',status=status,trade_date=str(n.date()),
                 trigger_at=trigger.isoformat(),at=clock().isoformat(),error=error,log_tail=tail,
                 lock_audit=audit,evidence=decision.get('evidence',{})))
        if remaining()>1:
            failure,_=bounded(['--receipt',str(n.date())],max(0,remaining()-.3))
        else:
            failure='NO_BUDGET'
        if failure:
            save(folder/'delivery_failure.json',dict(**POLICY,status='FAIL_CLOSED',error=failure,
                                                     receipt_sha256=digest(path.read_bytes())))
            return 1
        return 1 if error else 0
    finally:
        if fd is not None:
            os.close(fd)


if __name__=='__main__':
    if len(sys.argv)==4 and sys.argv[1]=='--plist':
        sys.stdout.buffer.write(plistlib.dumps(config(sys.argv[2],sys.argv[3])))
    else:
        sys.exit(main(sys.argv[1:]))
