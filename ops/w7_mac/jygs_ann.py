"""Optional local evidence for public Jiuyan announcement selections."""
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote, urlparse
from urllib.request import build_opener, HTTPRedirectHandler, Request
from zoneinfo import ZoneInfo

TZ=ZoneInfo('Asia/Shanghai')
HOST='www.jiuyangongshe.com'
ROOT=Path.home()/'Library/Application Support/com.top200.hub.research/v5-216/jygs_ann'
POLICY=dict(RESEARCH_ONLY=True,FIT=0,orders_sent=False,production_allowed=False,buy_gate_updated=False)
SLOTS=('0815','0824')

def clock():
    return datetime.now(TZ)

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def encoded(obj):
    return (json.dumps(obj,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':'))+'\n').encode()

def atomic(path,raw):
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():
        if path.read_bytes()!=raw:
            raise ValueError('SIDE_CONFLICT')
        return
    fd,tmp=tempfile.mkstemp(prefix='.jygs-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(raw);f.flush();os.fsync(f.fileno())
        os.link(tmp,path)
    finally:
        os.unlink(tmp)

def publish(root,day,slot,records,gaps,observed,context=None):
    root=Path(root)
    body=root/day/f'{slot}.json'
    receipt=root/day/f'{slot}.receipt.json'
    if receipt.exists() or body.exists():
        if not receipt.exists() or not body.exists():
            raise ValueError('SIDE_PARTIAL')
        raw=body.read_bytes()
        r=json.loads(receipt.read_bytes())
        if r.get('sha256')!=digest(raw) or r.get('bytes')!=len(raw):
            raise ValueError('SIDE_SHA')
        return r
    raw=encoded(dict(**POLICY,schema='jygs.ann.side.v1',day=day,slot=slot,
                     observed_at=observed.isoformat(),records=records,gaps=gaps,context=context or {},
                     status='PARTIAL' if gaps or not records else 'OBSERVED'))
    atomic(body,raw)
    rec=dict(**POLICY,schema='jygs.ann.side_receipt.v1',day=day,slot=slot,
             file=body.name,bytes=len(raw),sha256=digest(raw),generated_at=clock().isoformat())
    atomic(receipt,encoded(rec))
    return rec

def valid_url(url):
    p=urlparse(url)
    return p.scheme=='https' and p.netloc==HOST and bool(re.fullmatch(r'/a/[a-z0-9]+',p.path)) and not p.query and not p.fragment

def source_time(value):
    try:
        d=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    except ValueError:
        return None,'UNKNOWN'
    if d.tzinfo is None:
        return d,'TIMEZONE_UNKNOWN'
    return d.astimezone(TZ),'EXPLICIT_OFFSET'

def sections(body):
    # The stored article can be one line. Match headings with whitespace
    # removed, then slice the original text to preserve its evidence.
    original=str(body)
    positions=[i for i,c in enumerate(original) if not c.isspace()]
    compact=''.join(original[i] for i in positions)
    patterns=[
        (r'No\.?2[:：、.．]?公告精选',r'No\.?3(?:[:：、.．]|[^0-9]|$)','NO2'),
        (r'4[、）)]公司公告',r'(?:7[）)]互动平台|5[、）)]隔夜外盘)','COMPANY'),
        (r'No\.?4[:：、.．]?公告精选',r'No\.?5(?:[:：、.．]|[^0-9]|$)','NO4')]
    out=[]
    for start,end,label in patterns:
        candidates=list(re.finditer(start,compact,re.I))
        for m in reversed(candidates):
            finish=re.search(end,compact[m.end():],re.I)
            if not finish:
                continue
            left=positions[m.end()-1]+1
            right=positions[m.end()+finish.start()]
            text=original[left:right].strip()
            if text:
                out.append((label,text))
                break
    return out


def night_reference(root,day):
    prior=(datetime.strptime(day,'%Y%m%d').date()-timedelta(days=1)).strftime('%Y%m%d')
    body=Path(root)/prior/'2130.json'
    receipt=Path(root)/prior/'2130.receipt.json'
    try:
        if not body.exists() or not receipt.exists():
            return dict(status='MISSING',day=prior)
        raw=body.read_bytes()
        r=json.loads(receipt.read_bytes())
        obj=json.loads(raw)
        if (not isinstance(r,dict) or not isinstance(obj,dict)
                or r.get('sha256')!=digest(raw) or r.get('bytes')!=len(raw) or r.get('day')!=prior
                or r.get('schema')!='jygs.ann.side_receipt.v1' or r.get('file')!=body.name
                or obj.get('day')!=prior or obj.get('slot')!='2130'
                or obj.get('schema')!='jygs.ann.side.v1'):
            return dict(status='INVALID',day=prior)
        if obj.get('status')!='OBSERVED' or not obj.get('records'):
            return dict(status='PARTIAL',day=prior,sha256=digest(raw))
        return dict(status='VERIFIED',day=prior,sha256=digest(raw))
    except (OSError,ValueError,TypeError,UnicodeError):
        return dict(status='INVALID',day=prior)


def items(section):
    original=str(section).strip()
    positions=[i for i,c in enumerate(original) if not c.isspace()]
    compact=''.join(original[i] for i in positions)
    # Remove only explicitly labelled non-announcement blocks.
    cuts=[]
    for m in re.finditer(r'六[、）)]股价异动',compact):
        end=re.search(r'七[、）)]其他',compact[m.end():])
        cuts.append((m.start(),m.end()+end.start() if end else len(compact)))
    for m in re.finditer(r'(?:四[、）)]异动公告|五[、）)]动态更新|6[）)]个股异动)',compact):
        cuts.append((m.start(),len(compact)))
    merged=[]
    for start,end in sorted(cuts):
        if merged and start<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(end,merged[-1][1]))
        else:
            merged.append((start,end))
    for start,end in reversed(merged):
        original=original[:positions[start]]+(original[positions[end]:] if end<len(positions) else '')
    # Keep the first paragraph and subsequent explicit headline boundaries.
    pattern=r'(?<![^\s。])(?:\d{1,2}[、）)]\s*)?[\u4e00-\u9fffA-Za-z0-9*＊·（）()]{2,18}[：:]'
    marks=list(re.finditer(pattern,original))
    starts=[m.start() for m in marks]
    if not starts or starts[0]>0:
        starts.insert(0,0)
    parts=[original[start:starts[i+1] if i+1<len(starts) else len(original)].strip()
           for i,start in enumerate(starts)]
    out=[]
    for part in parts:
        sentences=re.split(r'(?<=。)',part)
        clean=''.join(x for x in sentences if '非公告' not in x).strip()
        if clean and not re.search(r'异动复盘|动态更新|持续更新|互动平台|机构调研|业绩交流|隔夜外盘',clean[:36]):
            out.append(clean)
    return out


