"""Consume completed owner artifacts, never call a model or write a formal roster."""
import csv, hashlib, importlib.util, io, json, math, os, re, sys
from pathlib import Path

HERE=Path(__file__).absolute().parent
sha=lambda b:hashlib.sha256(b).hexdigest()
def check(ok, reason):
    if not ok: raise ValueError(reason)

def raw(path,pin,limit=4*1024**2):
    check(path.is_absolute() and '..' not in path.parts and path.resolve(strict=True)==path and path.is_file(),'PATH')
    s=path.stat()
    check(s.st_size<=limit and s.st_uid==os.getuid() and s.st_nlink==1 and not s.st_mode & 0o022,'UNSAFE')
    b=path.read_bytes()
    check(s==path.stat() and sha(b)==pin,'SHA')
    return b

ENGINE='ceec8a908daf3b24e3761342b748291dccd617e53d05a15fd37ab2a790b02046'
api={}
exec(compile(raw(HERE/'five.py',ENGINE),'five.py','exec'),api)
IDS,FLAGS=api['IDS'],api['FLAGS']
def csvrows(b):return list(csv.DictReader(io.StringIO(b.decode('utf-8-sig'))))
def wire(d):return json.dumps(d,sort_keys=True,ensure_ascii=False,allow_nan=False,indent=2).encode()+b'\n'
def unique(seq):
    codes=[x['ts_code'] for x in seq]
    check(len(set(codes))==len(codes),'DUPLICATE')
    return codes
def code_check(c):
    check(re.fullmatch(r'(?:(?:60[0-9]|68[89])[0-9]{3}\.SH|(?:00[0-9]|30[01])[0-9]{3}\.SZ|(?:920|[48][0-9]{2})[0-9]{3}\.BJ)',c),'A_CODE')
    return c

class Archive:
    def __init__(self,root,pin):
        self.root=root
        self.refs=json.loads(raw(root/'SHA256_MANIFEST.json',pin))
    def load(self,relative):
        ref=self.refs[relative]
        b=raw(self.root/relative,ref['sha256'])
        check(len(b)==ref['bytes'],'LENGTH')
        return json.loads(b)

def scoped(doc,scope):
    check(all(type(doc[k]) is type(v) and doc[k]==v for k,v in (scope|FLAGS).items()),'SCOPE')
    return doc

