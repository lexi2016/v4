"""Page-local evidence. No inferred sale, no clearance by absence, no FX."""
import re
from datetime import date,timedelta
import pypdfium2 as pdf

TOPICS={
 'lock':'基石投資者禁售承諾的最後一天 上市後股份數目',
 'ipo_review':'上市前股東 IPO 禁售承諾的最後一天 持股數目 待核對',
 'placing':'新H股配售價 收市價折讓 供股認購價',
 'profit':'盈利預告 盈利警告 期內利潤 虧損 股東應佔淨利潤 原始貨幣',
 'regulator':'監管機構 聯交所 問詢函 查詢 要求澄清 紀律處分',
}
ROW=re.compile(r'(?m)^([^\n]{1,95}?)\s*([\d,]{4,})\s*(?:股\s*H\s*股|股股份|股|H股)?\s*[\d.]+%\s*(?:[\d.]+%)?\s*(20\d\d)\s*年\s*(\d+)\s*月\s*(\d+)\s*日')
BASIS=r'歸屬於上市公司股東的淨利潤|期內(?:虧損|利潤|溢利)|本公司擁有人應佔(?:利潤|虧損|溢利)|本公司股東應佔(?:溢利|虧損)|期內淨(?:利潤|虧損)'
MONEY=r'人民幣千元|人民幣百萬元|人民幣萬元|人民幣元|千港元|百萬港元|千美元|百萬美元'
def locks(text):
    section=re.search(r'(?m)^基石投資者[ \t]*\n',text)
    if not section:return []
    part=re.split(r'附註[：:]|首次公開發售前投資者|其他現有股東|其他股東|首次公開發售前股東|上市前投資者|\n總計',text[section.end():])[0]
    if not re.search('最後|截止日期',part) or '禁售' not in part:return []
    out=[]
    end=None
    for m in ROW.finditer(part):
        who,num,y,mo,d=m.groups()
        if end is not None:
            who=' '.join((part[end:m.start()]+who).split())
        end=m.end()
        last=date(int(y),int(mo),int(d))
        if '總計' in who or '合計' in who:continue
        out.append(dict(holder=who.strip(),shares=int(num.replace(',','')),last=str(last),
                        unrestricted_calendar_date=str(last+timedelta(days=1))))
    return out

def pages(path,row):
    with pdf.PdfDocument(path) as doc:
        for i,page in enumerate(doc,1):
            layer=page.get_textpage()
            text=layer.get_text_bounded().replace('\r','')
            layer.close()
            page.close()
            flat=re.sub(r'\s+','',text)
            def emit(topic,snippet,**facts):
                return dict(**row,page=i,topic=topic,text=snippet,facts=facts)
            title=row['title']
            if '配發結果' in title:
                # Keep other IPO lots separate. Multi-column total/H share rows
                # and conditional unlock dates need a human check.
                if '禁售' in flat and ('最後' in flat or '截止日期' in flat):
                    other=text.split('基石投資者')[0]
                    for match in ROW.finditer(other):
                        name,count,y,mo,day=match.groups()
                        if re.search(r'[0-9,]{4,}$|總計|小計',name.strip()):continue
                        yield emit('ipo_review',match[0],holder_fragment=name.strip(),
                                   share_column=int(count.replace(',','')),
                                   date_column=str(date(int(y),int(mo),int(day))),review=True)
                items=locks(text)
                if items:
                    yield emit('lock','基石投資者 禁售承諾 最後一天 '+str(items)[:160],rows=items,
                               subtotal=sum(a['shares'] for a in items),scope='page_matches_only')
                elif '禁售' in flat and '最後' in flat:
                    yield emit('lock',flat[max(0,flat.find('最後')-60):flat.find('最後')+120],review=True)
            if re.search('配售|供股',title):
                m=re.search(r'每股配售股份([\d.]+)港元',flat)
                n=re.search(r'([\d,]+)股配售股份',flat)
                discounts=re.findall(r'([\d.]+)港元折讓約([\d.]+)%',flat)
                if m or n or '供股' in flat:
                    yield emit('placing',flat[max(0,m.start()-15):m.end()+150] if m else flat[:150],
                               hkd=m[1] if m else None,shares=n[1] if n else None,discount_pairs=discounts,
                               rights='供股' in title)
            if re.search('業績|盈利|盈警|虧損',title) and i<=20:
                currency=re.search(MONEY,flat)
                m=re.search('('+BASIS+r')(?:（(?:'+MONEY+r'）)|\s*)[(（]?(\d{1,3}(?:,\d{3})+)',flat)
                if m and currency:
                    yield emit('profit',flat[max(0,m.start()-35):m.end()+70],basis=m[1],amount=m[2],
                               sign='loss' if '虧損' in m[1] else 'check',unit=currency[0],review=True)
                if i==1 and re.search('盈利預告|盈利警告|盈警|盈利警示',title):
                    m=re.search(r'預期|預計|估計',flat)
                    start=m.start() if m else 160
                    yield emit('profit',flat[start:start+320],notice=title,
                               guidance=re.findall(r'(經調整後淨利潤|淨利潤)(?:（註）)?([\d.]+)至(\d+\.\d)',flat),
                               unit=currency[0] if currency else None,review=True)
            m=re.search(r'問詢函|監管函|紀律處分|(?:聯交所|證監會)(?:發出|提出|作出|的).{0,10}(?:查詢|問詢|質詢)',flat)
            if m:yield emit('regulator',flat[max(0,m.start()-48):m.end()+85],review=True)
