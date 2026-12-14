from pathlib import Path
import os,json,sys
sys.path.insert(0,str(Path(__file__).absolute().parent))
sys.path.insert(0,str(Path.cwd()))
from reconcile import *
from intake import runtime
root=Path(os.environ['FP'])
supp=root/'观察补充_20261215'
ht=root.parent/'HTFZ/03_ISOLATED_STAGING/HTFZ_038_LIVE_RECTIFY_20261214'
pins=dict(primary='d6f2a6b780bdc3b242a3960b5ea99936696246a615d11616755b4c55ea0cbba6',supplement='fb72c76292ff2cc04283b7adbaea32b487d4f22dd02d67026866ebe492021f14')
day='2026-12-14'
cal,cfg,owner=runtime()
t=cal.next_session('A',day).date
receipt=owner.publications.read(t,'pool','d1')
assert receipt['execution_mode']=='PREPARED_D1' and receipt['payload']['calendar_sha256']==cal.sha256
original=receipt['payload']['pools']['a_share_main_pool']
assert original['source_binding']['signal_date']==day and original['source_binding']['role']=='A_SHARE_V192_PREMARKET_POOL_V3'
assert original['source_binding']['source_sha256']=='0bdbd5ef5dac8a188f7a0c05b5b7a0250c034399aa2e008c9070f6cc17608313'
v192=[code_check(r['symbol']) for r in original['rows']]
assert len(v192)==len(set(v192))==37
roots=root,supp,ht
context=(day.replace('-',''),t.replace('-',''),'4f06ef0f8a127b67feec08070bc7730d9dd0647376eaf732619d5ec32b377f1e')
batch=inputs(roots,pins,*context)
if __name__=='__main__':
 print([(k,v['count'],v['reason'][:24])for k,v in batch['groups'].items()])
 print('official',len(v192),'overlap',len(set(v192)&{r['ts_code'] for g in batch['groups'].values() for r in g['rows']}))