def inputs(roots,pins,day,target,generation):
    check(re.fullmatch('[0-9]{8}',day) and re.fullmatch('[0-9]{8}',target) and day<target and
          re.fullmatch('[a-f0-9]{64}',generation),'DATE_OR_GENERATION')
    root,supp,ht=roots
    base=Archive(root/'交付',pins['primary'])
    scope=dict(market='A',signal_date=day,target_date=target,generation=generation)
    folder='preselection_pools/'+target+'/'
    registry=scoped(base.load(folder+'registry.json'),scope)
    proof=base.load('核验依据.json')
    check(registry['mode']==proof['mode']=='SHADOW' and proof['generation']==generation and proof['source_date']==day
          and proof['target_date']==target and proof['formal_release'] is False and proof['fit']==0,'UNBOUND_REGISTRY')
    def artifact(path):
        ref=proof['evidence'][path.name]
        b=raw(path,ref['sha256'])
        check(len(b)==ref['bytes'],'ARTIFACT_LENGTH')
        return b
    evidence=root/'evidence'
    projection=json.loads(artifact(evidence/'D/projection.receipt.json'))
    iso=projection['date']
    check(iso.replace('-','')==day and projection['generation']==generation and projection['FIT']==0 and
          projection['status']==proof['panel_status'] and projection['status'] in ('PARTIAL','READY'),'PANEL')
    info=projection['market_info']
    check(info['trade_date']==iso and info['universe_quote_rows']>0 and projection['factor_exclusions']>=0,'COVERAGE')
    def lane(name):
        doc=scoped(base.load(folder+name+'.json'),scope)
        receipt=scoped(base.load(folder+'receipts/'+name+'.json'),scope)
        check([x for x in registry['registry'] if x['pool_id']==name]==[receipt] and
              receipt['sha256']==base.refs[folder+name+'.json']['sha256'] and
              receipt['pool_id']==doc['pool_id']==name and receipt['source_sha256']==doc['source_sha256'] and
              receipt['status']==doc['status'] and receipt['count']==(None if doc['status']=='NOT_RUN' else len(doc['rows'])) and
              doc['mode']==receipt['mode']=='SHADOW' and doc['trade_date']==target,'LANE_RECEIPT')
        check(all(x['rank']==i and x['signal_date']==day and x['target_date']==target
                  for i,x in enumerate(doc['rows'],1)),'STALE_ROWS')
        unique(doc['rows'])
        return doc
    def one(i):
        name=IDS[i]
        doc=lane(name)
        detail=dict(original=doc['status'],original_hits=None if doc['status']=='NOT_RUN' else len(doc['rows']),
                    reason=doc['reason'],original_codes=unique(doc['rows']),source_sha256=doc['source_sha256'])
        if i==3:
            # A single-stock history or an outer-only unlock can never qualify.
            check(doc['status']=='NOT_RUN','ASTRA_OWNER_DUAL_UNLOCK_PROOF_REQUIRED')
            return dict(**detail,count=None,rows=[],status='NOT_RUN',missing='T0、Tk 双解锁原版及 252 日相对强度、历史评分中位数待验')
        if i in (1,2):
            extra=Archive(supp/'交付',pins['supplement'])
            summary=scoped(extra.load('观察回执.json'),scope)
            check(summary['panel_status']==projection['status'] and summary['mode']=='OBSERVATION_ONLY','SUPPLEMENT')
            key=('OLD28' if i==1 else '真193')
            ob=scoped(extra.load('独立观察池/'+key+'.json'),scope)
            check(ob['pool_id']==key+'_OBS' and ob['mode']=='OBSERVATION_ONLY' and ob['panel_status']==summary['panel_status']
                  and ob['original_status']==doc['status'] and ob['original_hits']==len(doc['rows'])
                  and ob['count']==len(ob['rows']),'OBSERVATION')
            rows=ob['rows']
            check(all(r['position']==n for n,r in enumerate(rows,1)),'ORDER')
            detail.update(source_sha256=ob['source_sha256'],original_sha256=doc['source_sha256'],ordering=ob['ordering'])
            if i==1:
                above,valid=info['above_ma60'],info['breadth_valid']
                check(0<=above<=valid and valid>0 and abs(above/valid-info['breadth'])<1e-10,'BREADTH')
                regime=info['market_regime']
                check((above*5<valid)==(regime=='R1') and regime==summary['actual_regime']==ob['actual_market_regime']
                      and (regime=='R1')==(doc['status']!='BLOCKED_NON_R1'),'REGIME')
                scores=csvrows(raw(supp/'evidence/old28_r1_scores.csv',ob['source_sha256']))
                check(len(scores)==summary['old28_ranked'] and all(math.isfinite(float(v['raw_score'])) and
                      v['trade_date']==iso and int(v['rank_in_pool'])==n for n,v in enumerate(scores,1)),'SCORE_SCOPE')
                check(scores==sorted(scores,key=lambda v:(-float(v['raw_score']),v['ts_code'])) and
                      unique(scores)[:5]==unique(rows) and all(float(v['raw_score'])==r['raw_score'] for v,r in zip(scores,rows)),'SCORE_ORDER')
                detail.update(regime=regime,above=above,valid=valid,active=above*5<valid,scored=len(scores))
            else:
                boolean=json.loads(artifact(evidence/'boolean_receipt.json'))
                fresh=artifact(evidence/'193_fresh.csv')
                check(sha(fresh)==ob['source_sha256'] and boolean['signal']==iso and boolean['FIT']==0
                      and boolean['raw_hits']==len(doc['rows']),'TRUE193')
                items=csvrows(fresh)
                check(unique(items)==unique(rows) and all(v['first']==v['XGBAS']=='True' and v['prior_XGBAS']=='False'
                      and v['miss']==r['reason'] and v['XG'] in ('True','False') for v,r in zip(items,rows,strict=True)),'FIRST_ONLY')
                check([v['ts_code'] for v in items if v['XG']=='True']==detail['original_codes'],'STRICT_HITS')
                detail.update(strict=detail['original_codes'],evaluated=boolean['rows'])
        else:
            rows=doc['rows']
            quotes=json.loads(artifact(evidence/'quotes.json'))
            check(quotes['generation']==generation and quotes['date']==day,'QUOTES')
            if i==0:
                scores=artifact(evidence/'dual/b1_60_scores.csv')
                check(sha(scores)==doc['source_sha256'],'B1_SOURCE')
                pool=csvrows(scores)
                check(all(v['signal_date']==iso for v in pool),'SIGNAL_DATE')
                valid=[v for v in pool if v['edge20_pass']=='True' and v['final_score']]
                check(all(math.isfinite(float(v['final_score'])) for v in valid),'BAD_SCORE')
                final=sorted(valid,key=lambda v:(-float(v['final_score']),v['ts_code']))
                check(unique(final)[:5]==unique(rows) and all(v==r['original'] for v,r in zip(final,rows)),'FINAL_TOP')
                detail.update(ordering='EDGE20 通过，最终有效分降序，同分按代码',eligible=len(valid))
            else:
                owner=json.loads(artifact(ht/'closeout.json'))
                wl=artifact(ht/('HTFZ_LIVE_WATCHLIST_'+target+'.csv'))
                check(owner['source'][day]['generation_id']==generation and sha(wl)==doc['source_sha256']
                      and owner['B']['frozen']==len(rows)==min(10,owner['B']['pass']) and
                      csvrows(wl)==[r['original']for r in rows] and all(r['original']['路线']=='B' for r in rows),'B_OWNER')
                detail.update(ordering='原主控关键 K 缩量回调冻结顺序',screened=owner['B']['pass'])
        result=[]
        for n,row in enumerate(rows,1):
            code=code_check(row['ts_code'])
            q=row if i in (1,2) else quotes['quotes'][code]
            w,y,ret=(q['white'],q['yellow'],q['pct']) if i in (1,2) else (q['W'],q['Y'],q['ret'])
            check(q['name']==row['name'] and q['close']==row['close'] and all(math.isfinite(z) for z in (w,y,q['close'],ret)) and y>0,'QUOTE_ID')
            st=q.get('st')
            check(st is None or type(st) is bool,'RISK')
            risk=[]
            if st is not False:risk.append('风险警示股' if st else 'ST 状态待核')
            if w<y:risk.append('空头结构·禁低吸')
            if ret>=4 or q['close']/y>1.15:risk.append('防追高')
            risk.append('S1 未核·隔离')
            result.append(dict(ts_code=code,name=row['name'],position=n,market='A',st=st,warning='，'.join(risk),
               basis=row.get('basis',row.get('reason')),close=q['close'],white=w,yellow=y,pct=ret,
               score=row.get('raw_score'),s1='UNKNOWN',stage_selection_eligible=False,trade_signal=False))
        return dict(**detail,count=len(result),rows=result,status='PREVIEW' if result else 'VERIFIED_EMPTY')
    groups={}
    for i,key in enumerate(IDS):
        try:groups[key]=one(i)
        except (ValueError, TypeError, KeyError, IndexError, OSError, csv.Error, AttributeError, OverflowError, RecursionError) as exc:
            groups[key]=dict(count=None,original_hits=None,status='ISOLATED',reason=type(exc).__name__+':'+str(exc)[:60] if type(exc) is ValueError else type(exc).__name__,rows=[])
    return dict(**scope,**FLAGS,mode='OFFLINE_REPLAY',panel_status=projection['status'],coverage=info['universe_quote_rows'],
                missing=projection['factor_exclusions'],groups=groups,stage_selection_eligible=False,NO_CUTOVER_POLICY='ACTIVE')

