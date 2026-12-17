"""A-only input and output primitives for TOP200 research."""
from pathlib import Path
import csv,datetime as dt,hashlib,io,json,os,re,uuid
from zoneinfo import ZoneInfo
TZ=ZoneInfo("Asia/Shanghai")
FLAGS=dict(RESEARCH_ONLY=True,FIT=0,orders_sent=False,production_allowed=False,buy_gate_updated=False,
 NO_CUTOVER_POLICY="ACTIVE",port_8873_accesses=0,HKC_files_accessed=0,hk_uploads_count=0,permanent_deletions=0)
def now():return dt.datetime.now(TZ)
def need(ok,what):
    if not ok:raise ValueError(what)
def safe(path):
    p=Path(path)
    need(not re.search('hkconnect|hkc|港股|/hk[./_-]|vault|val12',str(p)+' '+str(p.resolve()),re.I),'SOURCE_SCOPE')
    return p
def sha(b):return hashlib.sha256(b).hexdigest()
def ref(p):
    p=safe(p)
    with p.open('rb') as f:return dict(path=str(p),bytes=p.stat().st_size,sha256=hashlib.file_digest(f,'sha256').hexdigest())
def read(p):return json.loads(safe(p).read_bytes())
def wire(x):return (json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
def save(p,doc):
    p=safe(p);b=doc if isinstance(doc,bytes) else wire(doc)
    if p.exists():
        need(p.read_bytes()==b,'IMMUTABLE_COLLISION_'+p.name)
        return
    p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    t=p.with_name('.'+uuid.uuid4().hex+'.part')
    with t.open('xb') as f:
        f.write(b);f.flush();os.fsync(f.fileno())
    os.chmod(t,0o400)
    need(not p.exists(),'CONCURRENT_OUTPUT')
    t.rename(p)
    need(ref(p)['sha256']==sha(b),'WRITE_DRIFT')
def code(k):
    k=str(k).strip()
    if len(k)==6:k+=('.SH' if k[0]=='6' else '.BJ' if k.startswith('92') else '.SZ')
    need(re.fullmatch(r'(?:60[0135]|68[89])\d{3}\.SH|(?:00[0-3]|30[0-9])\d{3}\.SZ|920\d{3}\.BJ',k),'NON_A_CODE')
    return k
def rows(p):return list(csv.DictReader(safe(p).read_text(encoding='utf-8-sig').splitlines()))
def checked(p,expected):
    x=ref(p)
    need(x['sha256']==expected['sha256'] and expected.get('bytes',x['bytes'])==x['bytes'],'PIN_'+Path(p).name)
    return x
def clean(d):
    need(d.get('market','A')=='A' and d.get('RESEARCH_ONLY',True) is True and d.get('FIT',0)==0
         and all(d.get(k,False) is False for k in ('buy_gate_updated','orders_sent','production_allowed')),'RESEARCH_FLAGS')
def quotes(cfg,k,proof):
    import sys
    app=Path(cfg['reader'])
    for name,pin in cfg['reader_pins'].items():checked(app/name,dict(sha256=pin))
    sys.path.insert(0,str(app))
    from ops.research_panel_top200 import official_quotes
    p=Path(cfg['state'])/'research_panel_daily/receipts/a_sync_authority/official_daily'/k/'input.json'
    meta=read(p)
    need(str(meta['target_date'])==k and meta['source_kind']=='TDX_OFFICIAL_G4DAY','OFFICIAL_DAY')
    pkg=Path(meta['package']['path'])
    need(pkg.parent==p.parent/'packages' and pkg.resolve()==pkg and pkg.suffix=='.zip','PACKAGE_PATH')
    proof['g4_'+k]=checked(pkg,meta['package'])
    proof['input_'+k]=ref(p)
    q,_=official_quotes(dict(path=str(p),sha256=proof['input_'+k]['sha256']),int(k))
    return q
def ranking(cfg,day,d1,proof):
    raw=quotes(cfg,day,proof)
    prev=quotes(cfg,d1,proof)
    active={}
    for k,r in raw.items():
        if not r['eligible_for_daily_gain_rank'] or r['volume_shares']<=0 or r['amount_cny']<=0:continue
        try:code(k)
        except ValueError:continue
        if r['name'].strip().upper().startswith('N'):continue
        active[k]=r
    need(str(read(proof['input_'+day]['path'])['previous_session'])==d1,'PREVIOUS_SESSION')
    need(len(active)>=4000 and all(any(k.endswith(s) for k in active) for s in ('.SH','.SZ','.BJ')),'INCOMPLETE_MARKET')
    result=sorted(active,key=lambda k:(-active[k]['change_pct'],k))[:200]
    proof['rank']=dict(count=len(active),unseen_prior=[k for k in result if k not in prev],
                       sha256=sha(wire([(k,raw[k]['change_pct']) for k in result])))
    return {k:active[k] for k in result},prev
