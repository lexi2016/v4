"""Reconstruct membership via dated administrative changes. No narrative feature is exposed."""
import datetime as dt, os, re, hashlib, json
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pandas as pd
from clockdev import permission,ages,prep
from reader import projected
from data import SRC,OUT,CAP,inputs
from tables import parse_one,RAW,BeautifulSoup

def safe(p):
    if not p.is_absolute() or p.resolve()!=p or not p.is_file():raise ValueError('source path')
    return p

def digest(p,key):
    if hashlib.sha256(safe(p).read_bytes()).hexdigest()!=key:raise ValueError('changed source '+p.name)
    return p

def membership(cal):
    meta=json.loads((SRC/'admin.json').read_bytes())
    proxy=json.loads(digest(Path(os.environ['PROXY']),meta['proxy']).read_bytes())
    assert proxy['cutoff']=='2017-12-31'
    start=dt.date(2016,12,5)
    early=[]
    for k in range((dt.date(2018,1,1)-start).days):
        d=start+dt.timedelta(k)
        if d.weekday()<5 and not any(a<=str(d)<=b for a,b in proxy['closures_inclusive']):early.append(str(d))
    calendar={'SH':list(cal.date),'SZ':early+list(cal.date)}
    seed=digest(RAW.parent/'SZ_launch_20161205.pdf.txt',meta['seed'])
    sz=set(re.findall(r'\b\d{5}\b',seed.read_text()))
    assert len(sz)==417
    events=[dict(channel='SZ',published='2016-12-02',effective='2016-12-05',action='BUY',code='HK.'+x) for x in sorted(sz)]
    exceptions=[]
    corrections=[]
    for name,pin in meta['register'].items():
        match=re.fullmatch(r'(SH_c_|SZ_t)(\d{8})_\d+\.(?:shtml|html)',name)
        assert match
        ch=match[1][:2]
        date=dt.datetime.strptime(match[2],'%Y%m%d').date().isoformat()
        assert ('2018-01-01' if ch=='SH' else '2016-12-05')<=date<CAP
        doc=BeautifulSoup(digest(RAW/name,pin).read_bytes(),'lxml')
        header=doc.select_one('.des-header .time' if ch=='SZ' else '.article_opt')
        stamps=re.findall(r'20\d\d-\d\d-\d\d',header.get_text(strip=True))
        assert len(stamps)==1 and ('2018-01-01' if ch=='SH' else '2016-12-05')<=stamps[0]<CAP
        if date!=stamps[0]:corrections.append([name,date,stamps[0]])
        date=stamps[0]
        rows,note=parse_one(ch,date,'',name[3:],calendar)
        if note['issue']:
            body=note.get('preview','')
            if ch=='SH' and date=='2019-04-26' and note['codes']==['01033'] and '(5月6日)起生效' in body:
                rows=[dict(channel=ch,published=date,effective='2019-05-06',action='BUY',code='HK.01033')]
            elif ch=='SH' and date=='2019-03-15' and '00612' in body and '2019年3月18日' in body and '仍可卖出' in body:
                rows=[dict(channel=ch,published=date,effective='2019-03-18',action='SELL',code='HK.00612')]
            elif (('无需调整' in body or re.search(r'(?:下一次|下次)定期调整(?:评估)?将于',body)) and not note.get('codes')):
                rows=[]
            else: raise ValueError((name,note['issue']))
            exceptions.append([name,len(rows)])
        # Only BUY vs non-BUY is consumed. No sell or execution inference.
        for row in rows:
            assert row['published']<=row['effective']<=CAP
            events.append({k:row[k] for k in ('channel','published','effective','action','code')})
    return events,dict(nfiles=len(meta['register']),exceptions=exceptions,events=len(events),publication_corrections=corrections)

def age_facts(days,codes):
    pins=json.loads((SRC/'ipo.json').read_bytes())
    facts=[]
    total=0
    for name,pin in pins.items():
        assert re.fullmatch(r'J/HK050_RESEARCH_PANEL_(201[5-9]|202[01]_H[12])\.parquet',name)
        p=safe(Path(os.environ['J'])/name[2:])
        tab,info=projected(p,['d0_date','d1_date','code','ipo_age_days'])
        assert info==pin
        total+=info['payload']
        x=tab.to_pandas(ignore_metadata=True)
        assert pd.to_datetime(x.d0_date).max()<=pd.Timestamp(CAP) and (x.d1_date<x.d0_date).all()
        x=x[x.ipo_age_days.notna()&(x.ipo_age_days>=0)].copy()
        x['listed']=(pd.to_datetime(x.d1_date)-pd.to_timedelta(x.ipo_age_days,unit='D')).dt.strftime('%Y-%m-%d')
        x['seen']=pd.to_datetime(x.d0_date).dt.strftime('%Y-%m-%d')
        slim=x.groupby(['code','listed']).seen.min().reset_index()
        facts.extend(slim[['code','seen','listed']].itertuples(index=False,name=None))
    age,conflicts=ages(days,codes,facts)
    return age,dict(ipo_bytes=total,listing_conflicts=conflicts)

def rebuild():
    e,cal,raw,days,si,audit=inputs()
    raw=raw[~raw.code.str.match(r'^HK\.029\d\d')]
    events,meta=membership(cal)
    codes=np.array(sorted(set(raw.code)|{x['code'] for x in events if not x['code'].startswith('HK.029')}))
    flags,sell,conflicts=permission(days,codes,events)
    age,more=age_facts(days,codes)
    q=SimpleNamespace(days=days,dates=cal.date.to_numpy(str),si=si,codes=codes,age=age,flags=flags,sell=sell)
    rc=days.searchsorted(raw.date.to_numpy(str)),codes.searchsorted(raw.code.to_numpy(str))
    for field,k in zip('open high low close trade amount'.split(),'ohlcva'):
        ar=np.full(flags.shape,np.nan)
        ar[rc]=raw[field].to_numpy(float)
        if k in 'ohlc':np.round(ar,3,out=ar)
        setattr(q,k,ar)
    prep(q)
    ok=q.flags[si]>0
    compare=cal.copy()
    for col,mask in [('known_buy',ok),('valid_quote',ok&q.good[si]),('warm115',ok&(q.streak[si]>=115)),('cohort',q.cohort[si])]:
        compare[col]=mask.sum(axis=1)-cal[col]
    err=compare[compare.iloc[:,2:].ne(0).any(axis=1)]
    if len(err):
        err.to_csv(OUT/'clock_difference.csv',index=False)
        raise ValueError(('P0-01 daily disagreement',len(err),err.head().to_dict('records')))
    audit.update(**meta,**more,channel_conflict_days=conflicts,coverage_rows_match=len(cal),
                 eligible_days=int(ok.sum()),valid_quote_days=int((ok&q.good[si]).sum()))
    return q,e,audit

def oldkeys():
    pins=json.loads((SRC/'admin.json').read_bytes())
    df=pd.read_csv(digest(Path(os.environ['BASE']),pins['base']),usecols=['d0','code'])
    assert len(df)==3134 and df.d0.max()<=CAP and not df.duplicated().any()
    return set(df.itertuples(index=False,name=None))