def summarize(batch,formal,source,publication):
    check(len(formal)==len(set(formal)) and re.fullmatch('[a-f0-9]{64}',source) and
          re.fullmatch('[a-f0-9]{64}',publication),'FORMAL_SOURCE')
    index={}
    groups=batch['groups']
    for key,v in groups.items():
        for item in v['rows']:
            code=code_check(item['ts_code'])
            current=index.setdefault(code,dict(ts_code=code,name=item['name'],sources=[],st=item['st'],risks=[]))
            check(current['name']==item['name'] and current['st'] is item['st'],'CROSS_SOURCE_CONFLICT')
            current['sources'].append(key)
            current['risks'].append(item['warning'])
    joint,union=api['groups']([groups[key] for key in IDS])
    overlap=[r for r in union if r['ts_code'] in formal]
    for c in formal:
        v=index.setdefault(code_check(c),dict(ts_code=c,name='名称待同代核验',sources=[],risks=['风险状态待核'],st=None))
        v['sources'].append('V192')
    for item in index.values():
        item['risks']='，'.join(dict.fromkeys(s for line in item['risks'] for s in line.split('，')))
    return batch|dict(formal_sha256=source,formal_publication=publication,formal_count=len(formal),
            observation_count=len(union),no_st_count=sum(r['st'] is False for r in union),
            five_complete=all(v['count'] is not None for v in groups.values()),
            joint_known=unique(joint),formal_overlap=unique(overlap),union_for_audit=list(index.values()),
            order='按原池顺序，仅在汇总按完整证券代码去重。重复来源不构成独立确认。')

