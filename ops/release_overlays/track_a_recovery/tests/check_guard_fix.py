"""Use frozen A index and synthetic conflicts. Read only, no encoder calls."""
import os,json,sys
from pathlib import Path
sys.path.insert(0, os.environ['X']+'/r16_v4_core')
from v4_core.api.semantic.a_groups import groups,key
config=json.loads((Path(os.environ['C'])/'release_manifest_live_18874.json').read_bytes())['inputs']['semantic']
request=dict(config['A'],market='A',mode='topics',part=0,offset=0)
def group(i,text,code='601633.SH',role='TITLE_SUBJECT_EXPLICIT_CODE'):
 return key(i,dict(refs=[0],text=text),[dict(code=code,role=role)])
assert group(1,'净利上调')==group(2,'净利增长')
assert group(1,'净利上调')!=group(2,'净利下降')
for t in ('增长下降','未增长','否认增长','预计增长','增长风险','其他'):
 assert group(1,t)!=group(2,t)
for code in ('02333.HK','HK.02333','601633.SZ','603166.SH'):
 assert group(1,'净利上调')!=group(2,'净利上调',code)
assert group(1,'净利上调')!=group(2,'净利上调',role='REPORT_PUBLISHER')
for code in ('900901','900901.SH','900901.BJ','200001','159915','600001.SZ','920001.SH'):
 assert group(1,'收入增长',code)!=group(2,'收入增长',code)
for code in ('920001','920001.BJ','688795.SH'):
 assert group(1,'收入增长',code)==group(2,'收入增长',code)
assert key(1,dict(refs=[0],text='收入增长'),[dict(market='HK',code='601633',role='TITLE_SUBJECT_EXPLICIT_CODE')])[0]=='isolated'
for kw in (dict(market='HK'),dict(generation='0'*64),dict(day='19990101')):
 try:groups(config,request|kw)
 except ValueError:pass
 else:raise AssertionError('wrong identity')
first=groups(config,request)
pages=[groups(config,request|dict(offset=n)) for n in range(0,first['total'],20)]
items=[i for p in pages for i in p['items']]
assert len(items)==len({i['part'] for i in items})==first['total'] and sum(i['members'] for i in items)==first['parts']
for item in items:
 if item['members']>1:
  result=groups(config,request|dict(mode='members',part=item['part']))
  assert item['members']==result['total'] and item['part'] in [v['part'] for v in result['items']]
print('A sealed',first['parts'],'paragraphs',first['total'],'guarded groups',len(pages),'pages, identity, direction, role, cross-market rejection OK')
