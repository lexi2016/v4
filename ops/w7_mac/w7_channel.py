"""Bound W7 input and append-only publication. Never retry a pending write over another channel."""
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

from . import drive
from .drive import BASE, POLICY, W7, Fault, digest, require, save, now

HUB = '13gJTshej9xD_HtDFRohpmLZlK_AHcDqU'
COLLECTION = '1D9rmHRFR2skTYNxiC5PBtG7zHKskppVl'
VISUAL = BASE.parent/'visual-w8r05b/config.json'
ID = re.compile(r'1[A-Za-z0-9_-]{25,80}')


def item_id(path):
    r = subprocess.run(['/usr/bin/xattr','-p','com.google.drivefs.item-id#S',str(path)],
                       capture_output=True,timeout=2)
    return r.stdout.decode().strip() if not r.returncode else ''


def validate(root):
    require(root.resolve()==root and root.is_dir(), 'INVALID_DRIVEFS_PATH')
    for p,expected in ((root.parent.parent,HUB),(root.parent,COLLECTION),(root,W7)):
        value=item_id(p)
        if not value:
            raise OSError('DriveFS offline')
        require(value==expected,'WRONG_DRIVEFS_FOLDER')


def drive_running():
    p=subprocess.run(['/usr/bin/pgrep','-x','-u',str(os.getuid()),'Google Drive'],
                     capture_output=True,timeout=2)
    if p.returncode not in (0,1):
        raise OSError('DriveFS process check failed')
    return p.returncode==0


def desktop(pin,require_running=True):
    homes=[p for p in (Path.home()/'Library/CloudStorage').glob('GoogleDrive-*')
           if digest(p.name.split('-',1)[1].strip().lower().encode())==pin]
    require(len(homes)<=1,'AMBIGUOUS_PROFILE')
    if not homes:
        return None
    dest=homes[0]/'我的云端硬盘/QUANT_SHARED_HUB/TOP200_MULTILINE_COLLECTION_20261210/01_ACTIVE_W7'
    if not dest.is_dir() or not os.access(dest,os.R_OK|os.W_OK):
        return None
    validate(dest)
    if require_running and not drive_running():
        raise OSError('DriveFS not running')
    return dest


def rename_new(src,dest):
    # macOS renamex_np(RENAME_EXCL) makes a complete file visible without replacing another writer.
    fn=ctypes.CDLL(None,use_errno=True).renamex_np
    fn.argtypes=[ctypes.c_char_p,ctypes.c_char_p,ctypes.c_uint]
    if fn(os.fsencode(src),os.fsencode(dest),4):
        raise OSError(ctypes.get_errno(),'exclusive rename')


def local_input(root,name):
    path=root/name
    require(not path.is_symlink() and path.is_file() and 0<path.stat().st_size<=9_000_000,'BAD_INPUT')
    before=item_id(path)
    raw=path.read_bytes()
    require(ID.fullmatch(before) and before==item_id(path),'INPUT_ID_CHANGED')
    return json.loads(raw),dict(file_name=name,file_id=before,sha256=digest(raw),bytes=len(raw),parent=W7)


