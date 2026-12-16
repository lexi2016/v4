"""R05H controlled deployment. Scope is fixed. Explicit apply, separate rollback."""
from pathlib import Path as P
import subprocess as sp, json,hashlib,os,stat,sys,plistlib,shutil,re,datetime as dt
H=P.home()/'Desktop/学习/agents调试/_active_runs/TOP200_HUB'
T=H/'03_ISOLATED_STAGING'
L=T/'W8_R05H_LIVE_20261216'
M=P.home()/'Library/Application Support/com.top200.hub.research'
RT=M/'runtime'
K=M/'v2-catalyst-card'
B=H/'legacy_backup_20261216/live_dag'
LA=P.home()/'Library/LaunchAgents'
domain='gui/'+str(os.getuid())
base='com.top200.hub.research.'
plan=base+'plan-producer'
v2=base+'v2-catalyst-card'
bridge=base+'prescreen-bridge'
visual='com.top200.w8r05b.visual.'
retire={bridge:'SUPERSEDED_BY_V5_222_1900_DAG',visual+'0836':'旧 082930 路径缺件，锁池视图与 0846 重合',
        visual+'1136':'12/15 与 12/16 旧午盘源均未运行，输出仅 NOT_RUN',visual+'1525':'收盘摘要已由五表及观察账提供，旧页日期未绑定，12/15 与 12/16 均退出 2'}
installs={plan:K/'plist'/(plan+'.dag2000.plist'),v2:K/'plist'/(v2+'.plist')}
protected=json.loads((P.home()/'.local/state/codex-mac-governance-01-20261202/MAC_11_V4_A_DAILY_DO_NOT_CLEAN_20261202.json').read_bytes())['protected_recursive']
def check(v,why):
    if not v:raise ValueError(why)
def safe(p):
    check(not re.search('hkconnect|hkc|港股|vault|val12|htfz',str(p),re.I) and p.resolve()==p and not any(p==P(x) or P(x) in p.parents for x in protected),str(p))
    return p
def ref(p):
    b=safe(p).read_bytes()
    return dict(path=str(p),bytes=len(b),sha256=hashlib.sha256(b).hexdigest())
def run(*a):return sp.check_output(a,text=True).strip()
def atomic(p,data,mode=0o400):
    safe(p);p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_name('.'+p.name+'.'+str(os.getpid())+'.part')
    with tmp.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
    tmp.chmod(mode);tmp.replace(p)
def save(p,d):
    check(not p.exists(),'immutable '+str(p));atomic(p,(json.dumps(d,ensure_ascii=False,indent=2)+'\n').encode())
def jobs():
    rows=[s.split() for s in run('launchctl','list').splitlines() if 'com.top200.' in s]
    return {name:dict(pid=pid,last_exit=code) for pid,code,name in rows}
def labelpath(label):return LA/(label+'.plist')
def inspect_job(label):
    out=run('launchctl','print',domain+'/'+label)
    check('state = not running' in out and 'path = '+str(labelpath(label))+'\n' in out,label+' not idle or source drift')
    return out
def validate(label,file):
    lint=run('plutil','-lint',str(file))
    info=plistlib.loads(safe(file).read_bytes())
    check(info['Label']==label and not info.get('RunAtLoad') and not info.get('KeepAlive'),'lifecycle')
    cal=info['StartCalendarInterval']
    times=[(19,0),(8,25)] if label==v2 else [(20,0),(8,30)]
    check(len(cal)==10 and {(c['Weekday'],c['Hour'],c['Minute']) for c in cal}=={(w,h,m) for w in range(1,6) for h,m in times},'schedule')
    args=info['ProgramArguments']
    check(args[-2:]==[str(K/'v2_catalyst_card_runner.py' if label==v2 else RT/'hub_plan_daily.py'),'--scheduled'] and
          info['EnvironmentVariables']['TZ']=='Asia/Shanghai' and info['EnvironmentVariables']['USER']==P.home().name,'argv')
    return dict(lint=lint,times=times)
def boot(label):
    run('launchctl','bootstrap',domain,str(labelpath(label)))
    check(label in jobs(),'bootstrap absent')
    return inspect_job(label)
def stop(label):
    check(label in {*retire,plan,v2} and jobs()[label]['pid']=='-','active or forbidden')
    inspect_job(label)
    run('launchctl','bootout',domain+'/'+label)
    check(label not in jobs(),'still loaded')
