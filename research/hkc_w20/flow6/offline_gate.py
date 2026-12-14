"""Network-denied active-window event retrieval, separately dated fundamental evidence."""
import re,sys,json,time
from pathlib import Path
from datetime import date,datetime,timedelta
if not __debug__:raise RuntimeError('checks required')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'notice'))
from dual import core,model_from,digest,locate,checked,BUY
from attach import owners
from extract import locks

RED=r'折[讓价價].{0,12}配售|配售.{0,30}折讓|配售新|配售現有|供股|減持|減持計劃|出售本公司股份|盈利警告|盈利預警|盈警|虧損預警|預期虧損|核數師辭任|解除限售|禁售期屆滿'
GREEN=r'正面盈利預告|盈喜|盈利預增|納入.{0,12}(?:恒生|恆生|指數)|收到.{0,10}補貼|中標|簽訂.{0,12}銷售合同|接獲.{0,10}訂單'
OWNER=r'(?:歸屬於(?:本公司|母公司|上市公司|普通股)股東的淨利潤|归属于(?:母公司|上市公司)股东的净利润|股東應佔溢利)'
def profit(p):
    info=owners(p)
    if info:return info
    for i,t in core.pages(p,25):
        s=re.sub(r'\s+','',t)
        if not re.search('2026年|二零二六年',s):continue
        unit=re.search('人民幣百萬元|人民幣千元|港幣百萬元|百萬港元|千港元|单位：千元币种：人民币|單位：人民幣元|單位：元幣種：人民幣',s)
        if not unit:continue
        for line in t.splitlines():
            m=re.match('^('+OWNER+r')\s+([（(\-]?[\d,]+(?:\.\d+)?[）)]?)\s',line.strip()+' ')
            if m and ',' in m[2]:return dict(basis=m[1],value=m[2],unit=unit[0],page=i,loss=m[2][0] in '(（-')
    return None

def evidence(doc,path):
    title=doc['title'];red=[];green=[];sample=None
    for i,text in core.pages(path,60):
        s=re.sub(r'\s+','',text)
        if not s:continue
        if not sample:sample=(i,s[100:280] or s[:180])
        if i==1:s=title+' '+s
        hit=re.search(RED,s)
        if hit:red.append((i,hit[0],core.window(s,RED)))
        old=r'2026年\d+月\d+日(?P<shares>[\d,]+)於本交易所進行'
        buy=re.search(BUY,s) or (re.search(old,s) if '購回報告' in s else None)
        if buy:green.append((i,'回购'+buy['shares']+'股',core.window(s,buy.re.pattern)))
        catalyst=re.search(GREEN,title)
        if i==1 and catalyst and not re.search('終止|取消|失效|澄清|未能',title):
            green.append((i,catalyst[0],core.window(s,GREEN)))
    if not sample:return None
    if red or green:
        i,label,frag=(red or green)[0]
        return dict(topic='red' if red else 'positive',page=i,text=title+' '+frag,label=label)
    return dict(topic='neutral',page=sample[0],text=title+' '+sample[1],label='NO_RULE_HIT')

def run(out,root,prior,cache,model_manifest):
    start=time.monotonic()
    staged=json.loads(checked(out/'staged.json'))
    low,cut=[datetime.fromisoformat(staged[k]) for k in ('start','cutoff')]
    assert low.year==cut.year==2026 and cut.strftime('%H%M%S')=='082000' and low.strftime('%H%M%S')=='160000'
    assert cut.utcoffset()==low.utcoffset()==timedelta(hours=8)
    packs=staged['files']
    assert len({r['code'] for r in packs})==len(packs)<=35
    def path(doc):
        name=doc['filename']
        if not re.fullmatch(r'2026\d+_c\.pdf',name):raise ValueError('foreign document')
        p=locate(root,prior,name)
        if not p.is_file():p=cache/name
        assert digest(checked(core.safe(p)))==doc['sha']
        return p
    rows=[];cards={}
    for pack in packs:
        c=pack['code']
        assert re.fullmatch(r'\d{5}',c)
        why=pack['quarantine'][:];catalysts=[];events=[];income=None
        for kind in ['fundamental','lock','events']:
            for doc in pack[kind]:
                stamp=datetime.fromisoformat(doc['publish_time'])
                assert stamp.year==2026 and stamp.utcoffset()==timedelta(hours=8)
                assert (low<=stamp<cut if kind=='events' else stamp<low)
                p=path(doc)
                if kind=='fundamental':
                    info=doc.get('verified')
                    if info:
                        import unicodedata
                        assert doc['issuer']==c and info['period'] in ('2026Q3','2026H1')
                        page=next(t for i,t in core.pages(p,info['page']) if i==info['page'])
                        compact=re.sub(r'\s+','',unicodedata.normalize('NFKC',page))
                        assert all(x in compact for x in [info['basis'],info['value'],*info['anchors']])
                    else:info=profit(p)
                    if info:income=dict(**doc,**info)
                elif kind=='lock':
                    seen=False
                    for page,t in core.pages(p,60):
                        for item in locks(t):
                            seen=True
                            if -1<=(date.fromisoformat(item['last'])-cut.date()).days<=7:
                                why.append('UNLOCK_NEAR')
                    if not seen:why.append('LOCK_UNRESOLVED')
                else:
                    info=evidence(doc,p)
                    if not info:why.append('UNREADABLE');continue
                    if info['topic']=='red':why.append('VETO_'+info['label'])
                    if info['topic']=='positive':catalysts.append(info['label'])
                    rows.append(dict(**doc,**info,project='HKC',market='HK',code=c))
                    events.append(dict(**doc,**{k:v for k,v in info.items() if k!='text'}))
        if not income:why.append('NO_ATTRIBUTABLE_EARNINGS')
        cards[c]=dict(earnings=income,events=events,catalysts=catalysts,reasons=sorted(set(why)),
                      disclosure_status='MATCHED' if events else 'NONE_IN_CONFIRMED_WINDOW')
    stats=dict(issuers=len(cards),event_rows=len(rows),model='NO_EVENTS')
    if rows:
        model,revision=model_from(model_manifest)
        index=core.namespace(out,'HKC','HK','events')
        sha=core.index(index,rows,model,revision,dict(red='配售折讓 減持 盈警 解除限售',positive='回購 盈喜 訂單 指數納入 政府補貼',neutral='公告'))
        rank=json.loads(checked(index/'index.json'))['ranking']
        for c,groups in rank.items():
            for topic,hits in groups.items():
                for hit in hits:
                    row=rows[hit['row']]
                    assert row['code']==c and row['topic']==topic
                    rec=next(r for r in cards[c]['events'] if r['url']==row['url'])
                    rec['hybrid_score']=hit['score']
        stats.update(model=revision,sha=sha)
    stats.update(seconds=time.monotonic()-start)
    with (out/'facts.json').open('x') as f:json.dump(dict(cards=cards,stats=stats),f,ensure_ascii=False,indent=2)
    print(stats)
if __name__=='__main__':run(*map(Path,sys.argv[1:]))