class Channel:
    def __init__(self,fs_required=False):
        self.pin=json.loads(VISUAL.read_text())['account_sha256']
        require(re.fullmatch('[a-f0-9]{64}',self.pin),'PROFILE_PIN')
        self.fs_required=fs_required
        self.items=None
        try:
            self.root=desktop(self.pin)
        except (OSError,subprocess.TimeoutExpired):
            self.root=None
        if not self.root:
            self.switch()

    def switch(self):
        require(not self.fs_required,'DRIVEFS_REQUIRED')
        user=self.account()
        require(digest(user.strip().lower().encode())==self.pin,'WRONG_GWS_PROFILE')
        self.root=None

    @staticmethod
    def account():
        return drive.call('get',{'fields':'user(emailAddress)'},resource='about')['user']['emailAddress']

    @property
    def via(self):
        return 'DriveFS' if self.root else 'GWS'

    def input(self,name,day):
        if self.root:
            return local_input(self.root,name)
        if self.items is None:
            self.items=drive.inventory(day.strftime('%Y%m%d'))
        hits=[v for v in self.items.values() if v['name']==name]
        require(len(hits)==1,'MISSING_OR_AMBIGUOUS_INPUT')
        m=hits[0]
        require(re.fullmatch('[0-9a-f]{64}',m['sha256Checksum']),'INPUT_SHA')
        return drive.read(m),dict(file_id=m['id'],file_name=name,parent=W7,
                                  bytes=int(m['size']),sha256=m['sha256Checksum'])

    def targets(self,day):
        name='TOP200_DOT_TARGETS_'+day.strftime('%Y%m%d')+'.json'
        if self.root and not (self.root/name).exists():
            self.switch()
        try:
            obj,ref=self.input(name,day)
        except (OSError,subprocess.TimeoutExpired):
            if not self.root:
                raise
            self.switch()
            obj,ref=self.input(name,day)
        return drive.targets(obj,str(day)),ref

    def send(self,path,wait=45,name=None):
        name=name or path.name
        if not self.root:
            return drive.upload(path,name)
        validate(self.root)
        require(drive_running(),'DRIVEFS_STOPPED_BEFORE_WRITE')
        raw=path.read_bytes()
        require(0<len(raw)<=9_000_000,'SIZE')
        dest=self.root/name
        temp=self.root/('.'+uuid.uuid4().hex+'.writing')
        require(not dest.exists() and not dest.is_symlink(),'DEST_EXISTS')
        with temp.open('xb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        rename_new(temp,dest)
        until=time.monotonic()+wait
        while True:
            fid=item_id(dest)
            if ID.fullmatch(fid) and fid not in (HUB,COLLECTION,W7):
                ack=dict(file_id=fid,file_name=name,bytes=len(raw),sha256=digest(raw),parent=W7)
                save(path.with_name(path.name+'.ack.json'),dict(**ack,via='DriveFS'))
                return ack
            require(time.monotonic()<until,'DRIVEFS_PENDING')
            time.sleep(.18)


def publish(channel,folder,stem,obj,extra=(),wait=5):
    # Input transport can have fallen back to GWS. Always select output independently.
    payload=save(folder/(stem+'.json'),{**obj,**POLICY})
    output=output_channel()
    require_new_names(output,[stem+'.json',stem+'.receipt.json'],None)
    refs=[output.send(p,wait) for p in (payload,*extra)]
    receipt=dict(**POLICY,schema='mac.top200.morning.atomic_receipt.v2',files=refs,
                 generated_at=now().isoformat(),transport=output.via,
                 **{k:obj[k] for k in ['trade_date','producer','slot','status','count','target_sha256','mode']})
    return output.send(save(folder/(stem+'.receipt.json'),receipt),wait)


def safe_text(value,limit=160):
    text=str(value or '')[:2000]
    text=re.sub(r'(?i)\b(?:bearer\s+\S+|ya29\.[\w.-]+|sk-[\w-]+)', '[redacted]', text)
    text=re.sub(r'(?i)(?:access_token|refresh_token|client_secret|password|cookie)\s*[:=]\s*\S+',
                '[redacted]',text)
    text=re.sub(r'/(?:Users|home|private|var)/[^\s,;，。]+','[path]',text)
    return ' '.join(text.split())[:limit]


def public_url(value):
    from urllib.parse import urlsplit, urlunsplit
    try:
        u=urlsplit(str(value or ''))
        if u.scheme not in ('https','http') or not u.hostname or u.username or u.password:
            return ''
        return urlunsplit((u.scheme,u.netloc,u.path,'',''))
    except ValueError:
        return ''


def research_summary(kind,obj):
    if kind=='MORNING':
        news=obj.get('news') or {}
        rows=[dict(code=safe_text(r.get('stock_code'),12),name=safe_text(r.get('stock_name'),32),
                   title=safe_text(r.get('source_title'),100),url=public_url(r.get('source_url')),
                   observed_at=obj.get('observed_at'),trigger=safe_text(r.get('trigger_basis'),48),
                   theme=safe_text(r.get('theme'),48)) for r in news.get('stock_mentions',[])]
        articles=[dict(title=safe_text(a.get('title'),100),url=public_url(a.get('url')),
                       fetched_at=a.get('fetched_at'),published_at=safe_text(a.get('published_at'),40),
                       timezone_status=safe_text(a.get('source_published_at_timezone_status'),48))
                  for a in news.get('articles',[])]
        return dict(observed_at=obj['observed_at'],mentions=rows,articles=articles,
                    master_run_id=(obj.get('master') or {}).get('master_run_id'))
    require(kind=='ANN','BAD_RESEARCH_KIND')
    rows=[]
    for r in obj['rows']:
        matches=[dict(code=safe_text(x.get('code'),12),title=safe_text(x.get('title'),120),
                      url=public_url(x.get('source_url'))) for x in r.get('cninfo_matches',[])]
        rows.append(dict(article_id=safe_text(r.get('article_id'),32),title=safe_text(r.get('title'),120),
            codes=[safe_text(c,12) for c in r.get('codes',[])],url=public_url(r.get('source_url')),
            display_at=r.get('display_at'),observed_at=r.get('observed_at'),
            notice_date=r.get('notice_date'),cninfo_state=r.get('cninfo_state'),cninfo_matches=matches,
            available_0800=r.get('available_0800'),available_0830=r.get('available_0830')))
    cn_only=[dict(code=safe_text(r.get('code'),12),title=safe_text(r.get('title'),120),
                   notice_date=r.get('notice_date'),url=public_url(r.get('source_url')))
             for r in obj.get('cninfo_only',[])]
    return dict(observed_at=obj['observed_at'],completed_at=obj['completed_at'],
                cninfo_mode=obj['cninfo_mode'],night_cache_refs=obj.get('night_cache_refs',[]),
                rows=rows,cninfo_date_only=cn_only)


def publish_research(folder,day,slot,kind,obj,original):
    """Keep the original local. Publish a bounded summary and its separate receipt."""
    raw=original.read_bytes()
    stem=f'MAC_RESEARCH_{kind}_{day:%Y%m%d}_{slot}'
    summary=dict(**POLICY,schema='w7.research.summary.v1',trade_date=str(day),slot=slot,
                 kind=kind,status=obj['status'],original_sha256=digest(raw),original_bytes=len(raw),
                 evidence=research_summary(kind,obj))
    path=save(folder/(stem+'.json'),summary)
    output=output_channel()
    require_new_names(output,[stem+'.json',stem+'.receipt.json'],day)
    ref=output.send(path)
    receipt=dict(**POLICY,schema='w7.research.atomic_receipt.v1',trade_date=str(day),slot=slot,
                 kind=kind,status=obj['status'],files=[ref],generated_at=now().isoformat(),
                 transport=output.via,original_sha256=digest(raw),original_bytes=len(raw))
    return output.send(save(folder/(stem+'.receipt.json'),receipt))


def output_channel():
    """Choose once before writing. An uncertain write never changes transport."""
    channel=Channel()
    if not channel.root:
        meta=drive.call('get',dict(fileId=W7,fields='id,capabilities(canAddChildren)'))
        require(meta.get('id')==W7 and meta.get('capabilities',{}).get('canAddChildren') is True,
                'W7_NOT_WRITABLE')
    return channel


def post_channel():
    return output_channel()


def require_new_names(channel, names, day):
    """A pending DriveFS file is also a collision. Never retry it through GWS."""
    if channel.root:
        validate(channel.root)
        require(all(not (channel.root / n).exists() and not (channel.root / n).is_symlink()
                    for n in names), 'DEST_EXISTS')
    else:
        # The client can be stopped while its pending files remain visible locally.
        local=desktop(channel.pin,require_running=False)
        if local:
            require(all(not (local/n).exists() and not (local/n).is_symlink() for n in names), 'DEST_EXISTS')
        require(all(re.fullmatch(r'[A-Za-z0-9_.-]+', n) for n in names), 'BAD_NAME')
        query = f"'{W7}' in parents and trashed=false and (" + ' or '.join(
            f"name = '{n}'" for n in names) + ')'
        page=drive.call('list',dict(q=query,pageSize=100,fields='nextPageToken,incompleteSearch,files(id,name)'))
        require(not page.get('incompleteSearch') and not page.get('nextPageToken'), 'INCOMPLETE_DRIVE_LIST')
        require(not page.get('files'), 'DEST_EXISTS')
