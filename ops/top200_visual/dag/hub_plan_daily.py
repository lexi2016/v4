"""TOP200_HUB_RESEARCH: verify original A-only owners, publish premarket plan marker last."""
from a_daily_delta import *
FLAGS=dict(FLAGS,NO_CUTOVER_POLICY='ACTIVE')
import time
import hub_evening as dag
sys.path.insert(0,str(HUB/'runtime'))
import hub_receipts as receipts,w6_contract as c,v2_card_inputs as inputs,w8_morning as w8,hub_workflow as flow
IN=HUB/HUB.name/'inputs'
CAL_SHA='097ff7a35e55dc41a8bc205d4da64b91cd4bfc529c40e5459ce67c1871f4c54e'
EXTERNAL={'sweep','theme_heat_map','industry_stock_master','industry_vocabulary','issuer_events'}
NATIVE={'FUPAN_WATCHLIST':'a_d1_fupan_watchlist_pool','V4_PREMARKET':'a_d1_premarket_pool'}
def ts(day,hms):return dt.datetime.fromisoformat(day+'T'+hms+'+08:00')
def validate_clock(day,t,lo,hi):
    require(ts(day,lo)<=t<ts(day,hi),'outside live window')
HUB_RUNTIME=HUB/'runtime'
def verified_calendar_for_job():
    p=HUB_RUNTIME/'dualcore_hub_calendar_2026.json'
    require(sha(p)==CAL_SHA,'calendar drift')
    doc=load(p)
    return c.calendar(doc,c.fingerprint(doc),now())

def verified_calendar(axis):
    p=HUB_RUNTIME/'dualcore_hub_calendar_2026.json'
    require(sha(p)==CAL_SHA,'calendar drift')
    doc=load(p)
    require(c.calendar(doc,c.fingerprint(doc),now())==axis,'different sessions')
    return doc
def leg_refs(day,d1,pool,*,create=False):
    roles,info=w8.dual(pool,day,d1)
    require(not info['gap'] and len(roles['B1-60'])==5,'unverified dualcore')
    refs=info['refs'].copy()
    if info['zero']=='HUB_DERIVED_FROM_VERIFIED_B1_REGIME':
        base=safe(IN/(day+'.dualcore'))
        p=base/'OLD28_R1.csv';r=base/'OLD28_R1.receipt.json'
        if create:
            validate_clock(day,now(),'08:00:00','08:30:00')
            base.mkdir(exist_ok=True,mode=0o700)
            publish(p,b'ts_code\n')
        require(create or (p.is_file() and r.is_file()),'missing zero-leg evidence')
        if create and not r.exists():
            t=now();validate_clock(day,t,'08:00:00','08:30:00')
            doc=dict(**FLAGS,market='A',contract_id='OLD28_R1',status='BLOCKED_NON_R1',owner='TOP200_HUB_RESEARCH',
              provenance=info['zero'],market_regime=info['regime'],signal_date=d1,target_trade_date=day,
              artifact_sha256=sha(p),artifact_bytes=p.stat().st_size,row_count=0,observed_at=t.isoformat(),index_sha256=info['index']['sha256'])
            publish(r,wire(doc))
        zero=load(r)
        require(zero['index_sha256']==info['index']['sha256'] and zero['owner']=='TOP200_HUB_RESEARCH' and zero['provenance']==info['zero'] and zero['status']=='BLOCKED_NON_R1' and zero['row_count']==0 and zero['market_regime']==info['regime'],'wrong zero provenance')
        refs['OLD28_R1']=dict(artifact=ref(p),receipt=ref(r))
    require(set(refs)==set(inputs.POOL_ROLES[:2]),'unknown or missing leg')
    for k,r in refs.items():
        t=now();doc=receipts.owner_pair(r,k,day,t)
        require(receipts.leg_count_ok(doc,k,checked(r['artifact']).read_bytes()) and doc['market_regime']==info['regime'],'leg identity')
        require(set(inputs.external_pool(r,k,day,d1,t))==set(roles[k]),'member drift')
    return refs
