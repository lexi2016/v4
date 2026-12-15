"""W7 is append-only. No GET after a successful CREATE."""
import hashlib
import json
import os
from pathlib import Path
import re
import pwd
import stat
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Asia/Shanghai')
W7 = '1hFU0Vajdr6VgTScijhpz8NAamV-8LROc'
POLICY = dict(RESEARCH_ONLY=True, FIT=0, production_allowed=False, execution_eligible=False,
              buy_gate_updated=False, orders_sent=False, NO_CUTOVER_POLICY='ACTIVE',
              market='A', pit_certified=False)
BASE = Path.home() / 'Library/Application Support/com.top200.hub.research/v5-209'


class Fault(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Fault(message)


def now():
    return datetime.now(TZ)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def save(path, obj):
    raw = (json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(',', ':')) + '\n').encode()
    require(len(raw) <= 9_000_000, 'TOO_LARGE')
    require(not re.search(rb'/Users/|/home/|BEGIN [^\n]{0,20}PRIVATE KEY|Bearer |ya29\.|"(?i:cookie|access_token|refresh_token|password|client_secret)"\s*:', raw), 'UNSAFE_OUTPUT')
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.writing')
    with temp.open('xb') as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    require(not path.exists(), 'ARCHIVE_EXISTS')
    temp.rename(path)
    return path


def protected_command(resource,op,params,*args):
    """Match MAC35B's UID-bound keyring and unlink protection, including under launchd."""
    uid=os.getuid()
    owner=pwd.getpwuid(uid)
    home=Path(owner.pw_dir)
    require(os.geteuid()==uid and home==Path.home(),'GWS_USER')
    cfg=home/'.config/gws'
    cli=home/'.local/bin/gws-mac35-0.22.5'
    require(cli.resolve()==cli and cli.is_file() and cli.stat().st_uid==uid
            and not cli.stat().st_mode & 0o022 and digest(cli.read_bytes())==
            '0f27b8b0815bf09cdf95da48d3c604f05ceb8f16bf5c9f0ba355b1f957cdd47e','GWS_BINARY')
    require(cfg.resolve()==cfg and cfg.is_dir() and cfg.stat().st_uid==uid
            and not cfg.stat().st_mode & 0o077,'GWS_CONFIG')
    files=[cfg/k for k in ('credentials.enc','token_cache.json','sa_token_cache.json')]
    for path in files:
        if path!=files[0] and not os.path.lexists(path):
            continue
        info=path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid==uid and info.st_nlink==1
                and not info.st_mode & 0o077 and info.st_size>0,'GWS_STORAGE')
    deny=' '.join('(literal '+json.dumps(str(p),ensure_ascii=False)+')' for p in files)
    profile='(version 1) (allow default) (deny file-write-unlink '+deny+')'
    env=dict(HOME=str(home),USER=owner.pw_name,LOGNAME=owner.pw_name,
             PATH='/usr/bin:/bin:/usr/sbin:/sbin',GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND='keyring',
             GOOGLE_WORKSPACE_CLI_CONFIG_DIR=str(cfg))
    return (['/usr/bin/sandbox-exec','-p',profile,str(cli),'drive',resource,op,
             '--params',json.dumps(params),*args],env)


def call(op,params,*args,cwd=None,resource='files'):
    argv,env=protected_command(resource,op,params,*args)
    r=subprocess.run(argv,env=env,cwd=cwd,stdin=subprocess.DEVNULL,capture_output=True,timeout=12)
    if r.returncode:
        code = re.search(rb'\b(401|403|429|5\d\d)\b', r.stderr + r.stdout)
        raise Fault('GWS_' + op + '_' + (code[1].decode() if code else 'ERROR'))
    return json.loads(r.stdout)


def inventory(day):
    # Drive name-contains is a prefix match. Inspect the entire W7 metadata page.
    q = f"'{W7}' in parents and trashed=false"
    items, token = {}, None
    while True:
        p = dict(q=q, pageSize=1000, fields='nextPageToken,incompleteSearch,files(id,name,size,sha256Checksum,mimeType)')
        if token:
            p['pageToken'] = token
        page = call('list', p)
        require(not page.get('incompleteSearch'), 'INCOMPLETE_DRIVE_LIST')
        items.update({x['id']: x for x in page['files']})
        token = page.get('nextPageToken')
        if not token:
            return items


def read(item):
    require(0 < int(item.get('size', 0)) <= 9_000_000 and item['mimeType']=='application/json', 'BAD_INPUT')
    return call('get', dict(fileId=item['id'], alt='media'))


