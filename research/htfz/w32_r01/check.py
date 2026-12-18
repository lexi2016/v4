import os,json,hashlib,sys,runpy
from pathlib import Path
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def check():
 r=json.load(open('private/ref.json')); cfg=json.load(open('paths.json'))
 assert digest(Path(os.environ['A'])/'market.py')==r['market']
 assert set(cfg['days'])==set(r['daily']) and set(cfg['paths'])==set(r['aux'])
 for k,x in (cfg['days']|cfg['paths']).items():assert digest(x)==(r['daily']|r['aux'])[k],k
 print('MATCH',len(r['daily']),len(r['aux']),r['base'])
if __name__=='__main__':
 runpy.run_path(str(Path(os.environ['A'])/'market.py'),run_name='__main__')
 check()