def morning_evidence(day,slot,articles,root=ROOT,observed=None):
    observed=observed or clock()
    if slot not in SLOTS or observed.strftime('%Y%m%d')!=day or observed.strftime('%H%M')!=slot:
        return None
    records=[];gaps=[]
    prior_cutoff=(observed-timedelta(days=1)).replace(hour=21,minute=30,second=0,microsecond=0)
    context=night_reference(root,day)
    for art in (articles or [])[:3]:
        url=art.get('url','')
        pub,zone=source_time(art.get('published_at'))
        fetched,_=source_time(art.get('fetched_at'))
        title=str(art.get('title',''))
        if (not any(k in title for k in ('开盘必读','盘前纪要','盘前解读','盘前重要纪要'))
                or any(k in title for k in ('异动复盘','盘后复盘'))
                or not valid_url(url) or not pub or not fetched or not art.get('body_text')):
            gaps.append('ARTICLE_SOURCE_MISSING');continue
        if fetched.tzinfo is None:
            gaps.append('CAPTURE_TIMEZONE_UNKNOWN');continue
        local_pub=pub.replace(tzinfo=TZ) if pub.tzinfo is None else pub
        if local_pub.strftime('%Y%m%d')!=day or local_pub>observed or fetched>observed:
            gaps.append('ARTICLE_TIME_OUTSIDE');continue
        found=sections(art['body_text'])
        if not found:
            gaps.append('SECTION_MISSING')
        for label,section in found:
            selected=items(section)
            if not selected:
                gaps.append('SECTION_ITEMS_UNVERIFIED')
            for text in selected:
                records.append(dict(source_url=url,title=art.get('title',''),published_at=art['published_at'],
                    fetched_at=art['fetched_at'],source_timezone=zone,section=label,text=text,
                    published_after_prior_2130=local_pub>prior_cutoff,
                    comparison_status='SOURCE_WALL_UNVERIFIED' if zone=='TIMEZONE_UNKNOWN' else 'EXPLICIT_OFFSET',
                    time_semantics='ARTICLE_PUBLICATION_NOT_ORIGINAL_PDF',
                    article_body_sha256=digest(art['body_text'].encode())))
    if not records:
        gaps.append('NO_READABLE_SELECTION')
    return publish(root,day,slot,records,sorted(set(gaps)),observed,context)

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError('REDIRECT_BLOCKED')