def valid_dot(r, iso, items):
    schema = str(r.get('schema', r.get('schema_version',''))).lower()
    if (not re.fullmatch(r'dot[._]top200(?:[._][a-z0-9_]+)*[._]atomic_receipt[._]v[0-9]+',schema)
            or str(r.get('producer','DOT')).upper() not in ('DOT','DOT_TOP200')):
        return False
    if re.search('drill|test|replay|simulat|schedule|dry.run|mac_backup', (schema+' '+str(r.get('mode',''))).lower()):
        return False
    if (r.get('trade_date') != iso or r.get('target_trade_date', iso) != iso or
        r.get('market','A') != 'A' or r.get('status') not in ('PASS','OK','SUCCESS','COMPLETE','COMPLETED')
        or r.get('dry_run') or r.get('orders_sent') or r.get('FIT',0) != 0):
        return False
    files = r.get('files') or []
    has_data = False
    for ref in files:
        meta = items.get(ref.get('file_id'))
        if not meta or not re.fullmatch('[a-f0-9]{64}',meta.get('sha256Checksum','')) or meta['sha256Checksum'] != ref.get('sha256'):
            return False
        if (ref.get('file_name') != meta['name'] or str(ref.get('bytes')) != meta.get('size')
                or ref.get('parent',W7) != W7):
            return False
        name = meta['name'].lower()
        compact = name.replace('-','')
        if (re.match(r'^(?:dot_top200_|top200_dot_|v5_\d+_(?:v\d+_)?top200_)',compact)
                and compact.endswith(iso.replace('-','')+'.json')
                and not re.search('receipt|manifest|targets|drill|test|simulat|replay|schedule|mac_backup',name)
                and int(meta['size'])>0):
            has_data = True
    return has_data


def preflight(day):
    key = day.strftime('%Y%m%d')
    items = inventory(key)
    for item in items.values():
        name = item['name'].lower()
        if not name.endswith('.receipt.json') or name.startswith(('mac_','v5_209_')):
            continue
        if 'drill' in name or 'schedule' in name or (re.search(r'20\d{6}',name) and key not in name):
            continue
        if (item.get('mimeType')!='application/json' or not 0<int(item.get('size',0))<=9_000_000):
            continue
        try:
            if valid_dot(read(item), day.isoformat(), items):
                return dict(status='NOOP_DOT_OK', receipt_id=item['id'])
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
    hits = [x for x in items.values() if x['name']==f'TOP200_DOT_TARGETS_{key}.json']
    require(hits, 'MISSING_TODAY_TARGETS')
    require(len(hits)==1, 'AMBIGUOUS_TODAY_TARGETS')
    meta = hits[0]
    require(re.fullmatch('[a-f0-9]{64}',meta.get('sha256Checksum','')), 'MISSING_TARGET_SHA')
    return dict(status='MAC_BACKUP', codes=targets(read(meta), day.isoformat()),
                target_id=meta['id'], target_sha256=meta['sha256Checksum'])


def targets(t, iso):
    rows = t['targets']
    codes = [r['code'] for r in rows]
    require(t['trade_date']==t['target_trade_date']==iso and t['market']=='A' and
            t['producer']=='TOP200_HUB' and t['codes']==codes and
            len(set(codes))==len(codes)==t['count']==t['target_count']>0 and
            all(re.fullmatch(r'(?:00|30|60|68|92|43|83|87|88)\d{4}',r['code']) and
                r['market']=='A' and r['target_trade_date']==iso for r in rows), 'INVALID_TARGETS')
    return codes


def upload(path, name=None):
    name = name or path.name
    b = path.read_bytes()
    require(0 < len(b) <= 9_000_000, 'SIZE')
    sha = digest(b)
    ack = call('create', dict(fields='id,name,size,sha256Checksum'),
               '--json',json.dumps(dict(name=name, parents=[W7])),
               '--upload',path.name,'--upload-content-type','application/json',cwd=path.parent)
    require(re.fullmatch(r'[\w-]{10,}',ack.get('id','')) and
            ack.get('sha256Checksum',sha)==sha and int(ack.get('size',len(b)))==len(b), 'UNCERTAIN_ACK')
    ref = dict(file_id=ack['id'],file_name=name,bytes=len(b),sha256=sha,parent=W7)
    save(path.with_name(path.name+'.ack.json'),ref)
    return ref


def publish(folder, stem, obj):
    path = save(folder/(stem+'.json'), {**obj,**POLICY})
    ref = upload(path)
    receipt = dict(**POLICY, schema='mac.top200.atomic_receipt.v1', files=[ref],
                   generated_at=now().isoformat(), **{k:obj[k] for k in
                   ('trade_date','producer','slot','status','count')})
    return upload(save(folder/(stem+'.receipt.json'),receipt))
