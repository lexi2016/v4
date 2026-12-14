"""Compare the supplied dependency map with literal launchd configuration. No path expansion for legacy references."""
import os,hashlib,re,json,plistlib,gzip,collections
from pathlib import Path
from datetime import datetime, timezone, timedelta
r=Path(os.environ['R'])
scope=Path(os.environ['A'])/'evidence'
def sha(b):return hashlib.sha256(b).hexdigest()
def read(p):
 assert p.resolve(strict=True)==p and not p.is_symlink() and p.is_file()
 b=p.read_bytes()
 return b
text=read(scope/'迁出清单.md')
lines=text.decode().split('## Main 启动配置')[1].split('## 迁出顺序')[0]
pairs=re.findall(r'^\|(V4_[^|]+)\|`([^`]+)`\|',lines,re.M)
plist=read(Path(os.environ['M']))
env=plistlib.loads(plist)['EnvironmentVariables']
tasks=[]
steps=['配置与日历','隔离共用运行根','同步信任链','拆分共享数据根','收盘回执','预选及文章交接','运行图收件箱','调度账本','复权与公式输入','港股冻结','主回执','A 股行情','港股冻结','共享来源拆分','港股冻结','双指针数据根','回测指针','选股指针']
ph=[1,0,1,0,3,3,3,3,2,0,3,2,0,0,0,3,3,3]
for (key,path),title,phase in zip(pairs,steps,ph,strict=True):
 keys=key.split('、')
 tasks.append(dict(keys=keys,original_literal=path,phase=phase,scope=title,unchanged=all(env.get(k)==path for k in keys),status='FROZEN' if not phase else 'NOT_SWITCHED'))
assert len(tasks)==len(set(x['original_literal'] for x in tasks))==18 and len({k for x in tasks for k in x['keys']})==29
compressed=read(scope/'legacy-references.json.gz')
refs=json.loads(gzip.decompress(compressed))
sources=collections.Counter(v for a in refs.values() for v in a)
cal=read(Path(os.environ['B'])/'runtime_source/pins/calendar.json')
assert sha(cal)=='601cd78e386a3695b1b2eed33fc1f0033d6c6461fc7ad9a58bdc9bdbe06fbf6e'
events=Path(os.environ['L'])/'state/research_panel_daily/a_event_control_20261215'
control={p:sha(read(events/p))for p in ('main-role.json','acceptance.json')}
stamp=datetime.now(timezone(timedelta(hours=8))).isoformat()
report=dict(verified_at=stamp,manifest_sha=sha(text),launch_config_sha=sha(plist),indirect_map_sha=sha(compressed),
    direct_keys=29,distinct_paths=18,entries=tasks,unmatched=sum(not x['unchanged'] for x in tasks),
    indirect_paths=len(refs),reference_labels=sources,reference_labels_overlap=True,
    registered_v4_calendar_sha=sha(cal),v4_event_controls=control,
    old_root_reads=0,compare_days=0,parity='NOT_PROVEN',cutover_allowed=False,activation='NOT_RUN')
print(json.dumps(report,ensure_ascii=False,indent=2))
