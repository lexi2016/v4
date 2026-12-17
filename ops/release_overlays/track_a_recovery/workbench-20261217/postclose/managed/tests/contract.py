import os,sys,pathlib,hashlib,plistlib,json
p=pathlib.Path
read=lambda f:json.loads(f.read_bytes())
m=p(os.environ['M']);env=plistlib.loads((p('stage')/'com.lexi.v4.scheduler.plist').read_bytes())['EnvironmentVariables']
role=json.loads(env['V4_MAIN_CURRENT_ROLE_PIN'])
manifest=read(p('stage/startup-manifest.json'))
index=read(p('stage')/p(role['path']).name)
actual=index['roles']['main_scheduler_current_runtime']
canonical=lambda obj:(json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'))+'\n').encode()
sha=lambda b:hashlib.sha256(b).hexdigest()
assert sha(canonical(actual))==role['role_sha256']
new=manifest['application_inventory'];assert len(new['entries'])==new['entry_count']
assert sha(canonical(new['entries']).rstrip())==new['aggregate_sha256']
files={r['path']:r for r in manifest['app_files']};items={r['path']:r for r in new['entries']}
n=0
for rec in read(p('plan.json')):
 old=p(rec['dst'])
 assert rec['before']==(sha(old.read_bytes()) if old.exists() else None)
 assert rec['after']==sha(p(rec['src']).read_bytes())
 if old.is_relative_to(m):
  k=str(old.relative_to(m))
  assert actual['members'][k]['sha256']==files[k]['sha256']==items[k]['sha256']==rec['after']
  assert items[k]['mode']==format(rec['mode'],'04o')
 n+=1
print(n,'planned, immutable preimages, source and registry bindings verified')
