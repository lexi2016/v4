"""Attach issuer evidence to a sealed technical scan. No changes to candidates."""
if not __debug__:raise RuntimeError('checks require normal Python mode')
import sys,csv,json,re,datetime as dt
from collections import defaultdict
from pathlib import Path
from dual import core,checked,digest,locate,membership
from acquire import FOCUS
from expand import EXTRA

ATTR=r'歸屬於上市公司股東的淨利潤|(?:本公司|母公司)(?:股東|擁有人|權益持有人|權益股東|持有人)應佔(?:期內)?(?:利潤|虧損|溢利|純利|盈利)'
UNIT=r'人民幣（「人民幣」）百萬元|人民幣百萬(?:元)?|港幣千元|港幣百萬元|人民幣仟元|人民幣千元|百萬美元|港元百萬|千港元|人民幣(?:千元|百萬元|萬元|元|百萬)|千港元|百萬港元|千美元|百萬美元|單位：元幣種：人民幣'
def owners(path):
    for i,text in core.pages(path,45):
        flat=re.sub(r'\s+','',text)
        unit=re.search(UNIT,flat)
        if not unit or not re.search('2026年|二零二六年',flat):continue
        if re.search('2025年.*?2026年|二零二五年.*?二零二六年',flat[:150]) and not re.search('2026年|二零二六年',flat[:150].split('2025年')[0].split('二零二五年')[0]):continue
        for line in text.splitlines():
            m=re.match(r'^('+ATTR+r'|(?:母公司|本公司)(?:擁有人|權益股東|股東|權益持有人|持有人))\s+([（(\-]?[\d,]+(?:\.\d+)?[）)]?)(?:\s|$)',line.strip())
            if not m:continue
            if '應佔' not in m[1] and '淨利潤' not in m[1]:
                prefix=flat.split(m[1]+m[2])[0][-35:]
                if not re.search('應佔(?:利潤|溢利|虧損)|(?:利潤|虧損|溢利)應佔',prefix):continue
            if ',' not in m[2] or float(re.sub('[^0-9.]','',m[2]))<=0:continue
            loss='虧損' in m[1] or m[2][0] in '(（-'
            return dict(basis=m[1],value=m[2],unit=unit[0],page=i,loss=loss)

def save(dest,rows):
    with dest.open('x',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader();w.writerows(rows)

def commercial(path,title):
    if '自願' not in title or re.search('終止|取消|失效|採購|關連交易',title):return ''
    if not re.search('訂單|銷售合同|合約|中標|商業化|供應協議',title):return ''
    for i,text in core.pages(path,3):
        line=re.sub(r'\s+','',text)
        m=re.search(r'(?:合同|合約|訂單)(?:總金額|金額|總額|總值)(?:為|約|為約)?(人民幣|港幣|美元)([\d,.]+)(億|萬)元',line)
        if m:
            scope=line[max(0,m.start()-50):m.end()]
            kind='意向混合待核' if re.search('意向|框架|最高|上限',scope) else '合同额待核'
            return f'{kind} {m[1]}{m[2]}{m[3]}元 p{i}'
    return '商业化进展或订单金额待核'

def labels(code,rows,root,prior,days):
    risk=[];pos=[];trades={};profit={}
    for r in sorted(rows,key=lambda r:r['date'],reverse=True):
        k=r['topic'];title=r['title'];facts=r['facts']
        when=r['date'][:10];lead=when+' '+k
        if k in ['placing','lock','warning','auditor','regulator']:
            if k=='placing' and facts.get('discount'):lead+=' 折让'+facts['discount']['pct']+'%'
            if k=='lock' and facts.get('page_only'):
                a=facts['page_only']
                lead+=' 基石页小计'+str(sum(x['shares'] for x in a))+' 禁售末日'+','.join(sorted({x['last'] for x in a}))
            risk.append(lead)
        if k=='financial' and not profit and not re.search('通函|通知信函|簡報|關於召開',title):
            path=locate(root,prior,r['url'].split('/')[-1])
            assert digest(checked(path))==r['sha']
            info=owners(path)
            if info:profit=dict(**info,date=when,url=r['url'])
        if k=='buyback' and 'trade' in facts:
            a=facts['trade']
            d=str(dt.date(*[int(a[f]) for f in ['year','month','day']]))
            if d in days and d<=when and int(a['shares'].replace(',',''))>0:trades[d]=a['shares']
        if k=='index' and '納入' in title:
            pos.append(when+(' 恒科纳入' if re.search('[恒恆]生科技指數',title) else ' 指数纳入待核'))
        if k=='positive':pos.append(lead+' 盈喜待核')
        if k=='order':
            path=locate(root,prior,r['url'].split('/')[-1])
            assert digest(checked(path))==r['sha']
            order=commercial(path,title)
            if order:pos.append(lead+' '+order)
        if k=='event' and facts.get('amount'):pos.append(lead+' 补贴'+facts['amount']['amount']+'亿元')
    stamps=sorted(trades)
    if stamps:
        serial=any(days.index(b)==days.index(a)+1 for a,b in zip(stamps,stamps[1:]))
        pos.append(('有连续交易日回购' if serial else '有回购')+str(trades))
    group='归母待核'
    if profit:
        group='未盈利-恒科/回购/高增观察' if profit['loss'] else 'F1盈利'
    return dict(profit_group=group,earnings=json.dumps(profit,ensure_ascii=False),
                risk_review=' | '.join(risk) or 'UNKNOWN',catalyst_review=' | '.join(pos) or 'UNKNOWN',
                basis_status='HKEX_TEXT_ONLY_NOT_PIT' if profit else 'UNKNOWN',issuer=code,pdf_count=len(set(r['sha'] for r in rows)))

def main(root,prior,pool,out,card,calendar):
    pins=json.loads(checked(out/'sha.json'))
    assert set(pins)=={'dense.npy','scope.json','index.json'}
    for name,sha in pins.items():
        assert name in {'dense.npy','scope.json','index.json'} and digest(checked(out/name))==sha
    data=json.loads(checked(out/'index.json'))
    assert data['scope']=={'project':'HKC','market':'HK'}
    bycode=defaultdict(list)
    for code,group in data['ranking'].items():
        if code=='KB':continue
        for topic,results in group.items():
            for item in results:
                r=data['rows'][item['row']]
                assert r['code']==code and r['topic']==topic
                bycode[code].append(r)
    days=json.loads(checked(calendar))
    assert days==sorted(set(days)) and days[0]>='2026-01-01' and days[-1]=='2026-12-11'
    tags={c:labels(c,rows,root,prior,days) for c,rows in bycode.items()}
    scan=list(csv.DictReader((card/'review.csv').open()))
    assert len(scan)==668 and len({r['code'] for r in scan})==668
    top=membership(pool)
    result=[]
    for r in scan:
        c=r['code'][3:]
        if not (r['technical_pass']=='True' or c in top or c in EXTRA):continue
        issuer='01440' if c=='02963' else c
        result.append(dict(code=r['code'],name=r['name'],main=r['technical_pass'],legs=r['legs'],
                 top100=c in top,adv20_hkd=r['adv20_hkd'],**tags[issuer]))
    assert sum(x['top100'] for x in result)==100
    save(out/'watch.csv',result)
    print('labelled',len(result),'main',sum(x['main']=='True' for x in result))
if __name__=='__main__':main(*map(Path,sys.argv[1:]))
