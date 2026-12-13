"""Compare the real Main entry and in-memory candidate, using only private fixtures."""
import io
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch, Mock
import chain
from caller_candidate import candidate
from ops import run_v4_macos_scheduler_daemon as daemon, run_v4_macos_scheduler_due as due

BASE_CASES = ('eligible','manual','dry','repair','wrong_root','wrong_identity','bad_pin')
STUBS = {
    'frozen': {'status':'FROZEN','legs':{'B1-60':'d'*64,'OLD28_R1':'e'*64},'owner_sources':{'bytes':47,'sha256':'c'*64}},
    'empty_success': {'status':'FROZEN'},
    'wrong_partial': {'status':'PARTIAL','legs':{'B1-60':'d'*64,'OLD28_R1':'e'*64},'owner_sources':{'bytes':47,'sha256':'c'*64}},
    'partial': {'status':'PARTIAL','legs':{'B1-60':'d'*64,'OLD28_R1':'BLOCKED_NON_R1'},'owner_sources':{'bytes':47,'sha256':'c'*64}},
    'holiday': {'status':'NOOP_NON_TRADING_DAY'},
    'late': {'status':'NOT_DUE'},
    'claim': {'status':'ALREADY_CLAIMED'},
    'missing': {'status':'UPSTREAM_POOL_MISSING'},
    'unexpected': {'status':'MAYBE'},
    'malformed': None,
    'prior_failure': {'status':'CANNOT_CONFIRM'},
}

def prepare(case,stack,env,signer,ledger):
    if case in STUBS:
        stack.enter_context(patch.object(signer,'issue',return_value=STUBS[case]))
    if case=='expire_after_dispatch':
        stack.enter_context(patch.object(ledger.ExecutionLedger,'validate_scheduler_lane',
                            side_effect=[None,None,ledger.SchedulerLaneExpired('EXPIRED')]))

def verify(case,rc,msg,root,stream,invoke,emitted):
    assert len(stream.splitlines())==1 and len(stream.encode())<65536
    assert emitted==(case=='eligible')
    assert invoke.call_count==int(case!='wrong_identity')
    fail=case in ('wrong_root','bad_pin','eligible','wrong_identity','missing','claim',
                  'unexpected','malformed','prior_failure','empty_success','wrong_partial')
    normal={'dry':'DRY_RUN_SELECTED','holiday':'NON_TRADING_DAY','late':'EXPIRED','expire_after_dispatch':'EXPIRED'}
    assert rc==int(fail) and msg['status']==('FAILED' if fail else normal.get(case,'SUCCEEDED'))
    part=msg.get('dualcore_freeze',{})
    if case in ('manual','dry','repair','wrong_identity'):
        assert not part and 'dispatch_status' not in msg
    elif case=='prior_failure':
        assert msg['dispatch_status']=='FAILED' and msg['failure_class']=='ORIGINAL' and msg['reason']=='DISPATCH'
    else:
        assert msg['dispatch_status']=='SUCCEEDED'
        if fail:
            reason='INCOMPLETE_SIGNER_RESULT' if case in ('wrong_partial','empty_success') else part['status']
            assert msg['failure_class']=='DUALCORE_UNCONFIRMED' and msg['reason']=='DUALCORE_'+reason
        if case in ('holiday','late','expire_after_dispatch'):assert msg['dualcore_observation']=='NOOP'
        if case in ('bad_pin','wrong_root','malformed'):assert part['status']=='CANNOT_CONFIRM'
        if case=='eligible':
            assert part['status']=='PIT_UNCERTIFIED' and part['legs']=={'OLD28_R1':'BLOCKED_NON_R1'}
            assert part['research_counts']=={'B1-60':5,'OLD28_R1':0}
    at=chain.Simulated.now(chain.signer.ZONE)
    day=chain.day
    slot='0800'
    launcher=Mock(side_effect=AssertionError('no launches'))
    lanes=daemon.SlotProcessLanes(['--ledger-root',str(root)],release_id='offline',popen_factory=launcher,clock=lambda:at)
    child=SimpleNamespace(pid=os.getpid(),poll=lambda:rc,wait=lambda timeout:rc)
    lanes.active['DEFAULT']=dict(child=child,stdout=io.BytesIO(stream.encode()),stderr=io.BytesIO(),
                               business_date=day,slot=slot,started_at=at.isoformat(),planned_at=at.isoformat(),
                               queued_at=at.isoformat(),cutoff_at=due._slot_retry_deadline(day,slot).isoformat())
    receipt=root/'receipts/live'/day/slot/('a'*32+'.dispatch-receipt.json')
    receipt.parent.mkdir(parents=True,exist_ok=True)
    raw=json.dumps({'status':'SUCCEEDED','slot':slot,'business_date':day}).encode()
    if case not in ('wrong_identity','prior_failure','manual','dry','repair'):
        receipt.write_bytes(raw)
    lanes.pulse(at,dispatch=False)
    assert not lanes.active and not lanes.queued and not launcher.called
    file,=(root/'scheduler_observations/live'/day/slot).glob('*.observation.json')
    observed=json.loads(file.read_bytes())
    assert observed['status']=='FINISHED' and observed['return_code']==rc and observed['result_status']==msg['status']
    if case!='wrong_identity':assert observed['run_id']=='a'*32
    if receipt.is_file():
        assert receipt.read_bytes()==raw and due._slot_blocks_retry(root,day,slot,moment=at)
    print(case,rc,observed['result_status'],part.get('status'),observed['status'],emitted)

if __name__=='__main__':
    entry=candidate()
    for case in (*BASE_CASES,*STUBS,'expire_after_dispatch'):
        chain.run(case,job=entry,audit=sys.modules[__name__])
    print('19 cases, real entry and observation writer, simulated dispatch, clock and child, no live publication')