def bind_legs(day,d1,pool,audit):
    validate_clock(day,now(),'08:00:00','08:30:00')
    a=load(audit)
    require(a['mode']=='NATURAL' and a['status']=='PASS' and a['day']==day and a['d1']==d1 and checked(a['index'])==pool/(day+'.v2_sources.json'),'unverified audit')
    legs=leg_refs(day,d1,pool,create=True)
    target=safe(IN/(day+'.v2_sources.json'))
    if not target.exists():
        publish(target,wire(dict(**FLAGS,owner='TOP200_HUB_RESEARCH',market='A',signal_date=d1,target_trade_date=day,checker=ref(audit),owner_index=a['index'],frozen_sources=dict(pools=legs))))
    read=load(target)
    require(read['target_trade_date']==day and read['signal_date']==d1 and read['frozen_sources']['pools']==legs,'handoff conflict')
    return ref(target)
def native(day,d1,role):
    root=DATA/'preselection_pools'/day.replace('-','')
    name=NATIVE[role]+'.json';doc=load(root/name)
    require(bool(doc['rows']),role+': '+str(doc.get('status'))+' '+str(doc.get('source_role')))
    r=dict(artifact=ref(root/name),receipt=ref(root/'receipts'/name))
    inputs.native_pool(r,role,day,d1,now())
    return r
def prepared(day,d1=None):
    # Follow the V2 owner's dated input and SHA256 receipt contract.
    y=day.replace('-','')
    home=safe(NS.parent/('V2_BUYABLE_CATALYST_'+y))
    p=home/'V2_PREPARED_EVIDENCE.json'
    mark=home/('TOP200_V2_BUYABLE_CATALYST_CARD_'+y+'_SHA256_RECEIPT.json')
    first=receipts.snapshot(mark,9_000_000);r=receipts.parse(first[0])
    raw,info=receipts.snapshot(p,9_000_000);data=receipts.parse(raw)
    require(r['task']=='TOP200-V2-REBUILD-ON-V4-CATALYST-BUYABLE-CARD' and r['trade_date']==day and
            r['signal_date']==data['signal_date'] and r['as_of']==data['as_of'] and r['failed_tests']==0,'V2 receipt role')
    scope=r['scope']
    require(scope['market']=='A' and scope['RESEARCH_ONLY'] is True and scope['FIT']==0 and
            all(scope[k] is False for k in ('orders_sent','production_allowed','buy_gate_updated')) and scope['redline_violations']==0,'V2 safety')
    require(r['inputs']==dict(bytes=len(raw),sha256=c.sha(raw)) and info[3]<=first[1][3] and receipts.within(first[1],now()),'late or unbound V2')
    manifest=r['source_files']['prepare_v2_inputs.py']
    producer=home/'prepare_v2_inputs.py'
    require(ref(producer)==dict(path=str(producer),bytes=manifest['bytes'],sha256=manifest['sha256']),'V2 preparer drift')
    axis=verified_calendar_for_job()
    require(day in axis and axis.index(day)>0,'prior session missing')
    prev_day=axis[axis.index(day)-1]
    require(d1 in (None,prev_day) and r['run_mode']==data['run_mode']
            and r['transition_mode']==data['transition_mode'] and not r['dry_run_preclose'],'wrong V2 mode')
    for name,desc in [('V2_EVALUATION.json',r['evaluation']),
                      ('TOP200_V2_BUYABLE_CATALYST_CARD_'+y+'.csv',r['delivery']['TOP200_V2_BUYABLE_CATALYST_CARD_'+y+'.csv'])]:
        raw_item,item_info=receipts.snapshot(home/name,9_000_000)
        require(w8.desc(raw_item)==desc and item_info[3]<=first[1][3],'V2 component drift')
    require(prev_day<day and data['signal_date']==prev_day,'bad V2 signal date')
    earliest=ts(prev_day,'16:30:00') if data.get('run_mode')=='TRANSITION_PREBUILD_BEFORE_1705' else ts(prev_day,'15:00:00')
    require(data['schema_version']==inputs.V2_SCHEMA and data['market']=='A' and data['trade_date']==day and earliest<=c.instant(data['as_of'])<=min(now(),ts(prev_day,'22:00:00')) and data['stocks'] and not {'auction','auction_rows','execution','fills','selection_manifest'}&data.keys(),'bad V2 payload')
    refs=dict(payload=ref(p),receipt=ref(mark),producer=ref(producer))
    require(refs['payload']['sha256']==c.sha(raw) and refs['receipt']['sha256']==c.sha(first[0]) and receipts.snapshot(mark,9_000_000)==first,'V2 changed')
    return data,refs