def verify1525():
    folder=M/'visual-w8r05b/runs/20261216/1525'
    file=folder/'TOP200_VISUAL_RUN_20261216_1525.receipt.json'
    check(ref(file)['sha256']=='2e6a54281f5826908119779cfeb12da64bbd951308f51fddfd593ba97e35205f','1525 receipt')
    doc=json.loads(file.read_bytes())
    check(doc['dry_run'] is False and doc['slot']=='1525' and doc['visual_quality']=='PASS','not natural')
    for x in doc['files']:
        check(all(ref(folder/x['name'])[k]==x[k] for k in ('bytes','sha256')),'visual drift')
    proofs=[]
    for name in [*doc['uploads'],file.name]:
        ack=json.loads((folder/(name+'.ack.json')).read_bytes())
        check(all(ref(folder/name)[k]==ack[k] for k in ('bytes','sha256')) and ack['id']==doc['uploads'].get(name,'1y12tkJaC7tQpQ9rumAnGa_AjdVcMo0ZU'),'ack')
        proofs.append(ack)
    return dict(natural='EXIT_2_GWS_CREATE_FAILED',recovery='RECEIPT_ONLY_RECOVERED_LATE',data_state=doc['data_state'],checks=doc['checks'],proofs=proofs)
def build():
    before=jobs()
    check(v2 not in before and not os.path.lexists(labelpath(v2)) and len(before)==20,'inventory drift')
    check(json.loads((H/'00_ANCHOR_AND_SOP/ACTIVE_ROUTE.json').read_bytes())['codex_thread_id']=='01a275b2-6e40-7470-9cef-b2acc812790b','route')
    changes=[]
    for dst in [RT/'hub_evening.py',K/'v2_catalyst_card_runner.py',RT/'hub_plan_daily.py',labelpath(v2),labelpath(plan)]:
        new=installs.get(dst.stem,L/'src'/dst.name)
        old=L/'backup'/dst.name
        if dst.exists():
            check(ref(old)['sha256']==ref(dst)['sha256'],'backup drift')
        else:check(not os.path.lexists(dst) and dst.name in ('hub_evening.py',v2+'.plist'),'missing before')
        changes.append(dict(dst=str(dst),old=ref(old) if dst.exists() else None,new=ref(new),mode=stat.S_IMODE(dst.stat().st_mode) if dst.exists() else None))
    checks={label:validate(label,file) for label,file in installs.items()}
    for label in [plan,*retire]:
        inspect_job(label)
        check(before[label]['pid']=='-' and plistlib.loads(safe(labelpath(label)).read_bytes())['Label']==label,'not idle')
    paths=[labelpath(x) for x in retire]
    live=[p for root in [RT,K,M/'prescreen',M/'review-w8r04',M/'research-ledger-w8r02',M/'visual-w8r05b/app'] for p in root.iterdir() if p.suffix in ('.py','.json','.cjs') and not re.search('HK|港股',p.name,re.I)]
    live.extend([p for p in LA.glob('com.top200*.plist') if not p.is_symlink()])
    text=b'\n'.join(safe(p).read_bytes() for p in live)
    for root in ['W8_R01_20261214/test/'+x+'/runtime' for x in ('L2','L3','BASE')]+['W7_R05_GATE_POOL_20261213/runtime','W7_R04_INTEROP_20261213/candidate']:
        folder=T/root/'V2_BUYABLE_CATALYST_20261214'
        check(root.encode() not in text and str(folder).encode() not in text,'live legacy link')
        for name in ('deliver_v2.py','prepare_v2_inputs.py'):
            path=safe(folder/name)
            check(path.stat().st_nlink==1 and ref(path)['sha256']==ref(T/'W8_R01_20261214/test/BASE/runtime'/folder.name/name)['sha256'],'nonduplicate legacy '+str(path))
            paths.append(path)
    moved=[]
    for p in paths:
        dst=B/('LaunchAgents' if p.parent==LA else 'staging')/p.relative_to(LA if p.parent==LA else T)
        check(not os.path.lexists(safe(dst)),'backup collision')
        moved.append(dict(src=ref(p),dst=str(dst),mode=stat.S_IMODE(p.stat().st_mode),label=p.stem if p.parent==LA else None))
    return dict(before=before,changes=changes,moved=moved,reason=retire,checks=checks,visual=verify1525(),references_checked=len(live))
