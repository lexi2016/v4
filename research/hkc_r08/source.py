"""Current HK pool and official reference registries. No historical market pulls."""
import os,json,csv,hashlib,datetime as dt,re
from pathlib import Path
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import requests
def sha(data):return hashlib.sha256(data).hexdigest()
def doc(p):return json.loads(p.read_bytes())
def save(p,x):Path(p).write_text(json.dumps(x,ensure_ascii=False,indent=1))
def pool():
    f=Path(os.environ['POOL'])
    assert sha(f.read_bytes())=='4d02c195349ea416094b8fe636598373df9c8b04e27d3e26ed57c4fd733e622a'
    d=doc(f);rows=d['rows']
    assert d['pool_id']=='hkconnect_d1_top100' and d['target_date']=='20261214' and d['signal_date']=='20261211' and d['status']=='STRICT_0_2_READY'
    assert len(rows)==len(set(x['code'] for x in rows))==100
    assert all(x['market']=='HK' and re.fullmatch('HK[.][0-9]{5}',x['code']) and int(x['rank'])==i and x['d1_freshness_status']=='PASS' for i,x in enumerate(rows,1))
    src=Path(os.environ['V']).parents[1]/d['source_path']
    rec=doc(src.parent/'receipt.json')
    assert sha(src.read_bytes())==rec['artifact_sha256']==d['source_sha256'] and rec['run_id']==d['source_run_id']
    assert sha((src.parent/'manifest.json').read_bytes())==rec['manifest_sha256'] and rec['status']=='READY'
    assert [x['code'] for x in csv.DictReader(src.open(encoding='utf-8-sig'))]==[x['code'] for x in rows]
    return rows
SFC='https://www.sfc.hk/en/News-and-announcements/High-shareholding-concentration-announcements'
HK='https://www1.hkexnews.hk'
def get(url,**kw):
    r=requests.get(url,timeout=18,headers={'User-Agent':'Mozilla/5.0','Referer':url.split('/')[0]+'//'+url.split('/')[2]+'/'},**kw)
    r.raise_for_status()
    return r.content
def registry():
    rows=pool();codes={x['code'][3:] for x in rows}
    h=Path(os.environ['H'])/'app/hk059_ipo_v2';cfg=doc(h/'lockup_source_config.json')
    ref=cfg['local_authoritative']; path=h/ref['path']
    assert sha(path.read_bytes())==ref['sha256']
    ipo={x['code'][3:]:x['ipo_list_date'] for x in csv.DictReader(path.open()) if x['code'][3:] in codes and x['known_asof_date']<='2026-12-14'}
    save('evidence/ipo.json',ipo)
    print('POOL',len(rows),'IPO',len(ipo),flush=True)
    if not Path('evidence/sfc.json').exists():
        raw=get(SFC);soup=BeautifulSoup(raw,'html.parser');dates=[];found=[]
        for tr in soup.select('tr'):
            td=[el.get_text(' ',strip=True) for el in tr.select('td')]
            if len(td)!=4 or not re.fullmatch('[0-9]{5}',td[2]):continue
            d,m,y=td[0].split()
            when=dt.datetime.strptime(d+m[:3]+y,'%d%b%Y').date()
            if when>dt.date(2026,12,14):continue
            dates.append(when)
            if td[2] in codes:
                a=tr.select_one('a[href]')
                found.append([td[2],str(when),td[1],urljoin(SFC,a['href']) if a else SFC])
        assert dates
        save('evidence/sfc.json',dict(url=SFC,sha=sha(raw),latest=str(max(dates)),oldest=str(min(dates)),matches=found))
        print('SFC',max(dates),len(found),found[:3],flush=True)
    url=HK+'/ncms/script/eds/activestock_sehk_e.json'
    raw=get(url);mapping={i['c']:i for i in json.loads(raw) if i['c'] in codes}
    save('evidence/hkex.json',dict(url=url,sha=sha(raw),mapping=mapping))
    print('HKEX',len(mapping),set(codes)-set(mapping))
if __name__=='__main__':registry()
