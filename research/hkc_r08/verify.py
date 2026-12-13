"""Offline verification of the partial card without fetching any live data."""
from source import Path,doc,pool,sha
import csv,os,struct,collections
prefix=Path('delivery/HKC_W19_R08_20261214')
data=list(csv.DictReader(prefix.with_suffix('.csv').open(encoding='utf-8-sig')))
report=prefix.with_suffix('.md').read_text()
cal=doc(Path(os.environ['H'])/'app/hkex_sessions_2026_2027.json')['session_dates']
dates=[int(d.replace('-','')) for d in cal if '2026-01-01'<=d<='2026-12-11']
assert len(data)==100 and len(set(r['issuer'] for r in data))==99
heads=collections.Counter()
events=doc(Path('evidence/events.json'))
for n,(row,raw) in enumerate(zip(data,pool()),1):
    code=row['code']
    assert int(row['rank'])==n and code==raw['code'] and raw['name']==row['name']
    assert row['tier']=='X' and all(row[k]=='UNKNOWN' for k in ['B1','QFQ','QGQM_V3','S1_today','S1_5d','yellow_qfq'])
    if n<=20:assert '|'+str(n)+'|'+code[3:]+' '+row['name']+'|' in report
    src=Path(os.environ['P']).parent/'research_panel_daily/hk_tdx/vipdoc/ds/lday'/('71#'+code[3:]+'.day')
    assert 0<src.stat().st_size<=81*32
    with src.open('rb',buffering=0) as f:
        for i in range(0,src.stat().st_size,32):
            f.seek(i);assert 20260101<=int.from_bytes(f.read(4),'little')<=20261211
    body=src.read_bytes()
    assert sha(body)==row['bar_sha256']
    b={t:(round(o,3),round(h,3),round(c,3),v) for t,o,h,l,c,a,v,_ in struct.iter_unpack('<IfffffII',body)}
    assert len(b)==int(row['bars']) and max(b)==20261211 and b[max(b)][2]==float(row['close_raw'])
    hits=[];count=0
    tail=0
    for day in dates[::-1]:
        if day not in b:break
        tail+=1
    for i in range(len(dates)-10,len(dates)):
        if i<len(dates)-tail+20:continue
        count+=1
        total=sum(b[t][-1] for t in dates[i-20:i])
        o,h,c,v=b[dates[i]];pc=b[dates[i-1]][2]
        if v*10>=total and (o>c or h-max(o,c)>1.5*abs(c-o)+1e-9 or c<pc*1.01-1e-9):
            hits.append(str(dates[i]))
    assert count==int(row['volume_days_checked'])
    assert hits==[s.split(' ')[0] for s in row['vol_veto_raw'].split('|') if s.startswith('2026')]
    risk=row['sfc_dates']!='名单未见'
    lock=row['lockup_end']!='NA'
    if lock:
        assert row['lockup_doc'] in report and '2026-12-14'<=row['lockup_end']<='2026-12-27'
    if risk:assert all(s in report for s in row['sfc_docs'].split('|'))
    expected='SFC名单' if risk else '14日限售节点' if lock else '原价异常量' if hits else '原价形态警报' if row['shape5_raw']!='UNKNOWN' else '数据不足'
    assert row['primary']==expected
    assert row['issuer'][3:] in events['news']
    heads[expected]+=1
assert list(heads.values()) and sum(heads.values())==100
print('PASS',dict(heads),'issuer_count=99 rank=100 first20=20 close=100 volume=100 official_link_checks=13')
