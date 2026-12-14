import json
import re
import subprocess
from pathlib import Path
from bs4 import BeautifulSoup
from .notices import request, reason
from .drive import digest, require

ROOT = Path(__file__).parent
SITE = 'https://www.jiuyangongshe.com'


def browser(day, movers):
    js = (ROOT/'jy.js').read_text()
    r = subprocess.run(['/usr/bin/osascript',str(ROOT/'session.applescript'),SITE+'/action/'+str(day),js],
                       timeout=24,capture_output=True,text=True)
    require(not r.returncode,'JYGS_AUTOMATION_UNAVAILABLE')
    s = r.stdout.strip()
    if re.fullmatch(r'JYGS_[A-Z_0-9-]+',s):
        return s,{}
    rows = json.loads(s)
    found = {c:dict(driver_source='JYGS_ACTION',driver_fact=v[1],
                    source_url=SITE+'/action/'+str(day),evidence_type='SOURCE_ATTRIBUTION')
             for c,v in rows.items() if c in movers and movers[c]['name'] in v[0]}
    return ('OK' if found else 'JYGS_NO_MATCH'),found


def chart(day, movers):
    """Supplement from the publisher's dated public article. Only corroborated names and codes."""
    home = BeautifulSoup(request(SITE+'/jydisk',timeout=5).content,'html.parser')
    links = [a['href'] for a in home.select('a[href]') if '涨停简图' in a.get_text() and
             re.fullmatch(r'/a/[a-z0-9]+',a['href'])]
    require(links,'NO_CHART_LINK')
    url = SITE+links[0]
    page = BeautifulSoup(request(url,timeout=5).content,'html.parser')
    label = f'{day.month}.{day.day:02d}'
    require('全天涨停简图' in page.title.text and label in page.title.text and
            str(day) in page.get_text()[:500] and '异动特工小队' in page.get_text()[:500],'CHART_DATE')
    assets = re.findall(r'https://cdn\.jiuyangongshe\.com/merchant/\d{13}[a-z0-9]+\.png',
                        str(page.find('script',src=None)).replace(r'\u002F','/'))
    require(assets,'NO_CHART')
    img = max(assets, key=lambda s:int(s.split('/')[-1][:13]))
    from datetime import datetime
    from .drive import TZ
    require(datetime.fromtimestamp(int(img.split('/')[-1][:13])/1000,TZ).date()==day,'IMAGE_DATE')
    b = request(img,timeout=8).content
    require(b.startswith(b'\x89PNG') and len(b)<9_000_000,'BAD_CHART')
    res = subprocess.run(['/usr/bin/osascript','-l','JavaScript',str(ROOT/'vision.js')],
                         input=b,timeout=25,capture_output=True,check=True)
    boxes = json.loads(res.stdout)
    require(any('全天涨停' in t and label in t for _,_,t in boxes),'CHART_HEADER')
    found = {}
    repairs = 0
    for x,y,t in boxes:
        if not (175<x<360 and re.fullmatch(r'\d{6}\.(SH|SZ|BJ)',t)):
            continue
        c = t[:6]
        if c not in movers or 'ZT' not in movers[c]['pools']:
            continue
        names = [v for a,h,v in boxes if 385<a<590 and abs(y-h)<16]
        labels = [v for a,h,v in boxes if 1090<a<1260 and abs(y-h)<16]
        if len(labels)!=1 or not any(movers[c]['name'] in n for n in names):
            if repairs>=8 or y<30 or y>3900:
                continue
            repairs += 1
            script = (ROOT/'vision.js').read_text().replace('request.recognitionLevel=0',
                f'ObjC.import("CoreGraphics")\nrequest.regionOfInterest=$.CGRectMake(0.08,{1-(y+27)/3936},0.9,{54/3936})')
            line = subprocess.run(['/usr/bin/osascript','-l','JavaScript','-e',script],
                                  input=b,capture_output=True,timeout=6,check=True)
            crop = json.loads(line.stdout)
            labels = [v for a,_,v in crop if 1000<a<1170]
            if not (len(labels)==1 and t in [v for _,_,v in crop] and movers[c]['name'] in [v for _,_,v in crop]):
                continue
        keyword = re.split('[+＋、]',labels[0])[0].strip()
        if 2<=len(keyword)<=32 and not re.search('公社|传闻|传供|（传|猜想|预期|http',keyword):
            found[c] = dict(driver_source='JYGS_PUBLIC_CHART_OCR',driver_fact=keyword,
                           source_url=url,evidence_type='PUBLISHER_KEYWORD_OCR')
    return found,dict(url=url,sha256=digest(b),count=len(found))


def attributed(day,movers):
    try:
        status,found = browser(day,movers)
    except Exception as e:
        status,found = reason(e),{}
    stats = dict(session=status,api_matches=len(found))
    try:
        supplement,stats['chart'] = chart(day,movers)
        found = {**supplement,**found}
    except Exception as e:
        stats['chart_error'] = reason(e)
    return found,stats
