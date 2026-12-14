"""A-share receipt consumer for isolated replay using immutable owner outputs.
No scheduler entry, model invocation, broker integration, or formal publication.
"""
from datetime import datetime, timezone, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
from reconcile import check, raw, inputs, summarize, persist, wire, sha, FLAGS

BJT=timezone(timedelta(hours=8))


def on_ready(cal, proof, sources, pins, official, output, model_pins):
    """The caller must supply verified receipt pins. Only replay is enabled here."""
    check(proof['market']=='A' and proof['scope']=='OFFLINE_REPLAY' and proof['calendar']==cal.sha256,'REPLAY_REQUIRED')
    signal=proof['signal']
    session=cal.session('A',signal)
    check(session is not None,'NON_SESSION')
    target=cal.next_session('A',signal).date
    check(proof['target']==target and proof['paired']>0 and proof['excluded']>=0,'UNPAIRED')
    date=signal.replace('-','')
    t=target.replace('-','')
    gen=proof['generation']
    check(all(re.fullmatch('[0-9a-f]{64}',h) for h in [gen,*pins.values(),*model_pins.values()]),'PINS')
    check(set(model_pins)=={'B1-60','OLD28_R1','真193','航天发展B'} and set(pins)=={'primary','supplement'},'SCOPE')
    check(official['execution_mode']=='PREPARED_D1' and official['trade_date']==target
          and official['payload']['calendar_sha256']==cal.sha256,'FORMAL_DATE')
    pool=official['payload']['pools']['a_share_main_pool']
    src=pool['source_binding']
    check(src['role']=='A_SHARE_V192_PREMARKET_POOL_V3' and src['signal_date']==signal and pool['market']=='A'
          and pool['status']=='READY' and all(r['target_date']==t and r['signal_date']==date and r['market']=='A'
          and all(r[k] is False for k in ('orders_sent','buy_gate_updated','production_allowed')) for r in pool['rows']),'OWNER')
    check(output.resolve()==output and output.is_absolute(),'DESTINATION')
    key=sha(wire(dict(day=date,target=t,market='A',gen=gen,model_pins=model_pins,pins=pins,coverage=proof['paired'],
                      excluded=proof['excluded'],publication=official['publication_id'],source=src['source_sha256'])))
    receipts=output/'receipts'
    check(receipts.resolve()==receipts,'RECEIPTS')
    receipts.mkdir(mode=0o700,parents=True,exist_ok=True)
    witness=receipts/(key+'.json')
    with (receipts/(key+'.lock')).open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if witness.exists():
            check(witness.is_file() and witness.resolve()==witness and witness.stat().st_size<4096,'CACHE_PATH')
            old=json.loads(witness.read_bytes())
            check(old['key']==key and re.fullmatch('[a-f0-9]{64}',old['manifest']),'CACHE_KEY')
            path=output/t/old['manifest']
            refs=json.loads(raw(path/'SHA256_MANIFEST.json',old['manifest']))
            for name,ref in refs.items():
                check(Path(name).name==name and len(raw(path/name,ref['sha256']))==ref['bytes'],'OUTPUT_DRIFT')
            return 'REUSED_OFFLINE',path
        report=inputs(sources,pins,date,t,gen)
        check(report['coverage']==proof['paired'] and report['missing']==proof['excluded'],'PANEL_COUNT')
        for name,pin in model_pins.items():
            group=report['groups'][name]
            check(group['count'] is None or group['source_sha256']==pin,'FROZEN_OUTPUT')
        report=summarize(report,[r['symbol'] for r in pool['rows']],src['source_sha256'],official['publication_id'])
        path=persist(report,output)
        if any(v['status']=='ISOLATED' for v in report['groups'].values()):
            return 'PARTIAL_NO_CACHE',path
        record=wire(dict(key=key,manifest=path.name,mode='OFFLINE_REPLAY',recorded=datetime.now(BJT).isoformat(),**FLAGS))
        temp=receipts/(key+'.'+str(os.getpid())+'.tmp')
        with temp.open('xb') as f:
            f.write(record)
            f.flush()
            os.fsync(f.fileno())
        os.link(temp,witness)
        temp.unlink()
        check(witness.read_bytes()==record,'CACHE_RECEIPT')
        return 'VERIFIED_OFFLINE',path
