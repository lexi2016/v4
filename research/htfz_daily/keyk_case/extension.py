"""Consume the exact accepted single-symbol V4 archive and native tail."""
import json
from .source import CODE,ROOT,INPUT,RAW,Path,read,sha,fixture,days,bar,date


def later():
    bp=read(ROOT/'evidence/after.json')
    assert bp['freeze']==sha(ROOT/'evidence/frozen.json')
    assert read(ROOT/'evidence/frozen.json')['inputs']==sha(ROOT/'inputs.json')
    contract=read(fixture('candidate'))
    status=read(fixture('receipt'))
    latest=read(fixture('current'))['roles']['backtest']
    pointer=Path(latest['pointer_path'])
    assert sha(pointer)==latest['pointer_sha256'] and pointer.read_text(encoding='utf-8-sig').strip()==latest['target_path']
    assert contract['candidates']['backtest']==latest['target_path']==status['backtest']
    assert latest['target_sha256']==status['backtest_sha256']
    assert status['daily_product']['source_generation']==contract['generation_id']
    assert CODE in contract['daily_symbol_coverage']['accepted_target_codes']
    snap=contract['adjustment_snapshot']
    assert sha(snap['path'])==snap['sha256']
    # Read only this instrument's entry from the owner manifest.
    item=read(snap['path'])['symbols'][CODE]
    last=int(contract['target_date'])
    assert int(item['history_end_date'])==last and item['event_coverage_complete'] is True
    assert item['raw_resolution']=='ARCHIVE_PRIMARY_NATIVE_MISSING_AND_TAIL_V2'
    assert sorted(m['source_role'] for m in item['raw_files'])==['archive','native']
    dates=days(20220101,last)
    actions={int(x['ex_date']) for x in item['events'] if int(x['ex_date'])>=20220101}
    records={}
    for ref in sorted(item['raw_files'],key=lambda r:r['source_role']):
        p=Path(ref['path'])
        assert p.name.startswith(CODE+'.') and not p.is_symlink() and sha(p)==ref['sha256']
        prev=0
        for d,o,h,l,c,amount,v,_ in RAW.iter_unpack(p.read_bytes()):
            assert prev<d<=last
            prev=d
            if d>=20220101 and d not in records:
                records[d]=(o,h,l,c,v)
    assert set(records).issubset(dates) and max(records)==last
    bars=[]
    prev=0
    for d in dates:
        day=date.fromisoformat(str(d)).isoformat()
        o,h,l,c,v=records.get(d,(0,0,0,0,0))
        reset=not prev or any(prev<t<=d for t in actions)
        bars.append(bar(day,[a/100 for a in (o,h,l,c)],v,reset))
        prev=d if v else 0
    return bars
