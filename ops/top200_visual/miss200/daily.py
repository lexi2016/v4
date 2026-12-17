"""TOP200 research. Manual and launchd use the same audited path."""
from report import *
import argparse,fcntl,sys,subprocess,time
ROOT=Path.home()/'Library/Application Support/com.top200.hub.research/miss200'
FOLDER='1hFU0Vajdr6VgTScijhpz8NAamV-8LROc'
LABEL='com.top200.hub.research.miss200'
def public(p):return dict(name=p.name,**{k:v for k,v in ref(p).items() if k!='path'})
def verified(meta,pin):
    need(re.fullmatch(r'[\w-]{16,100}',meta['id']) and meta['name']==pin['name'] and
        meta['parents']==[FOLDER] and int(meta['size'])==pin['bytes'] and meta['sha256Checksum']==pin['sha256'],'DRIVE_ECHO')
    return dict(**pin,id=meta['id'],parent=FOLDER,bytes_match=True,sha256_match=True)
def protected(cfg):
    app=Path(cfg['hub'])/'visual-w8r05b/app'
    checked(app/'visual.py',dict(sha256=cfg['protected_sha']))
    sys.path.insert(0,str(app))
    import visual
    need(visual.FOLDER==FOLDER and visual.identity()==read(visual.ROOT/'config.json')['account_sha256'],'GWS_IDENTITY')
    return visual
def send(api,f,audit):
    pin=public(f);ack=audit/(f.name+'.drive.json')
    need(pin['bytes']<=9000000 and re.fullmatch(r'TOP200_(DAILY_MISS_200_\d{8}\.(csv|md)|W8_R06J_MISS200_FUYAO_\d{8}\.receipt\.json)',f.name),'NAME')
    if ack.exists():
        a=read(ack);need(all(a[k]==v for k,v in pin.items()) and a['parent']==FOLDER,'ACK')
        return a
    fields='id,name,parents,size,sha256Checksum'
    def lookup():
        res=api.gws('files','list',dict(q=f"'{FOLDER}' in parents and trashed=false and name='{f.name}'",
           fields=f'nextPageToken,incompleteSearch,files({fields})',pageSize=5))
        need(not res.get('incompleteSearch') and not res.get('nextPageToken') and len(res['files'])<=1,'DRIVE_DUPLICATES')
        return next(iter(res['files']),None)
    item=lookup();via='REUSE'
    if not item:
        mime={'.csv':'text/csv','.md':'text/markdown','.json':'application/json'}[f.suffix]
        args=['--json',json.dumps(dict(name=f.name,parents=[FOLDER])),'--upload',f.name,'--upload-content-type',mime]
        # Invoke protected command exactly once. Do not replay an uncertain create.
        cmd,env=api.gws_command()
        save(audit/(f.name+'.attempt.'+str(time.time_ns())),pin)
        try:
            proc=subprocess.run([*cmd,'drive','files','create','--params',json.dumps(dict(fields=fields)),*args],
                 env=env,cwd=f.parent,stdin=subprocess.DEVNULL,capture_output=True,timeout=65)
            item=json.loads(proc.stdout) if proc.returncode==0 else None
        except (subprocess.TimeoutExpired,json.JSONDecodeError):item=None
        via='GWS_CREATE_ECHO'
        if not item or not item.get('id'):
            time.sleep(5);item=lookup();via='UNCERTAIN_RECONCILED'
            need(item,'DRIVE_UNCONFIRMED')
    result=dict(**verified(item,pin),via=via)
    save(ack,result)
    return result

def local(cfg,day,base,cache):
    stem='TOP200_DAILY_MISS_200_'+day
    paths=[base/(stem+ext) for ext in ('.csv','.md')]
    meta=base/(stem+'.local.receipt.json')
    if meta.exists():
        summary=read(meta)
        need(summary['trade_date']==day and summary['files']==list(map(public,paths)),'LOCAL_DRIFT')
        return paths,summary
    data,p=build(cfg,day,cache)
    old=Path(cfg['hub'])/'review-w8r04/days'/iso(day)/f'TOP200_W8R04_ATTRIBUTION_{day}.json'
    if old.is_file() and old.with_suffix('.receipt.json').is_file():
        p['legacy']=checked(old,read(old.with_suffix('.receipt.json')))
    blobs=[csv_bytes(data),render(day,data,p)]
    for path,blob in zip(paths,blobs):save(path,blob)
    check=rows(paths[0])
    need(len(check)==200 and [a['ts_code'] for a in check]==[a['ts_code'] for a in data] and
        all(a['dot_class'] in CATS and a['five_bucket'] in BUCKETS and a['V4_reason'] and a['HT_reason'] and a['B1_reason'] for a in check),'CSV_ROUNDTRIP')
    summary=dict(trade_date=day,at=now().isoformat(),rows=len(check),files=list(map(public,paths)),evidence=p,**FLAGS)
    save(meta,summary)
    return paths,summary