def table(rows,fields):
    buff=io.StringIO(newline='')
    w=csv.writer(buff)
    w.writerow(list(fields))
    for v in rows:
        def cell(k):
            x=v.get(k)
            if isinstance(x,list):x=' / '.join(x)
            if isinstance(x,str) and x.lstrip().startswith(('=','+','-','@')):x="'"+x
            return x
        w.writerow([cell(k) for k in fields.values()])
    return buff.getvalue().encode('utf-8-sig')

def files(report):
    result={}
    groups=report['groups']
    all_rows=[]
    def txt(name,items):
        if not items:return
        codes=unique(items)
        check(len({s[:6] for s in codes})==len(codes),'CODE_COLLISION')
        data=api['encode'](items)
        check(data==b''.join((code_check(c)[:6]+'\r\n').encode('ascii')for c in codes),'TXT')
        result[name+'.txt']=data
    for i,name in enumerate(IDS,1):
        info=groups[name]
        rows=info['rows']
        key=f'{i:02}_{name}'
        if i==2:key='02_OLD28观察'
        if i==3:key='03_真193首次触发'
        if i==3:txt('03_真193剔除ST', [r for r in rows if r['st'] is False])
        txt(key,rows)
        result[key+'.json']=wire({k:v for k,v in report.items() if k in ('market','signal_date','target_date','generation','panel_status','mode','stage_selection_eligible',*FLAGS)}|dict(pool_id=name,**info))
        for row in rows:all_rows.append(dict(row,pool=name,source_sha=info['source_sha256'],day=report['signal_date'],target=report['target_date']))
    joint,union=api['groups']([groups[k] for k in IDS])
    txt('06_已核观察去重',union)
    txt('07_已核观察剔除ST',[r for r in union if r['st'] is False])
    txt('08_观察池共同命中',joint)
    fields={'代码':'ts_code','名称':'name','来源':'sources','风险':'risks'}
    result['全来源核对.csv']=table(report['union_for_audit'],fields)
    hits=[r for r in report['union_for_audit'] if r['ts_code'] in report['formal_overlap']]
    if hits:result['V192与观察池交集.csv']=table(hits,fields)
    result['逐股明细.csv']=table(all_rows,{'信号日':'day','观察日':'target','池':'pool','原序':'position','代码':'ts_code','名称':'name','依据或缺项':'basis','风险':'warning','白线':'white','黄线':'yellow','涨幅%':'pct','来源摘要':'source_sha'})
    result['观察回执.json']=wire(report)
    result['SHA256_MANIFEST.json']=wire({n:dict(sha256=sha(b),bytes=len(b)) for n,b in result.items()})
    return result

def persist(report,root):
    import tempfile
    payload=files(report)
    key=sha(payload['SHA256_MANIFEST.json'])
    folder=root/report['target_date']
    check(root.is_absolute() and root.resolve()==root and folder.resolve()==folder,'OUTPUT_PATH')
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    target=folder/key
    if not target.exists():
        temp=Path(tempfile.mkdtemp(prefix='.pending-',dir=folder))
        for name,data in payload.items():
            with (temp/name).open('xb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
                os.fchmod(f.fileno(),0o400)
            raw(temp/name,sha(data))
        try:temp.rename(target)
        except OSError:
            if not target.is_dir():raise
    check(target.resolve()==target and {p.name for p in target.iterdir()}==set(payload),'OUTPUT_DRIFT')
    for name,data in payload.items():raw(target/name,sha(data))
    return target
