"""Add one independent agent only. Never boot out any predecessor."""
from daily import *
import plistlib,stat
APP=('daily.py','evidence.py','sources.py','diagnose.py','dot.py','fuyao.py','report.py')
AGENTS=Path.home()/'Library/LaunchAgents'
PLIST=AGENTS/(LABEL+'.plist')
OLD=AGENTS/'com.top200.hub.research.w8r04.daily.close.plist'
SERVICE='gui/'+str(os.getuid())
def spec():
    return dict(Label=LABEL,ProgramArguments=[sys.executable,'-B','-E','-s',str(ROOT/'app/daily.py'),'--scheduled'],
      StartCalendarInterval=[dict(Weekday=i,Hour=16,Minute=30) for i in range(1,6)],
      EnvironmentVariables=dict(HOME=str(Path.home()),PATH='/usr/bin:/bin:/usr/sbin:/sbin',TZ='Asia/Shanghai',
                                USER=Path.home().name,LOGNAME=Path.home().name,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1'),
      WorkingDirectory=str(ROOT),ProcessType='Background',RunAtLoad=False,KeepAlive=False,Umask=0o077,
      StandardOutPath=str(ROOT/'stdout.log'),StandardErrorPath=str(ROOT/'stderr.log'))
def frozen(p,b):
    save(p,b);p.chmod(0o444)
    need(stat.S_IMODE(p.stat().st_mode)==0o444,'BACKUP_MODE')
    return public(p)
def listed():
    return [a for a in subprocess.check_output(['/bin/launchctl','list'],text=True).splitlines()
            if a.split()[-1] in [LABEL,OLD.stem]]
def rollback(pre):
    # Additive rollback is deliberately conditional on an unchanged target.
    return f"""#!/bin/zsh
set -eu
target="{PLIST}"
service="{SERVICE}/{LABEL}"
hash() {{ /usr/bin/shasum -a 256 "$1" | /usr/bin/awk '{{print $1}}' }}
[[ "$(hash "{pre}/new.plist")" == "{public(pre/'new.plist')['sha256']}" ]]
[[ "$(hash "{pre}/{OLD.name}")" == "{public(OLD)['sha256']}" ]]
[[ ! -L "$target" ]]
if [[ -e "$target" ]]; then [[ "$(hash "$target")" == "$(hash "{pre}/new.plist")" ]]; fi
if [[ "$1" == "--dry-run" ]]; then echo 'PASS dry-run; only new miss200 label; original daily.close untouched'; exit 0; fi
[[ "$1" == "--apply" && -e "$target" && ! -e "{pre}/retired.plist" ]]
/bin/launchctl print "$service" | /usr/bin/grep -Fq "path = $target"
/bin/launchctl bootout "$service"
/bin/mv -n "$target" "{pre}/retired.plist"
/bin/chmod 444 "{pre}/retired.plist"
""".encode()
def prepare(cfg):
    need(dt.datetime.now().astimezone().utcoffset()==dt.timedelta(hours=8),'LOCAL_TIME_ZONE')
    need(not PLIST.exists() and not PLIST.is_symlink() and not any(z.endswith(LABEL) for z in listed()),'ALREADY_PRESENT')
    need(read(cfg['route'])['codex_thread_id']==cfg['sid'],'ROUTE_STALE')
    prev=ROOT.parent/'review-w8r04/daily.py'
    pre=ROOT/'backup'
    old=[frozen(pre/p.name,p.read_bytes()) for p in (OLD,prev)]
    new=frozen(pre/'new.plist',plistlib.dumps(spec()))
    cmd=pre/'restore.command';save(cmd,rollback(pre));cmd.chmod(0o500)
    lint=subprocess.check_output(['/usr/bin/plutil','-lint',str(pre/'new.plist')],text=True)
    dry=subprocess.check_output([str(cmd),'--dry-run'],text=True).strip()
    cfg=bind_inputs(cfg,ROOT/'contracts')
    cfg['protected_sha']=ref(ROOT.parent/'visual-w8r05b/app/visual.py')['sha256']
    runtime={n:frozen(ROOT/'app'/n,Path(__file__).with_name(n).read_bytes()) for n in APP}
    save(ROOT/'config.json',cfg)
    return dict(old=old,plist=new,restore=public(cmd),lint=lint.endswith(': OK\n'),rollback_dry_run=dry,
             before=listed(),runtime=runtime,config=public(ROOT/'config.json'),at=now().isoformat())
def activate(record):
    pre=ROOT/'backup'
    need(record['lint'] and record['rollback_dry_run'].startswith('PASS') and record['old']==[public(OLD),public(ROOT.parent/'review-w8r04/daily.py')],'PRECONDITIONS')
    need(not PLIST.exists() and public(pre/'new.plist')==record['plist'] and plistlib.loads((pre/'new.plist').read_bytes())==spec(),'PLIST_DRIFT')
    need(record['config']==public(ROOT/'config.json') and all(public(ROOT/'app'/n)==record['runtime'][n] for n in APP),'SOURCE_DRIFT')
    need(record['review']['verdict']=='PASS' and record['tests']['passed'] and record['sandbox']['rows']==200,'AUDIT_REQUIRED')
    save(PLIST,(pre/'new.plist').read_bytes())
    subprocess.run(['/usr/bin/plutil','-lint',str(PLIST)],check=True)
    subprocess.run(['/bin/launchctl','bootstrap',SERVICE,str(PLIST)],check=True)
    info=subprocess.check_output(['/bin/launchctl','print',SERVICE+'/'+LABEL],text=True)
    need(str(PLIST) in info and str(ROOT/'app/daily.py') in info and len(listed())==2,'LAUNCH_READBACK')
    ack=dict(**record,after=listed(),launchctl_print_sha256=sha(info.encode()),calendar=spec()['StartCalendarInterval'],
             active_plist=public(PLIST),loaded_at=now().isoformat(),prior_unchanged=record['old']==[public(OLD),public(ROOT.parent/'review-w8r04/daily.py')])
    frozen(ROOT/'deployment.json',wire(ack))
    return ack,info

# Operator-only ingestion of a signed, frozen evidence ledger. No batch paths in runtime.
def intake(cfg,p):
    master=Path(cfg['flywheel'])
    p['ledger']=checked(master,dict(sha256=cfg['ledger_sha']))
    ledger=read(master);out={};seen=set()
    for batch in ledger['w34_tracks']:
        src=Path(batch['source_csv'])
        p[batch['batch_tag']]=checked(src,dict(sha256=cfg['fly_pins'][src.name]))
        accepted=0
        for a in rows(src):
            if a['hardlock_v2_pass']!='True' or a['v221_pass']!='True' or a.get('flywheel_appended','True')!='True':continue
            k=a['stock_code'].strip().upper();quote=a['verbatim_quote'].strip()
            if not k or not quote:continue
            accepted+=1
            if (k,quote) not in seen:
                seen.add((k,quote));out.setdefault(k,[]).append(a)
        need(accepted==int(batch['passed_hardlock_v2_and_v221']),'FLY_PASS')
    need(len(seen)==ledger['w34_dedup_passed_evidence_rows'] and len(out)==ledger['w34_dedup_unique_a_share_stocks'],'FLY_DEDUP')
    p['isolated_flywheel']=dict(rows=len(seen),stocks=len(out),frozen=ledger['generated_at'])
    return out


def bind_inputs(cfg,target):
    cfg=dict(cfg);proof={}
    raw=intake(cfg,proof)
    from dot import HIGH
    events={k:[{field:a.get(field,'') for field in ['published_at','source_title','fact_status_enum']} for a in items
             if a['fact_status_enum'] in HIGH] for k,items in raw.items()}
    index=dict(stats=proof['isolated_flywheel'],counts={k:len(v) for k,v in raw.items()},
               events={k:l for k,l in events.items() if l},source_hashes={k:t['sha256'] for k,t in proof.items() if 'sha256' in t})
    cfg['catalyst_pin']=frozen(target/'catalysts.json',wire(index))
    cfg['index_root']=str(target)
    cfg['base_owner']=str(Path(cfg.pop('mv')).parents[1])
    cfg['registry_pin']=public(Path(cfg['base_owner'])/'delivery_local_manifest.json')
    for k in ('flywheel','ledger_sha','fly_pins'):cfg.pop(k)
    cfg['lifecycle']=dict(owner='Top200 Hub',consumers=['morning review','daily miss200'],generation='W8-R06J',
        rollback='additive agent only, until owner retirement',review_by=calendar(cfg,{})[-1],
        successful_cache_review_days=7,cache_review_ceiling_bytes=100000000,logs_review_bytes=10485760,
        protected='retained until explicit authorization, including locks, active, failed, paused and receipt evidence')
    return cfg
