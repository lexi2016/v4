import sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
from outcomes import *
from signals import dedup
u={k:np.full((42,7),100.) for k in ['C','O','H','L','W']}
u['s1']=np.zeros((42,7),bool)
u['L'][0,0]=90
u['C'][1,0]=93;u['C'][2,0]=89
u['C'][4,1]=99
u['H'][1,2:5]=110;u['s1'][2:4,2]=True
u['O'][3,2]=109;u['C'][40,2]=111
u['C'][1:3,3]=99
u['C'][1,4]=120;u['C'][2,4]=105
u['O'][5,1]=97
u['C'][3,5]=np.nan
r=wave(u,0,np.arange(7),np.full(7,100.))
assert list(r['reason_exit'])==['FLOOR','TIME4','CAP40','WHITE2','DD12','MISSING_PATH','CAP40']
assert r['half_d'][2]==3 and abs(r['gwave'][2]-.10)<1e-10 and r['exit_d'][0]==3 and r['exit_d'][1]==5
z=dedup(pd.DataFrame(dict(i=[11,12,13,14,15],k=[7,7,10,12,12],code='x',arm='a')))
assert list(z.reason)==['FIRST','CLUSTER_DUP','ANCHOR_NOT_AFTER_TRIGGER','FIRST','CLUSTER_DUP']
print('PASS floor, time4, one half, two white, drawdown, missing, cap, duplicate and early anchor')
