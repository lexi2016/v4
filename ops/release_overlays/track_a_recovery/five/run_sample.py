import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).absolute().parent))
from sample import *
assert __debug__ and sys.flags.isolated
doc=summarize(batch,v192,original['source_binding']['source_sha256'],receipt['publication_id'])
assert [g['count'] for g in doc['groups'].values()]==[5,5,36,None,10]
assert doc['observation_count']==56 and doc['no_st_count']==53 and doc['joint_known']==[]
assert len(doc['formal_overlap'])==34 and len(doc['union_for_audit'])==59
assert all(r['sources']==['真193','V192'] for r in doc['union_for_audit'] if r['ts_code'] in doc['formal_overlap'])
assert {r['ts_code'] for r in doc['union_for_audit'] if r['st'] and 'V192' in r['sources']}=={'300147.SZ','600169.SH'}
out=persist(doc,Path.cwd()/'five/验收')
assert persist(doc,Path.cwd()/'five/验收')==out
for file in (supp/'交付/富途分组').glob('*.txt'):
 other,=out.glob(file.name[:2]+'_*.txt') if file.name[:2]!='03' else out.glob('03_真193首次触发.txt')
 assert file.read_bytes()==other.read_bytes()
for x in (supp/'交付/可选名单').glob('*.txt'):
 other,=out.glob('03_真193剔除ST.txt' if x.name.startswith('真193') else '07_*.txt' if '不含' in x.name else '06_*.txt')
 assert set(x.read_bytes().splitlines())==set(other.read_bytes().splitlines())
print(out)
print('verified 7 TXT, 4/5, 56, no-ST 53, V192 37 common 34 including ST 2, union 59. Offline only.')