def digest(p,meta):check(ref(p)['sha256']==meta['sha256'],'digest '+str(p))
def install(d):
    check(not B.exists(),'already initialized')
    save(B/'manifest.json',d)
    for x in d['changes']:
        if x['old']:atomic(B/'old'/P(x['dst']).name,P(x['old']['path']).read_bytes())
    atomic(B/'ops_live.py',P(__file__).read_bytes())
    command='#!/bin/zsh\nset -eu\nexec "'+sys.executable+'" -B -E -s "${0:A:h}/ops_live.py" "${1:---restore}"\n'
    atomic(B/'restore.command',command.encode(),0o500)
    run('/bin/zsh','-n',str(B/'restore.command'))
    stop(plan)
    try:
        for x in d['changes']:
            dst=P(x['dst'])
            if x['old']:digest(dst,x['old'])
            else:check(not os.path.lexists(dst),'new collision')
            src=P(x['new']['path']);digest(src,x['new'])
            atomic(dst,src.read_bytes(),0o600 if dst.suffix=='.plist' else 0o400)
            digest(dst,x['new'])
        for label in (plan,v2):
            validate(label,labelpath(label))
            output=boot(label)
            check('runs = 0' in output,'unexpected activation')
            atomic(L/'audit'/(label+'.print.txt'),output.encode())
    except Exception:
        for label in (plan,v2):
            if label in jobs():stop(label)
        revert_core(d)
        raise
    for x in d['moved']:
        src=P(x['src']['path']);dst=P(x['dst'])
        digest(src,x['src'])
        dst.parent.mkdir(parents=True,exist_ok=True)
        if x['label']:stop(x['label'])
        try:
            check(not os.path.lexists(dst),'collision')
            src.rename(dst);dst.chmod(0o400);digest(dst,x['src'])
        except Exception:
            if x['label'] and src.exists() and x['label']!=bridge:boot(x['label'])
            raise
    for p in sorted(B.rglob('*'),reverse=True):
        if p.is_dir():p.chmod(0o500)
    B.chmod(0o500)
    after=jobs()
    check(set(after)==(set(d['before'])-set(retire))|{v2},'unexpected jobs')
    save(L/'audit/loaded.json',dict(after=after,at=dt.datetime.now().astimezone().isoformat(),
        installed={k:validate(k,labelpath(k)) for k in installs}))
    print('LOADED',len(after),'retired',len(retire),'legacy',len(d['moved'])-len(retire))
def revert_core(d):
    # Preserve the newer generation on rollback, including its original modes.
    area=L/('reversed_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S'))
    area.mkdir()
    for x in d['changes']:
        p=P(x['dst'])
        if p.exists() and ref(p)['sha256']==x['new']['sha256']:p.rename(area/p.name)
        if x['old']:
            old=B/'old'/p.name;digest(old,x['old'])
            if not p.exists():atomic(p,old.read_bytes(),x['mode'])
            digest(p,x['old'])
    boot(plan)
def recovery_step(x,loaded):
    src=safe(P(x['src']['path']));backup=safe(P(x['dst']))
    in_place=src.exists()
    check(in_place or backup.exists(),'both copies missing')
    if in_place:digest(src,x['src'])
    if backup.exists():digest(backup,x['src'])
    label=x['label']
    if label and label in loaded:
        check(in_place,'unexpected active job')
        inspect_job(label)
    if label==bridge:
        if label in loaded:return 'BOOTOUT_AND_HOLD'
        return 'HOLD_PLIST' if in_place else 'HELD_OFF'
    if not in_place:return 'RESTORE'
    return 'BOOT' if label and label not in loaded else 'UNCHANGED'

def hold_bridge(x,action):
    check(x['label']==bridge and action in ('BOOTOUT_AND_HOLD','HOLD_PLIST'),'not bridge')
    src=safe(P(x['src']['path']))
    digest(src,x['src'])
    if action=='BOOTOUT_AND_HOLD':stop(bridge)
    check(bridge not in jobs(),'bridge still loaded')
    dst=safe(P(x['dst']))
    if dst.exists():dst=L/('held_'+str(os.getpid())+'_'+src.name)
    check(not os.path.lexists(dst),'held path collision')
    dst.parent.mkdir(parents=True,exist_ok=True)
    src.rename(dst);dst.chmod(0o400);digest(dst,x['src'])

def restore(execute):
    d=json.loads((B/'manifest.json').read_bytes())
    for x in d['changes']:
        p=P(x['dst']);digest(p,x['new'])
        if x['old']:digest(B/'old'/p.name,x['old'])
    loaded=jobs()
    steps=[(x,recovery_step(x,loaded)) for x in d['moved']]
    for label in (plan,v2):inspect_job(label)
    if not execute:
        print('RESTORE_DRY_OK',len(d['changes']),len(steps),[action for _,action in steps])
        return
    for x,action in steps:
        if action in ('HELD_OFF','UNCHANGED'):continue
        if action in ('BOOTOUT_AND_HOLD','HOLD_PLIST'):
            hold_bridge(x,action)
            continue
        dst=P(x['src']['path'])
        if action=='RESTORE':
            check(not os.path.lexists(dst),'restore collision')
            atomic(dst,P(x['dst']).read_bytes(),x['mode'])
        digest(dst,x['src'])
        if x['label']:boot(x['label'])
    stop(v2);stop(plan)
    revert_core(d)
if __name__=='__main__':
    flag,=sys.argv[1:]
    if flag=='--apply':install(build())
    elif flag in ('--restore','--dry-run'):restore(flag=='--restore')
    elif flag=='--preflight':
        d=build();save(L/'audit/preflight.json',d);print(len(d['moved']),d['references_checked'])
    else:raise ValueError('explicit mode required')