def publish(cfg,day,base,paths,summary,operation):
    audit=base/'audit'
    receipt=base/f'TOP200_W8_R06J_MISS200_FUYAO_{day}.receipt.json'
    api=protected(cfg);ids=[send(api,f,audit) for f in paths]
    p=summary['evidence']
    if not receipt.exists():
        compact={n:{f:a[f] for f in ['bytes','sha256']} for n,a in p.items() if isinstance(a,dict) and 'bytes' in a}
        save(receipt,dict(rule_header='RULE_HEADER_V1 [TOP200_DISPATCH_HEADER_V4]',version='1.0.4',
             task='TOP200-W8-R06J',trade_date=day,source_day=iso(day),mode=operation,generated_at=summary['at'],rows=200,
             status='RESEARCH_DELIVERED_WITH_LIMITATIONS',drive=ids,source_hashes=compact,local_manifest=public(base/('TOP200_DAILY_MISS_200_'+day+'.local.receipt.json')),
             audit=read(ROOT/'deployment.json'),calendar_through=calendar(cfg,{})[-1],source='同花顺金融数据 API + V4 G4DAY',
             limitations=['No causal certification','Unpublished role sub-scores unavailable','Share anchors rolled to D-1','Current monitor as observed','No natural launch certification from manual delivery'],
             **{n:p[n] for n in ['rank','panel_status','pool_sizes','top200_five_buckets','hits','dot_counts','isolated_flywheel',
                              'union_minus_targets','target_minus_union','HT_score_replay','fuyao_counts']},**FLAGS))
    need(read(receipt)['drive']==ids,'RECEIPT_DRIFT')
    return ids+[send(api,receipt,audit)]

def run(day,scheduled):
    cfg=read(ROOT/'config.json')
    need(day==now().strftime('%Y%m%d'),'CURRENT_ONLY')
    cal=calendar(cfg,{})
    need(cal[0]<=day<=cal[-1],'CALENDAR_EXPIRED')
    if day not in cal:return dict(status='NOOP_NON_SESSION')
    need(now().hour>=15,'NOT_CLOSED')
    need(read(cfg['route'])['codex_thread_id']==cfg['sid'],'ROUTE_STALE')
    need(Path(__file__).resolve().parent==ROOT/'app','ENTRY')
    op='LAUNCHD_1630' if scheduled else 'MANUAL_CLOSE'
    deploy=read(ROOT/'deployment.json')
    need(public(ROOT/'config.json')==deploy['config'],'CONFIG_DRIFT')
    for name,pin in deploy['runtime'].items():need(public(ROOT/'app'/name)==pin,'CODE_DRIFT')
    base=ROOT/'days'/day;base.mkdir(parents=True,exist_ok=True)
    with (base/'job.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (base/'done.json').exists():return dict(status='NOOP_DELIVERED',files=read(base/'done.json'))
        delay=15
        while True:
            try:
                paths,summary=local(cfg,day,base,base/'cache')
                break
            except (FileNotFoundError,json.JSONDecodeError,ValueError) as exc:
                reason=str(exc) if isinstance(exc,ValueError) else ''
                if isinstance(exc,ValueError) and not isinstance(exc,json.JSONDecodeError) and not reason.startswith(('FUYAO_','NO_D1_BLOCK')):raise
                if not scheduled or now().hour*60+now().minute>=18*60+30:raise
                print(json.dumps(dict(status='WAITING_SOURCE',at=now().isoformat(),reason=type(exc).__name__)),file=sys.stderr,flush=True)
                time.sleep(delay);delay=min(180,delay*2)
                need(now().strftime('%Y%m%d')==day,'ROLLOVER')
        ids=publish(cfg,day,base,paths,summary,op)
        save(base/'done.json',ids)
        return dict(status='DELIVERED',files=ids)
if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    arg=parser.add_mutually_exclusive_group(required=True)
    arg.add_argument('--trade-date');arg.add_argument('--scheduled',action='store_true')
    opts=parser.parse_args()
    try:print(json.dumps(run(opts.trade_date or now().strftime('%Y%m%d'),opts.scheduled)))
    except Exception as ex:
        code_=str(ex) if type(ex)==ValueError and re.fullmatch('[A-Za-z0-9_.-]{1,96}',str(ex)) else type(ex).__name__
        print(json.dumps(dict(status='FAILED',error=code_,at=now().isoformat())),file=sys.stderr)
        sys.exit(1)