def get_public(url,timeout):
    p=urlparse(url)
    if p.scheme!='https' or p.netloc!=HOST or not (
            p.path=='/search/new' or valid_url(url)):
        raise ValueError('URL_BLOCKED')
    req=Request(url,headers={'User-Agent':'Mozilla/5.0','Accept':'text/html'})
    with build_opener(NoRedirect).open(req,timeout=timeout) as r:
        raw=r.read(2_000_001)
    if len(raw)>2_000_000:
        raise ValueError('PAGE_TOO_LARGE')
    return raw.decode('utf-8','replace')

def title_ok(title,day):
    d=datetime.strptime(day,'%Y%m%d')
    clean=re.sub(r'\s+','',str(title))
    date_pat=rf'(?:{d.month}月0?{d.day}日|{d.month}\.0?{d.day})'
    return bool(re.fullmatch(date_pat+r'(?:晚间重要公告|晚间公告|晚间公告精选)',clean))


def public_parser():
    # Use the same configured V4 owner as the morning collector.
    import plistlib
    plist=Path.home()/'Library/LaunchAgents/com.lexi.v4.scheduler.plist'
    cfg=plistlib.loads(plist.read_bytes())
    owner=Path(cfg['WorkingDirectory'])/'v5_morning_shared'
    expected=owner/'shared_data/public_morning_news.py'
    if not expected.is_file():
        raise ValueError('SHARED_OWNER_MISSING')
    sys.path.insert(0,str(owner))
    from shared_data import public_morning_news
    if Path(public_morning_news.__file__).resolve()!=expected.resolve():
        raise ValueError('SHARED_OWNER_MISMATCH')
    return public_morning_news


def search_records(raw,parser):
    # Search SSR puts title before article_id. Never cross another record's
    # title or id while binding its source time.
    pattern=(r'\btitle:"(?P<title>(?:\\.|[^"\\])*)"'
             r'(?:(?!\btitle:|\barticle_id:).){0,1200}\barticle_id:"(?P<id>[a-z0-9]+)"'
             r'(?:(?!\btitle:|\barticle_id:).){0,1200}\bcreate_time:"(?P<time>[^"]+)"')
    return [dict(id=m['id'],title=parser._decode_js(m['title']),published_at=m['time'])
            for m in re.finditer(pattern,raw,re.S)]


def main_title(raw,aid,parser):
    section=parser._article_hydration(raw,aid)
    if not section:
        return None
    title=re.search(r'\btitle:"((?:\\.|[^"\\])*)"',section)
    return parser._decode_js(title[1]) if title else None


def collect_public(day,observed,after=None,parser=None):
    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed
    parser=parser or public_parser()
    deadline=time.monotonic()+3.5
    records=[];gaps=[]
    def remaining():
        n=deadline-time.monotonic()
        if n<=0:
            raise TimeoutError('SIDE_BUDGET')
        return min(2,n)
    def search(keyword):
        url=f'https://{HOST}/search/new?k='+quote(keyword)
        raw=get_public(url,remaining())
        return url,search_records(raw,parser)
    candidates={}
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs=[pool.submit(search,k) for k in ('晚间重要公告','晚间公告','晚间公告精选')]
        for job in as_completed(jobs):
            try:
                url,rows=job.result()
                for row in rows:
                    aid=row.get('id','')
                    stamp,_=source_time(row.get('published_at'))
                    if (re.fullmatch('[a-z0-9]+',aid) and title_ok(row.get('title'),day)
                        and stamp and stamp.strftime('%Y%m%d')==day):
                        candidates.setdefault(aid,(url,row))
            except (OSError,ValueError,TimeoutError):
                gaps.append('PUBLIC_SEARCH_INCOMPLETE')
        def article(entry):
            aid,(url,row)=entry
            page=get_public(f'https://{HOST}/a/{aid}',remaining())
            fetched=clock()
            if not title_ok(main_title(page,aid,parser),day):
                raise ValueError('ARTICLE_TITLE_UNVERIFIED')
            pub=parser._article_publication(page,aid)
            body=parser._body(page)
            if not pub or not body or len(body)>300_000:
                raise ValueError('ARTICLE_BODY_MISSING')
            stamp,zone=source_time(pub['published_at'])
            if not stamp:
                raise ValueError('ARTICLE_TIME_UNKNOWN')
            local=stamp.replace(tzinfo=TZ) if stamp.tzinfo is None else stamp
            if local.strftime('%Y%m%d')!=day or local>observed or (after and local<=after):
                return None
            return dict(source_url=f'https://{HOST}/a/{aid}',search_url=url,title=row['title'],
                published_at=pub['published_at'],source_timezone=zone,text=body,
                fetched_at=fetched.isoformat(),time_semantics='ARTICLE_PUBLICATION_NOT_ORIGINAL_PDF',
                comparison_status='SOURCE_WALL_UNVERIFIED' if zone=='TIMEZONE_UNKNOWN' else 'EXPLICIT_OFFSET',
                article_body_sha256=digest(body.encode()))
        jobs=[pool.submit(article,x) for x in sorted(candidates.items())[:6]]
        for job in as_completed(jobs):
            try:
                result=job.result()
                if result:
                    records.append(result)
            except (OSError,ValueError,TimeoutError):
                gaps.append('PUBLIC_ARTICLE_INCOMPLETE')
    if not records:
        gaps.append('NO_READABLE_SELECTION')
    return sorted(records,key=lambda r:r['source_url']),sorted(set(gaps))


