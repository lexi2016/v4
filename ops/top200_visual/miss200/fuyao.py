"""CLI only. One request at a time. Do not forward auth responses or diagnostics."""
from evidence import *
import subprocess,time
def env_for(cli):
    env={k:os.environ[k] for k in ('HOME','USER','LOGNAME','HITHINK_FINANCE_API_KEY') if k in os.environ}
    env.update(PATH=str(Path(cli).parent)+':/usr/bin:/bin:/usr/sbin:/sbin',TZ='Asia/Shanghai',LANG='en_US.UTF-8')
    f=Path.home()/'Library/Application Support/hithink-finance/credentials.env'
    if not env.get('HITHINK_FINANCE_API_KEY') and f.is_file() and f.stat().st_mode & 0o077==0:
        for line in f.read_text().splitlines():
            if line.startswith('HITHINK_FINANCE_API_KEY='):env['HITHINK_FINANCE_API_KEY']=line.partition('=')[2].strip().strip('"').strip("'")
    return env
def call(cli,args):
    for attempt in range(3):
        try:
            p=subprocess.run([cli,*args,'--format','json'],env=env_for(cli),capture_output=True,timeout=50)
            obj=json.loads(p.stdout)
            if p.returncode==0 and obj.get('ok') is True and not obj.get('meta',{}).get('truncated'):
                return obj['data']
            error=str(obj.get('error',{}).get('code','FAILED'))
            if not re.fullmatch('[A-Z_0-9]+',error):error='CLI_ERROR'
        except (subprocess.TimeoutExpired,json.JSONDecodeError):error='TIMEOUT_OR_INVALID_JSON'
        if attempt<2:time.sleep(2**attempt)
    raise ValueError('FUYAO_'+args[0]+'_'+error)
