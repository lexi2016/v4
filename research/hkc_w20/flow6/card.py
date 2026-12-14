"""Freeze research picks before the HK057 stage. Evidence gaps remove the row."""
if not __debug__:raise RuntimeError('checks required')

def ipo_check(w,selected):
    from funnel import radar
    import hk_premarket_independent_merger as hk
    path=radar.APP/'app/hk059_ipo_v2/lockup_source_config.json'
    codes={c[3:] for c in selected}
    rows,proof=hk.load_lockup_sources(path,w.previous,codes)
    assert proof['status']=='SEALED_SOURCES_OK'
    conflicts={x['code'] for x in proof['dual_source_date_conflicts']}
    return {c:dict(**hk.lockup_decision(w.target,rows.get(c),True),
                   known_asof=rows.get(c,{}).get('known_asof_date'),conflict=c in conflicts,
                   config_sha=proof['config']['sha256']) for c in sorted(codes)}

def build(screen,facts,cutoff,kind,ipo):
    records=facts['cards']
    assert sorted('HK.'+c for c in records)==sorted(screen['selected']) and len(records)<=35
    passed=[]
    for item in screen['rows']:
        if item['code'] not in screen['selected']:continue
        rec=records[item['code'][3:]]
        lock=ipo[item['code'][3:]]
        if lock['conflict'] or lock['lockup_cliff_flag']!='CLEAR' or rec['reasons']:continue
        assert rec['earnings'] and all(rec['earnings'][x] for x in ('url','page','value','basis','unit','sha','publish_time'))
        assert all(e['publish_time']<cutoff and 'hybrid_score' in e for e in rec['events'])
        assert item['liquid'] and not item['reasons'] and item['signal'] in ['LOW','TREND']
        passed.append(dict(**item,lockup=lock,**{k:v for k,v in rec.items() if k!='reasons'}))
    a=[r for r in passed if r['catalysts']]
    a.sort(key=lambda r:(-max(x['hybrid_score'] for x in r['events'] if x['topic']=='positive'),r['rank']))
    watch=[dict(tier='A',**r) for r in a[:8]]
    for signal in ('LOW','TREND'):
        pure=[r for r in passed if not r['catalysts'] and r['signal']==signal]
        watch.extend(dict(tier='B',**r) for r in pure[:5])
    assert len(watch)<=18 and len({r['code'] for r in watch})==len(watch)
    return dict(day=screen['day'],universe_date=screen['universe_date'],cutoff=cutoff,kind=kind,
         RESEARCH_ONLY=True,production_allowed=False,orders_sent=False,FIT=0,watch=watch)