def check_sources(day,axis):
    d1=axis[axis.index(day)-1];issues={};pools={};prep=None
    for key in NATIVE:
        try:pools[key]=native(day,d1,key)
        except (ValueError,OSError,KeyError,TypeError) as e:issues[key]=str(e)[:180]
    try:
        inbox=IN/(day+'.v2_sources.json');index=load(inbox)
        require(index['signal_date']==d1 and index['target_trade_date']==day,'wrong source day')
        legs=index['frozen_sources']['pools']
        require(legs==leg_refs(day,d1,DATA/'preselection_pools'/day.replace('-','')),'leg replacement')
        pools.update(legs)
    except (ValueError,OSError,KeyError,TypeError) as e:issues['dualcore']=str(e)[:180]
    try:
        prep,up=prepared(day);external=prep['frozen_sources']
        require(prep['signal_date']==d1 and set(external)-{'pools'}==EXTERNAL,'V2 upstream roles')
        for k,r in external.get('pools',{}).items():require(pools.get(k)==r,'conflicting pool '+k)
        for k in EXTERNAL:
            for part in ('artifact','receipt'):checked(external[k][part])
    except (ValueError,OSError,KeyError,TypeError) as e:issues['V2']=str(e)[:180]
    if issues:return None,issues
    prep['frozen_sources']=dict(external,pools=pools)
    return (prep,up),{}