def fetch(cfg,date,codes,cache):
    cli=cfg['cli'];day=dt.date.fromisoformat(date);iso=day.isoformat()
    need(day==now().date(),'ANOMALY_CURRENT_DAY_ONLY')
    need(len(set(codes))==len(codes)==200,'REQUEST_CODES')
    need(call(cli,['auth','status'])['connected'],'AUTH_REQUIRED')
    version=call(cli,['version'])['version']
    need(version==cfg.get('cli_version','0.2.9'),'CHECK_CLI_VERSION')
    ms=str(int(dt.datetime.combine(day,dt.time(),TZ).timestamp()*1000))
    def one(key,args):
        target=cache/(key+'.json')
        if not target.exists():
            need(now().date()==day,'DATE_ROLLOVER')
            data=call(cli,['special',*args])
            need(now().date()==day,'DATE_ROLLOVER')
            if isinstance(data,dict) and data.get('trade_date'):need(str(data['trade_date']).replace('-','')==date,'TRADE_DATE')
            save(target,dict(at=now().isoformat(),cli=version,day=date,args=args,data=data))
            time.sleep(.32)
        x=read(target);need(x['day']==date and dt.datetime.fromisoformat(x['at']).astimezone(TZ).date()==day and x['args']==args and x['cli']==version,'CACHE_BINDING')
        return x['data']
    for i in range(0,len(codes),50):
        one('anomaly_'+str(i//50+1),['anomaly-stock','--thscodes',','.join(codes[i:i+50])])
    one('stats',['limit-up-statistics','--date',iso])
    for role in ['all','org','hot_money']:one('lhb_'+role,['dragon-tiger','--board-type',role,'--date',iso])
    for role,cmd,size in [('up','limit-up-pool',200),('break','limit-break-pool',200),('monitor','abnormal-monitor',30)]:
        page=1
        while True:
            a=['--state','current'] if role=='monitor' else ['--date-ms',ms]
            data=one(role+'_'+str(page),[cmd,*a,'--page',str(page),'--size',str(size)])
            info=data.get('pagination',data)
            if not info.get('has_next',page<int(info.get('pages') or 1)):break
            page+=1;need(page<=150,'TOO_MANY_PAGES')

def stamp_ms(ms):return dt.datetime.fromtimestamp(ms/1000,TZ)
def supplement(cfg,date,codes,scope,cache):
    def get(tag,k,args):
        f=cache/(tag+'_'+k+'.json')
        if not f.exists():
            save(f,dict(day=date,args=args,at=now().isoformat(),data=call(cfg['cli'],args)))
            time.sleep(.35)
        x=read(f)
        need(x['args']==args and x['day']==date,'EXTRA_BINDING')
        return x['data']
    def listed(role):return read(cache/f'lhb_{role}.json')['data']['stock_items']
    org={(z['thscode'],z['range_days']):z.get('org_net_value') for z in listed('org')}
    allx=listed('all')
    iso=dt.date.fromisoformat(date).isoformat()
    for k in sorted({a['thscode'] for a in allx if (a['thscode'],a['range_days']) not in org}&set(codes)):
        x=get('org',k,['special','dragon-tiger-stock-institution','--thscode',k,'--date',iso])
        need(x['thscode']==k and x['trade_date']==iso,'INSTITUTION_BINDING')
        for t in x.get('item') or []:org[k,t['range_days']]=t.get('org_net_value')
    news={}
    for k in sorted(set(codes)&scope):
        n=get('notice',k,['news','notice-list','--limit','100','--thscode',k])
        t=get('timeline',k,['news','stock-timeline-list','--offset','first','--size','100','--thscode',k])
        news[k]=(n['items'],t['items'])
    return org,allx,news

def factors(cfg,date,codes,scope,cache,proof):
    fetch(cfg,date,codes,cache)
    org,allx,news=supplement(cfg,date,codes,scope,cache)
    day=dt.date.fromisoformat(date)
    def pages(prefix):
        items=[]
        for p in sorted(cache.glob(prefix+'_*.json')):
            d=read(p)['data']
            items.extend(d['item'])
        need(d['pagination']['total'] is None or len(items)==d['pagination']['total'],'COUNT_'+prefix)
        return items
    up,br,mon=map(pages,['up','break','monitor'])
    an={}
    for i in range(4):
        for a in read(cache/f'anomaly_{i+1}.json')['data']['item']:
            k=a['thscode'];need(k in codes[i*50:i*50+50] and k not in an,'ANOMALY_SCOPE');an[k]=a
    proof['fuyao']={p.stem:ref(p) for p in sorted(cache.glob('*.json'))}
    stats=read(cache/'stats.json')['data']
    proof['fuyao_counts']=dict(anomaly=len(an),requested=len(codes),up=len(up),broken=len(br),monitor=len(mon),
        seal_rate=stats['seal_rate'],stat_up=stats['limit_up_stock_count'],listed_rows=len(allx))
    out={}
    for k in codes:
        u=next((r for r in up if r['thscode']==k),{})
        b=next((r for r in br if r['thscode']==k),{})
        ms=[r for r in mon if r['thscode']==k]
        active=[r for r in ms if stamp_ms(r['start_date_ms']).date()<=day and (not r.get('end_date_ms') or day<=stamp_ms(r['end_date_ms']).date())]
        ls={a['range_days']:a for a in allx if a['thscode']==k}
        a=an.get(k,{})
        out[k]=dict(limit_up=int(bool(u)),limit_up_reason=u.get('limit_up_reason'),limit_streak=u.get('continue_day_text'),
          limit_break=int(bool(b)),open_times=(u or b).get('open_times'),seal_rate_market=stats['seal_rate'],
          anomaly_tag=a.get('tag_name','NO_MATCH'),keywords='、'.join(a.get('keyword_list') or []),
          anomaly_analysis=' '.join((a.get('analysis_content') or '').split('（免责声明')[0].split()),
          severe=int(any(r['monitor_type'] in (1,2) for r in active)),monitor_active='、'.join(r['monitor_label'] for r in active),
          monitor_period='|'.join(f"{r['monitor_label']} {stamp_ms(r['start_date_ms']).date()}~{stamp_ms(r['end_date_ms']).date() if r.get('end_date_ms') else '未注明'}" for r in ms),
          dragon_tiger=int(bool(ls)),board_days='|'.join(map(str,sorted(ls))),
          org_net_cny_1d=org.get((k,1)),org_net_cny_3d=org.get((k,3)),
          hot_money_net_cny_1d=ls.get(1,{}).get('hot_money_net_value'),hot_money_net_cny_3d=ls.get(3,{}).get('hot_money_net_value'))
    return out,news
