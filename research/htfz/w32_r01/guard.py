from pathlib import Path
import sys,os,json,hashlib,csv,shutil
root=Path.cwd()
a=Path(os.environ['A']).resolve()
receipt=a/'out/HTFZ_TOP200_R01_RECEIPT.json'
r=json.loads(receipt.read_text())
assert not r['route']['archived'] and r['validation']['daily_hash_matches']==359
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
z=a/'out/05_daily.csv'
assert digest(z)==r['detailed_files'][z.name]['sha256']
daily={v['date']:v['sha256'] for v in csv.DictReader(z.open(encoding='utf-8-sig'))}
cfg=json.loads((a/'paths.json').read_text())
assert list(cfg['days'])==list(daily)==sorted(daily) and len(daily)==359 and min(daily)=='20250701' and max(daily)=='20261218'
assert sum(d<'2026' for d in daily)==126 and list(daily)[126]=='20260105'
assert set(cfg['paths'])==set(r['provenance']['files'])
allow=[]
for key,x in (cfg['paths']|cfg['days']).items():
 p=Path(x)
 assert p.resolve()==p and not any(s in x.upper() for s in ['HKC','VAL12','VAULT']) and p.is_file()
 if key in daily: assert key in x or key=='20261218'
 allow.append(p)
for p in [a/'market.py',a/'discover.py']:
 assert digest(p)==r['source_sha'][p.name]
seal=a/'evidence/B_seal.parquet'
assert digest(seal)==r['seal']['hashes'][seal.name]
allow.extend([a/'market.py',seal])
rules=['(version 1)','(allow default)','(deny network*)','(deny file-read-data (subpath "/Users") (subpath "/Volumes"))','(deny file-write*)']
for p in [root,Path(sys.prefix),Path(sys.base_prefix)]:rules.append(f'(allow file-read-data (subpath "{p}"))')
rules.extend(f'(allow file-read-data (literal "{p}"))' for p in allow)
rules.extend([f'(allow file-write* (subpath "{root}"))','(allow file-write* (literal "/dev/null"))'])
Path('private/policy.sb').write_text('\n'.join(rules)+'\n')
Path('paths.json').write_text(json.dumps(cfg))
Path('private/ref.json').write_text(json.dumps(dict(daily=daily,aux=r['provenance']['files'],receipt=digest(receipt),csv=digest(z),market=digest(a/'market.py'),base=r['seal']['B'],seal=digest(seal))))