def night_collect(day,root=ROOT,parser=None):
    observed=clock()
    if observed.strftime('%Y%m%d')!=day or observed.strftime('%H%M')!='2130':
        return None
    records,gaps=collect_public(day,observed,parser=parser)
    completed=clock()
    if completed.strftime('%Y%m%d%H%M')!=day+'2130':
        return None
    return publish(root,day,'2130',records,gaps,completed,dict(started_at=observed.isoformat()))


def late_collect(day,slot,root=ROOT,parser=None):
    observed=clock()
    if slot not in SLOTS or observed.strftime('%Y%m%d')!=day or observed.strftime('%H%M')!=slot:
        return None
    prior=(observed-timedelta(days=1)).strftime('%Y%m%d')
    cutoff=(observed-timedelta(days=1)).replace(hour=21,minute=30,second=0,microsecond=0)
    ref=night_reference(root,day)
    records,gaps=collect_public(prior,observed,after=cutoff if ref['status']=='VERIFIED' else None,parser=parser)
    completed=clock()
    if completed.strftime('%Y%m%d%H%M')!=day+slot:
        return None
    return publish(root,day,slot+'_LATE',records,gaps,completed,dict(source_day=prior,
                   started_at=observed.isoformat(),cutoff=cutoff.isoformat() if ref['status']=='VERIFIED' else None,
                   previous_night=ref,time_semantics='ARTICLE_PUBLICATION_NOT_ORIGINAL_PDF'))


def bounded_child(args):
    n=clock()
    day=n.strftime('%Y%m%d');minute=n.strftime('%H%M')
    if not ((args==['--night',day] and minute=='2130') or
            (len(args)==3 and args[0]=='--late' and args[1]==day
             and args[2] in SLOTS and minute==args[2])):
        return
    try:
        result=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),*args],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            timeout=4.5,check=False)
        if result.returncode==0:
            return
    except (OSError,subprocess.TimeoutExpired):
        pass
    if clock().strftime('%Y%m%d%H%M')!=day+minute:
        return
    slot='2130' if args[0]=='--night' else args[2]+'_LATE'
    try:
        publish(ROOT,day,slot,[],['SIDE_BUDGET_OR_IO'],n)
    except (OSError,ValueError):
        pass


def launch_bounded(args):
    # Main publication and its receipt have already finished. No wait here.
    try:
        subprocess.Popen([sys.executable,'-B',str(Path(__file__).resolve()),'--bounded',*args],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            start_new_session=True)
    except OSError:
        pass


def night_sidecar():
    n=clock()
    if n.strftime('%H%M')=='2130':
        launch_bounded(['--night',n.strftime('%Y%m%d')])


def morning_sidecar(day,slot):
    n=clock()
    if slot in SLOTS and n.strftime('%Y%m%d')==day and n.strftime('%H%M')==slot:
        launch_bounded(['--late',day,slot])


if __name__=='__main__':
    args=sys.argv[1:]
    if args and args[0]=='--bounded':
        bounded_child(args[1:])
    elif len(args)==2 and args[0]=='--night':
        night_collect(args[1])
    elif len(args)==3 and args[0]=='--late':
        late_collect(args[1],args[2])
