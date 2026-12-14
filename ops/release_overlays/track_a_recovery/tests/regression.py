"""Compare authenticated watch snapshots, boot identity and the immutable Web release."""
import json,os,re,plistlib,subprocess,sys
from pathlib import Path
from datetime import datetime
from hashlib import sha256
d=Path.cwd()
assert sys.flags.isolated and __debug__
def parse(path):
 raw=path.read_bytes()
 log=raw.decode().splitlines()
 at=datetime.fromisoformat(log[0].split()[1])
 assert 'deny=15/15' in log[0] and 'history_calls=0 subscription_changes=0' in raw.decode()
 day, nxt=log[1].split()[1::2]
 assert day<nxt and day<=at.date().isoformat()
 m=re.fullmatch(r'18874 9d04a7edf764 healthz=200 web_pid ([0-9]+) readers \[([0-9]+), ([0-9]+)\] web_rss_mib ([.0-9]+) web_peak_mib ([.0-9]+) resident_observed_mib ([.0-9]+)',log[2])
 assert m and len(set(m.groups()[:3]))==3 and all(0<float(v)<=cap for v,cap in zip(m.groups()[3:],(220,250,320),strict=True))
 return dict(at=at.isoformat(),pid=int(m[1]),day=day,next=nxt,sha=sha256(raw).hexdigest())
def compare(prev,cur):
 assert prev['at']<cur['at']
 return dict(service_restart=prev['pid']!=cur['pid'],calendar_rolled=prev['next']==cur['day'] and cur['day']<cur['next'])
def boot():
 stamp=subprocess.check_output(['/usr/sbin/sysctl','-n','kern.boottime'],text=True)
 return int(re.search('sec = ([0-9]+),',stamp)[1])
pl=plistlib.loads((Path.home()/'Library/LaunchAgents/com.lexi.v4core.r21-isolated-18874.plist').read_bytes())
assert pl['RunAtLoad'] is True and pl['KeepAlive'] is False
before=parse(d/'evidence/post-watch.log')
after=parse(d/'evidence/after-stage-watch.log')
assert all(compare(before,after).values())
sample=parse(Path(sys.argv[1]))
baseline=d/'evidence/boot-baseline.json'
current=boot()
assert current<=datetime.fromisoformat(sample['at']).timestamp()
if not baseline.exists():
 with baseline.open('x') as f:json.dump(dict(boot=current,sample=sample),f)
old=json.loads(baseline.read_bytes())
assert old['boot']<=current
print(json.dumps(dict(boot_epoch=current,sample=sample,checks=compare(before,after),
  restart_since_baseline=old['sample']['pid']!=sample['pid'],
  actual_reboot='OBSERVED_HEALTH_ONLY' if current>old['boot'] else 'NOT_RUN',
  startup_registration='RunAtLoad',reboot_simulation='see tests/check_panel.py and test_recovery.py',
  next_day_production='NOT_PROVEN'),ensure_ascii=False))