def generate(day,axis):
    validate_clock(day,now(),'08:30:00','08:34:45')
    calendar=verified_calendar(axis)
    planfile=IN/(day+'.plan.json');marker=planfile.with_suffix('.receipt.json')
    if marker.exists():
        with receipts.approved(IN,day,axis,now(),'issue'):return ref(marker)
    payload,issues=check_sources(day,axis)
    require(not issues,'missing owners '+json.dumps(issues,ensure_ascii=False))
    data,source=payload
    stamp=now();data['as_of']=stamp.isoformat()
    refs=data['frozen_sources'];sweep=refs['sweep']
    doc=receipts.owner_pair(sweep,'DOT_V5_SWEEP',day,stamp)
    # Verify the scan roster against the complete signed V4 eligible set as well.
    universe=doc['scanned_universe']
    codes=[r['ts_code'] for r in inputs.kit.csv_data(inputs.bound_bytes(universe),'universe',('ts_code',))]
    require(len(set(codes))==len(codes) and codes,'bad scan universe')
    roster=c.sha(('\n'.join(sorted(codes))+'\n').encode('ascii'))
    sig=load(checked(load(SRC/'signed_inputs'/(data['signal_date']+'.json'))['files']['receipt']))
    require(sig['date']==data['signal_date'] and sig['source_verified'] is True,'unbound independent A roster')
    admitted=load(checked(sig['source']))['daily_symbol_coverage']['accepted_target_codes']
    require(len(admitted)==sig['market_info']['universe_quote_rows'] and set(admitted)<=set(codes),'Dot missed V4 admitted codes')
    policies={k:inputs.sweep.POLICY_SHA256 for k in (inputs.sweep.UNLOCK,inputs.sweep.REDUCTION)}
    pins=[sweep['receipt']['sha256'],roster,policies]
    require(c.fingerprint(c.POLICY)==c.OWNER_ANCHORS['policy_sha256'],'policy drift')
    body=IN/(day+'.bound.premarket.json')
    if body.exists():
        old=load(body);require(c.instant(old['as_of'])<=stamp and old==dict(data,as_of=old['as_of']),'prepared drift')
        data=old
    plan=dict(**FLAGS,trade_date=day,market='A',mode='ISOLATED_OBSERVATION',schema_version=receipts.SCHEMA['plan'],
      policy_sha256=c.fingerprint(c.POLICY),calendar=calendar,calendar_sha256=c.fingerprint(calendar),dot_pins=pins,owner_source=source)
    raw=wire(data);plan['premarket']=dict(path=str(body),bytes=len(raw),sha256=c.sha(raw))
    with c.bind(day,axis,HUB/'runtime/observations'/(day+'.v2_sources.json'),pins,c.fingerprint(plan)):
        frozen=inputs.freeze(data)
        require(not frozen.excluded_sources and frozen.sweep_sha256 and set(frozen.pools)==set(inputs.POOL_ROLES),'incomplete V2 owners')
        require(set(dict(flow.control.hub.card.merged_stocks(data,frozen,stamp)))<=frozen.sweep_universe,'coverage missing')
    for r in source.values():checked(r)
    publish(body,raw)
    validate_clock(day,now(),'08:30:00','08:34:45')
    publish(planfile,c.wire(plan))
    t=now();validate_clock(day,t,'08:30:00','08:34:45')
    mark=dict(trade_date=day,market='A',schema_version=receipts.SCHEMA['plan'],observed_at=t.isoformat(),bytes=planfile.stat().st_size,sha256=sha(planfile))
    publish(marker,wire(mark))
    with receipts.approved(IN,day,axis,now(),'issue') as (current,_):require(current==plan,'plan readback')
    return ref(marker)
def preproduce_postclose(day,axis,t,out_root=None):
    target_in=IN if out_root is None else P(out_root)
    sig_index=SRC/'signed_inputs'/(day+'.json')
    if not sig_index.exists():return dict(state='WAITING_SIGNED_INPUT',day=day)
    pre_path=target_in/(day+'.preproduce_1715.json')
    payload=dict(**FLAGS,trade_date=day,market='A',mode='POSTCLOSE_PREPRODUCE_1715',live_threshold_written=False,observed_at=t.isoformat(),signed_index=ref(sig_index))
    publish(pre_path,wire(payload))
    return dict(state='POSTCLOSE_PREPRODUCED_1715',preproduce=ref(pre_path),live_threshold_written=False)
def evening_root():
    # The W6 inbox requires three independent legacy pins. Never shadow a W6 plan.
    return safe(IN/'v5-222')


