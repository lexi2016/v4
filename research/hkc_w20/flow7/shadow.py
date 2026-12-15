"""R07 shadow. Reads R06 sources and receipt, publishes a segregated research card."""

import json
import re
import subprocess
import sys
from datetime import date,datetime,timedelta
from pathlib import Path

from cases import publish, sha
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'flow6'))
from daily import engine_ok, load, now, window, inputs_for_day, dump
from hkc_stage import stage,inventory,locate
from card import build,ipo_check

CATALYST_TITLE=r'正面盈利預告|盈喜|盈利預增|收到.{0,10}補貼|中標|簽訂.{0,12}銷售合同|接獲.{0,10}訂單|购回报告|購回報告|翌日披露報表'
FROZEN='767b91704329619a474dd84cf46d390109cc2bce9e85e38e3afbb7eeed8dd716'
POLICY_URL='https://szs.mof.gov.cn/zhengcefabu/202612/t20261214_4006479.htm'
AUTO=('00175','02333','01211','09868','02015','09863','02238','00425')
JEWELS=('01929','0116','00590','00417','06181')
INTEREST={'AUTO':AUTO,'JEWELRY':tuple(k.zfill(5) for k in JEWELS)}

SOP_SHA='66e419ca85038dea193df2855c3137bd1fe7c39de76746c62367f2fad0748ade'

def seal(w,relative):
    module=Path(__file__).with_name('sop22.py')
    if module.resolve()!=module or sha(module.read_bytes())!=SOP_SHA:
        raise ValueError("shadow SOP 2.2 digest mismatch")
    path=relative/'freeze.json'
    if sha(path.read_bytes())!=FROZEN or not engine_ok(load(path)):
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

def require_shadow_root(home, relative, root, prior):
    if not home.is_absolute() or home.resolve()!=home or not home.is_dir():
        raise ValueError("invalid shadow root")
    for other in (relative, root, prior):
        parent=other.resolve()
        if home==parent or home in parent.parents or parent in home.parents:
            raise ValueError("overlapping shadow root")
    cache=home/'pdf'
    if cache.is_symlink() or cache.resolve()!=cache:
        raise ValueError("invalid shadow cache")

def prepare_verified_pdfs(staged, relative, cache, root, prior, w):
    """Resolve only frozen HK earnings references skipped by the public PDF fetcher."""
    def check_path(p):
        if not p.is_absolute() or p.is_symlink() or p.resolve()!=p:
            raise ValueError("unsafe HKC evidence path")
        if p.exists() and (not p.is_file() or p.stat().st_nlink!=1):
            raise ValueError("non-exclusive HKC evidence")
        return p

    require_shadow_root(cache.parent,relative,root,prior)
    if cache.name!='pdf' or not cache.is_dir():
        raise ValueError("invalid shadow cache")
    freeze=check_path(relative/'freeze.json').read_bytes()
    if sha(freeze)!=FROZEN:
        raise ValueError("R06 evidence seal")
    pins=check_path(relative/'verified_income.json').read_bytes()
    if sha(pins)!=json.loads(freeze)['earnings']:
        raise ValueError("earnings seal")
    approved=json.loads(pins)
    if (w.target.year!=2026 or staged['start']!=w.start.isoformat()
            or staged['cutoff']!=w.cutoff.isoformat() or len(staged['files'])>35):
        raise ValueError("wrong shadow window")
    restored=[]
    for pack in staged['files']:
        code=pack['code']
        for doc in pack['fundamental']:
            if not doc.get('verified'):
                continue
            name=doc['filename']
            when=datetime.fromisoformat(doc['publish_time'])
            if (not re.fullmatch(r'[0-9]{5}',code) or doc!=approved.get(code)
                    or doc['issuer']!=code or not re.fullmatch(r'2026[0-9]+_c\.pdf',name)
                    or when.year!=2026 or when.utcoffset()!=timedelta(hours=8) or when>=w.start):
                raise ValueError("unbound earnings reference")
            base=check_path(locate(root,prior,name))
            dest=base if base.exists() else check_path(cache/name)
            source=dest if dest.exists() else check_path(relative/'pdf'/name)
            body=source.read_bytes()
            if not body.startswith(b'%PDF') or sha(body)!=doc['sha']:
                raise ValueError("earnings PDF digest mismatch")
            if source!=dest:
                with dest.open('xb') as handle:
                    handle.write(body)
                if sha(check_path(dest).read_bytes())!=doc['sha']:
                    raise ValueError("shadow PDF write mismatch")
                restored.append(name)
    return restored

def run(home, relative):
    clock=now()
    w=window(clock.date())
    if not w or w.target>date(2026,12,21) or not w.cutoff<=clock<w.cutoff+timedelta(minutes=8):
        print('NOOP_OUTSIDE_SHADOW_SLOT',clock.isoformat())
        return
    cfg=seal(w,relative)
    root, prior, model=map(Path,[cfg['root'],cfg['prior'],cfg['model']])
    require_shadow_root(home,relative,root,prior)
    live=home/w.stamp
    live.mkdir(exist_ok=True)
    dest=live/'shadow'
    staging=live/'.shadow-staging'
    staging.mkdir()
    try:
        r=inputs_for_day(w,cfg,staging)
        titles,proof=inventory(w,{i['code'][3:]:{} for i in r['rows']})
        import sop22, funnel
        codes,cube,idx,sep,pins,_=funnel.source(Path(cfg['base']),w)
        if pins!=r['price_pins']:raise ValueError('shadow price pins changed')
        sop22.decorate(r,codes,cube,idx,sep)
        choices,no_range=sop22.choices(r,titles,CATALYST_TITLE)
        selected=choices[:35]
        bounded={row['code']:row for row in selected}
        r['rows']=[bounded.get(row['code'],row) for row in r['rows']]
        r['selected']=list(bounded)
        dump(staging/'technical.json',r)
        dump(staging/'inventory.json',dict(cutoff=w.cutoff.isoformat(),rows=titles,proof=proof))
        cache=home/'pdf'
        earnings=relative/'verified_income.json'
        if not (home/'verified_income.json').exists():
            (home/'verified_income.json').write_bytes(earnings.read_bytes())
        assert sha((home/'verified_income.json').read_bytes())==load(relative/'freeze.json')['earnings']
        stage(w,r,root,prior,staging,cache,replay=staging/'inventory.json')
        prepare_verified_pdfs(load(staging/'staged.json'),relative,cache,root,prior,w)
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
        c=build(r,fact,w.cutoff.isoformat(),'SHADOW_V2_2_RESEARCH',ipo)
        for x in c['watch']:
            if x['positive_only'] and x['tier']!='A':raise ValueError("positive-only leaked to B")
        if now()>=w.deadline-timedelta(minutes=9):raise TimeoutError("outside shadow morning slot")
        dump(staging/'card.json',dict(**c,shadow_status='COMPLETE',candidates=len(choices),processed=len(selected),
              low_missing_52w=no_range,coverage_52w='INCOMPLETE',policy_source=POLICY_URL))
        dump(staging/'result.json',dict(status='COMPLETE',freeze=FROZEN,sop_sha256=SOP_SHA,closed_at=now().isoformat(),
                                         card_sha=sha((staging/'card.json').read_bytes())))
        staging.rename(dest)
    except Exception as error:
        dump(staging/'result.json',dict(status='FAILED',type=type(error).__name__,detail=str(error)[:180]))
        staging.rename(live/'.shadow-failed')
        raise
if __name__=='__main__':
    run(*map(Path,sys.argv[1:]))
