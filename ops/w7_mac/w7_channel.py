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


def desktop(pin):
    homes=[p for p in (Path.home()/'Library/CloudStorage').glob('GoogleDrive-*')
           if digest(p.name.split('-',1)[1].strip().lower().encode())==pin]
    require(len(homes)<=1,'AMBIGUOUS_PROFILE')
    if not homes:
        return None
    dest=homes[0]/'我的云端硬盘/QUANT_SHARED_HUB/TOP200_MULTILINE_COLLECTION_20261210/01_ACTIVE_W7'
    if not dest.is_dir() or not os.access(dest,os.R_OK|os.W_OK):
        return None
    validate(dest)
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

    def send(self,path,wait=5,name=None):
        name=name or path.name
        if not self.root:
            return drive.upload(path,name)
        validate(self.root)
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
    payload=save(folder/(stem+'.json'),{**obj,**POLICY,'transport':channel.via})
    refs=[channel.send(p,wait) for p in (payload,*extra)]
    receipt=dict(**POLICY,schema='mac.top200.morning.atomic_receipt.v2',files=refs,
                 generated_at=now().isoformat(),transport=channel.via,
                 **{k:obj[k] for k in ['trade_date','producer','slot','status','count','target_sha256','mode']})
    return channel.send(save(folder/(stem+'.receipt.json'),receipt),wait)



def post_channel():
    """Check the protected account and destination before any external write."""
    try:
        pin = json.loads(VISUAL.read_text())['account_sha256']
        require(re.fullmatch('[a-f0-9]{64}', pin), 'PROFILE_PIN')
        require(digest(Channel.account().strip().lower().encode()) == pin, 'WRONG_GWS_PROFILE')
        meta = drive.call('get', dict(fileId=W7, fields='id,capabilities(canAddChildren)'))
        require(meta.get('id') == W7 and meta.get('capabilities', {}).get('canAddChildren') is True,
                'W7_NOT_WRITABLE')
    except Fault as e:
        if str(e) == 'GWS_get_401':
            return Channel(fs_required=True)
        raise
    channel=object.__new__(Channel)
    channel.pin=pin
    channel.fs_required=False
    channel.items=None
    channel.root=None
    return channel


def require_new_names(channel, names, day):
    """A pending DriveFS file is also a collision. Never retry it through GWS."""
    if channel.root:
        validate(channel.root)
        require(all(not (channel.root / n).exists() and not (channel.root / n).is_symlink()
                    for n in names), 'DEST_EXISTS')
    else:
        require(all(re.fullmatch(r'[A-Za-z0-9_.-]+', n) for n in names), 'BAD_NAME')
        query = f"'{W7}' in parents and trashed=false and (" + ' or '.join(
            f"name = '{n}'" for n in names) + ')'
        page=drive.call('list',dict(q=query,pageSize=100,fields='nextPageToken,incompleteSearch,files(id,name)'))
        require(not page.get('incompleteSearch') and not page.get('nextPageToken'), 'INCOMPLETE_DRIVE_LIST')
        require(not page.get('files'), 'DEST_EXISTS')