def issue_evening(day,axis):
    require(day in axis and axis.index(day)>0,'not a target session')
    d1=axis[axis.index(day)-1]
    validate_clock(d1,now(),'18:30:00','22:00:01')
    calendar=verified_calendar(axis)
    evening_root().mkdir(mode=0o700,exist_ok=True)
    planfile=evening_root()/(day+'.plan.json');marker=planfile.with_suffix('.receipt.json')
    if marker.exists():
        verify_evening(day,d1,now())
        return ref(marker)
    data,source=prepared(day,d1)
    require(data['run_mode']=='SCHEDULED_POSTCLOSE_PREBUILD' and not data['transition_mode']
            and data['coverages']['upstream_ready'] and not data['coverages']['dry_run_preclose']
            and ts(d1,'19:00:00')<=c.instant(data['as_of'])<=ts(d1,'19:30:59'),
            'not a formal V2 refresh')
    refs,universe,red,missing=dag.read_sweep(day,d1,now(),HUB)
    require(c.fingerprint(c.POLICY)==c.OWNER_ANCHORS['policy_sha256'],'policy drift')
    roster={w8.check_code(x['ts_code'])[:6] for x in data['stocks']}
    require(len(roster)==len(data['stocks']) and roster<=universe,'V5 coverage gap on V2')
    pool=data['frozen_sources']['pools']['V4_PREMARKET']
    root=DATA/'preselection_pools'/day.replace('-','')
    require(checked(pool['artifact'])==root/'a_d1_premarket_pool.json'
            and checked(pool['receipt'])==root/'receipts/a_d1_premarket_pool.json'
            and load(checked(pool['receipt']))['artifact_sha256']==pool['artifact']['sha256'],
            'replaced V4 source')
    veto=sorted(red & universe)
    research_gate=dict(scope='RESEARCH_ONLY',execution_eligible=False,coverage=len(universe),
                       vetoed_codes=veto,missing_v5_sources=missing,
                       card_rows=load(checked(source['receipt']))['counts']['card'],
                       legacy_three_table_authority='NOT_GRANTED')
    for stock in data['stocks']:
        if stock['ts_code'][:6] in red:
            stock['risk_veto']=True
    # Do not advance the card's data clock or synthesize the legacy three Dot pins.
    data['frozen_sources']['sweep']=refs
    data['research_gate']=research_gate
    body=evening_root()/(day+'.bound.premarket.json')
    publish(body,wire(data))
    gate=dag.sign_gate(evening_root(),day,'evening_gate',dict(research_gate,source=source,v5=refs,
        premarket=ref(body),as_of=data['as_of']),[
        f"Signal {d1}    /    V2 {len(roster)}    /    V5 coverage {len(universe)}",
        f"Red flags {len(veto)}    /    Card rows {research_gate['card_rows']}",
        f"Unavailable sources {len(missing)}    /    Overnight check pending",
        "V5 SHA-256   "+refs['artifact']['sha256'][:26]])
    plan=dict(**FLAGS,trade_date=day,signal_date=d1,market='A',mode='W8_V5_222_RESEARCH_ONLY',strict_plan_authority=False,
              consumer_contract='hub.w8.v5_222.plan.v1',
              issuance_mode='EVENING_2000_OFFICIAL',issued_on_signal_date=d1,
              overnight_delta_status='PENDING_0830_INCREMENTAL_CHECK',
              schema_version=receipts.SCHEMA['plan'],policy_sha256=c.fingerprint(c.POLICY),
              calendar=calendar,calendar_sha256=c.fingerprint(calendar),
              dot_pins=[refs['receipt']['sha256']],owner_source=source,premarket=ref(body),
              v5_sweep=refs,gate=gate,review_codes=sorted(universe),research_gate=research_gate)
    validate_clock(d1,now(),'18:30:00','22:00:01')
    publish(planfile,c.wire(plan))
    t=now();validate_clock(d1,t,'18:30:00','22:00:01')
    mark=dict(trade_date=day,market='A',schema_version=receipts.SCHEMA['plan'],
              observed_at=t.isoformat(),bytes=planfile.stat().st_size,sha256=sha(planfile))
    publish(marker,wire(mark))
    require(verify_evening(day,d1,now())==plan,'evening plan readback')
    return ref(marker)


