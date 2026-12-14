"""R07 shadow. Reads R06 sources and receipt, publishes a segregated research card."""

import re
import subprocess
import sys
from datetime import date,timedelta
from pathlib import Path

from cases import publish, sha
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'flow6'))
from daily import files, load, now, window, inputs_for_day, dump
from hkc_stage import stage,inventory
from card import build,ipo_check

CATALYST_TITLE=r'正面盈利預告|盈喜|盈利預增|收到.{0,10}補貼|中標|簽訂.{0,12}銷售合同|接獲.{0,10}訂單|购回报告|購回報告|翌日披露報表'
FROZEN='767b91704329619a474dd84cf46d390109cc2bce9e85e38e3afbb7eeed8dd716'
POLICY_URL='https://szs.mof.gov.cn/zhengcefabu/202612/t20261214_4006479.htm'
AUTO=('00175','02333','01211','09868','02015','09863','02238','00425')
JEWELS=('01929','0116','00590','00417','06181')
INTEREST={'AUTO':AUTO,'JEWELRY':tuple(k.zfill(5) for k in JEWELS)}

def seal(w,relative):
    path=relative/'freeze.json'
    if sha(path.read_bytes())!=FROZEN or load(path)['scripts']!=files():
        raise ValueError("R06 integrity")
    cfg=relative/'config.json'
    if sha(cfg.read_bytes())!=load(path)['config']:
        raise ValueError("R06 configuration mismatch")
    return load(cfg)

def choose(technical, titles):
    qualified={c for r in titles for c in r['members'] if re.search(CATALYST_TITLE,r['title'])}
    rows=[]; no_full_range=0
    for item in technical['rows']:
        x=dict(item)
        x['liquid']=(x['adv20'] or 0)>=30e6 and (x['close'] or 0)>=1
        pos=x.get('range_proxy') if x.get('depth',0)>=252 else None
        if x['liquid'] and x.get('signal')=='LOW' and pos is None:no_full_range+=1
        if not x['liquid'] or x.get('s1') or 'S1' in x.get('reasons',[]):continue
        positive=x['code'][3:] in qualified
        low=pos is not None and pos<=.35 and 1<=x.get('age',0)<=2 and (x.get('build') or x.get('reversal'))
        trend=x.get('trend') and x.get('J',1000)<=80 and 'EXTENDED' not in x.get('reasons',[])
        if not (positive or low or trend):continue
        x.update(reasons=[],signal='TREND' if trend else 'LOW',positive_only=not (low or trend),pos_52w_pct=None if pos is None else pos*100)
        rows.append(x)
    ordered=sorted(rows,key=lambda r:(r['code'][3:] not in qualified,r['rank']))
    return ordered, no_full_range

def run(home, relative):
    clock=now()
    w=window(clock.date())
    if not w or w.target>date(2026,12,21) or not w.cutoff<=clock<w.cutoff+timedelta(minutes=8):
        print('NOOP_OUTSIDE_SHADOW_SLOT',clock.isoformat())
        return
    cfg=seal(w,relative)
    live=home/w.stamp
    live.mkdir(exist_ok=True)
    dest=live/'shadow'
    staging=live/'.shadow-staging'
    staging.mkdir()
    try:
        r=inputs_for_day(w,cfg,staging)
        titles,proof=inventory(w,{i['code'][3:]:{} for i in r['rows']})
        choices,no_range=choose(r,titles)
        selected=choices[:35]
        bounded={row['code']:row for row in selected}
        r['rows']=[bounded.get(row['code'],row) for row in r['rows']]
        r['selected']=list(bounded)
        dump(staging/'technical.json',r)
        dump(staging/'inventory.json',dict(cutoff=w.cutoff.isoformat(),rows=titles,proof=proof))
        root, prior, model=map(Path,[cfg['root'],cfg['prior'],cfg['model']])
        cache=home/'pdf'
        earnings=relative/'verified_income.json'
        if not (home/'verified_income.json').exists():
            (home/'verified_income.json').write_bytes(earnings.read_bytes())
        assert sha((home/'verified_income.json').read_bytes())==load(relative/'freeze.json')['earnings']
        stage(w,r,root,prior,staging,cache,replay=staging/'inventory.json')
        cmd=['/usr/bin/sandbox-exec','-p','(version 1)(allow default)(deny network*)',cfg['cpu'],'-B',
             str(Path(__file__).resolve().parents[1]/'flow6/offline_gate.py'),str(staging),str(root),str(prior),str(cache),str(model)]
        timeout=int((w.deadline-timedelta(minutes=9)-now()).total_seconds())
        subprocess.run(cmd,check=True,timeout=max(1,timeout))
        fact=load(staging/'facts.json')
        for x in selected:
            row=fact['cards'][x['code'][3:]]
            events=row['events']
            eligible=[]
            for e in events:
                if e['topic']!='positive':continue
                material = bool(re.search(r'內幕消息|正面盈利預告|盈喜|盈利預增',e['title']))
                if e['label'].startswith('回购'):
                    material = int(e['label'][2:-1].replace(',',''))>=1000000
                e['catalyst_materiality']=('VERIFIED_RULE' if material else 'UNCONFIRMED')
                if material:eligible.append(e['label'])
                else:e['topic']='neutral'
            row['catalysts']=eligible
            if x['positive_only'] and not eligible:row['reasons'].append('CATALYST_MATERIALITY_UNCONFIRMED')
        dump(staging/'derived_facts.json',fact)
        ipo=ipo_check(w,r['selected'])
        c=build(r,fact,w.cutoff.isoformat(),'SHADOW_V2_RESEARCH',ipo)
        for x in c['watch']:
            if x['positive_only'] and x['tier']!='A':raise ValueError("positive-only leaked to B")
        if now()>=w.deadline-timedelta(minutes=9):raise TimeoutError("outside shadow morning slot")
        dump(staging/'card.json',dict(**c,shadow_status='COMPLETE',candidates=len(choices),processed=len(selected),
              low_missing_52w=no_range,coverage_52w='INCOMPLETE',policy_source=POLICY_URL))
        dump(staging/'result.json',dict(status='COMPLETE',freeze=FROZEN,closed_at=now().isoformat(),
                                         card_sha=sha((staging/'card.json').read_bytes())))
        staging.rename(dest)
    except Exception as error:
        dump(staging/'result.json',dict(status='FAILED',type=type(error).__name__,detail=str(error)[:180]))
        staging.rename(live/'.shadow-failed')
        raise
if __name__=='__main__':
    run(*map(Path,sys.argv[1:]))
