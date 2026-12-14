import ctypes,os,plistlib,hashlib,json,sys
from pathlib import Path as P
check=ctypes.CDLL('/usr/lib/libsandbox.1.dylib').sandbox_check
check.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
e=plistlib.loads(P(os.environ['M']).read_bytes())['EnvironmentVariables']
data=P(e['V4_RESEARCH_PANEL_A_DATA_ROOT']);cache=data/'runtime/cache/data_layer_daily_formula_increment_update_v1'
out=P(e['V4_RESEARCH_PANEL_A_RETURN_ROOT']);root=P(e['V4_STORAGE_PAIR_ROOT'])
def allowed(p):
 return check(os.getpid(),b'file-write-data',1,os.fsencode(p))==0
for path in (cache/'qfq_publication.json',cache/'qfq_publication.json.lz98aa_1',cache/('.adjustment-current-'+'f'*64+'-'+'a'*32+'.pending'),root/'generations'/('f'*64+'.json.a_n1'),out/('qfq_'+'a'*20)/'manual_supplement'/'receipt.json'):
 if path.exists():assert allowed(path),path
protected=[P(os.environ['M']),P(os.environ['G'])/'ops/research_panel_qfq.py',root/'generations'/json.loads((root/'current.json').read_bytes())['current']['path'],cache/'qfq_tdx_official_source.json',cache/'qfq_raw_history_binding.json',cache/'qfq_factor_cache_binding.json']
protected.extend([P(e['V4_RESEARCH_PANEL_A_'+k+'_POINTER']).read_text().strip() for k in ('SELECTOR','BACKTEST')])
protected.extend([P('proof/deny%02d'%i).resolve() for i in range(7)])
for p in protected:
 assert not allowed(p),p
 try:fd=os.open(p,os.O_WRONLY)
 except PermissionError:continue
 os.close(fd);raise ValueError(p)
print(len(protected),'real denies')