def verify_evening(day,d1,stamp):
    path=evening_root()/(day+'.plan.json')
    plan,_,when=receipts.pair(path,'plan',day,stamp)
    require(plan['consumer_contract']=='hub.w8.v5_222.plan.v1' and plan['strict_plan_authority'] is False
            and plan['mode']=='W8_V5_222_RESEARCH_ONLY','W8 contract')
    require(plan['issuance_mode']=='EVENING_2000_OFFICIAL' and plan['signal_date']==d1
            and ts(d1,'18:30:00')<=when<=ts(d1,'22:00:00')
            and plan['calendar_sha256']==c.fingerprint(plan['calendar'])
            and plan['policy_sha256']==c.fingerprint(c.POLICY),'wrong evening plan')
    require(checked(plan['premarket'])==evening_root()/(day+'.bound.premarket.json')
            and checked(plan['gate'])==evening_root()/(day+'.evening_gate.receipt.json'),'bad plan evidence')
    gate=load(checked(plan['gate']))
    for key in ('audit','board'):
        require(checked(gate[key]).parent==evening_root(),'gate path')
    audit=load(checked(gate['audit']))
    body=load(checked(plan['premarket']))
    require(audit['premarket']==plan['premarket'] and audit['v5']==plan['v5_sweep']
            and audit['vetoed_codes']==plan['research_gate']['vetoed_codes']
            and body['research_gate']==plan['research_gate']
            and body['frozen_sources']['sweep']==plan['v5_sweep']
            and plan['dot_pins']==[plan['v5_sweep']['receipt']['sha256']]
            and body['as_of']==audit['as_of'] and ts(d1,'19:00:00')<=c.instant(body['as_of'])<=when,
            'gate binding')
    signed=load(checked(plan['v5_sweep']['artifact']))
    require(sorted(dag.code6(row['code']) for row in signed['notices_rows'])==plan['review_codes'],
            'V5 roster drift')
    return plan


def review_overnight(day,d1,stamp,preview=False):
    validate_clock(day,stamp,*(['08:25:00','08:30:00'] if preview else ['08:30:00','08:34:45']))
    plan=verify_evening(day,d1,stamp)
    path=evening_root()/(day+'.plan.json')
    pin,hits=dag.incremental(HUB,day,stamp,set(plan['review_codes']))
    delta=sorted(set(hits)-set(plan['research_gate']['vetoed_codes']))
    state='OVERNIGHT_BLACK_SWAN_PATCH_PUBLISHED' if delta else 'REUSED_EVENING_PLAN_NO_OVERNIGHT_VETO'
    if preview:
        state='PREVIEW_0825'
    phase='overnight_preview' if preview else 'overnight_patch' if delta else 'overnight_check'
    effective=sorted(set(plan['research_gate']['vetoed_codes']) | set(delta))
    facts=dict(plan_sha256=sha(path),ann_receipt=pin,state=state,vetoed_codes=delta,flags=hits,
               effective_vetoed_codes=effective,consumer_rule='READ_WITH_EVENING_PLAN',
               applied_to_production=False)
    marker=dag.sign_gate(evening_root(),day,phase,facts,[
        "Verified V5 08:20    /    " + state, f"New vetoes {len(delta)}",
        "Plan SHA-256    "+facts['plan_sha256'][:30]])
    return dict(state=state,marker=ref(path.with_suffix('.receipt.json')),review=marker,vetoed_codes=delta)


def morning_incremental(day,axis):
    require(axis.index(day)>0,'no prior session')
    return review_overnight(day,axis[axis.index(day)-1],now())


def scheduled():
    t=now();day=t.date().isoformat();axis=verified_calendar_for_job();hhmm=t.strftime('%H%M')
    if day in axis and '1830'<=hhmm<='2200':
        idx=axis.index(day)
        require(idx+1<len(axis),'next session outside calendar')
        with lock(IN/'.dualcore-plan.lock'):
            return dict(state='EVENING_PLAN_PUBLISHED',marker=issue_evening(axis[idx+1],axis))
    if day not in axis or not '0830'<=hhmm<='0834':return dict(state='NOT_DUE')
    with lock(IN/'.dualcore-plan.lock'):
        last=''
        while now()<ts(day,'08:34:40'):
            try:return morning_incremental(day,axis)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                reason=str(exc)[:1000]
                if reason!=last:emit(dict(state='WAITING_OWNER',reason=reason));last=reason
                time.sleep(2)
        raise RuntimeError('STRICT_PLAN_NOT_PUBLISHED: '+last)
if __name__=='__main__':
    require(sys.argv[1:]==['--scheduled'],'schedule only')
    emit(scheduled())
