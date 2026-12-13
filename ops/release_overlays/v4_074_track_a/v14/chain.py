"""Offline caller QA with a real isolated lane lock. No natural task, dispatch or live publication."""
from project import *
from contextlib import redirect_stdout
from datetime import datetime
from unittest.mock import patch
from tempfile import TemporaryDirectory
import io,shutil
sys.path.insert(0,str(ACTIVE[0]))
import ops
ops.__path__=[str(HERE/'main/ops'),*ops.__path__]
from ops import run_v4_macos_scheduler as job, dualcore_freeze as signer
from infrastructure.scheduling import execution_ledger as ledger
assert Path(job.__file__)==ACTIVE[0]/'ops/run_v4_macos_scheduler.py'
assert Path(signer.__file__)==HERE/'main/ops/dualcore_freeze.py'
assert digest(Path(signer.__file__).read_bytes())==json.loads((HERE/'evidence/review-pins.json').read_bytes())['signer']
pin=json.loads((HERE/'evidence/intake.json').read_bytes())
day=pin['day'].replace('-','')
class Simulated(datetime):
    @classmethod
    def now(cls,tz=None):
        return cls.fromisoformat(pin['day']+'T08:00:20+08:00').astimezone(tz)

def run(case, job=job, audit=None):
    from contextlib import ExitStack
    with TemporaryDirectory(dir=HERE/'box') as tmp:
        base=Path(tmp)
        data=base/'data'
        root=base/'ledger'
        sub=Path('preselection_pools')/day/'dualcore'
        lot=data/sub
        lot.mkdir(parents=True)
        for name in [*json.loads((signer.DATA/sub/'originals.receipt.json').read_bytes())['originals'],
                     'research.receipt.json','originals.receipt.json']:
            shutil.copy2(signer.DATA/sub/name,lot/name)
        owner=ledger.ExecutionLedger(root)
        fd=owner.try_acquire_scheduler_lane('DEFAULT')
        assert fd is not None and owner.try_acquire_scheduler_lane('DEFAULT') is None
        try:
            env=dict(V4_SCHEDULER_LANE_NAME='DEFAULT',V4_SCHEDULER_RESOLVED_DATE=day,V4_SCHEDULER_RESOLVED_SLOT='0800',
                     V4_DUALCORE_INTAKE_PIN=json.dumps(pin),V4_DUALCORE_CONFIG_PIN='')
            if case!='manual':env['V4_SCHEDULER_LANE_FD']=str(fd)
            if case=='wrong_identity':env['V4_SCHEDULER_RESOLVED_SLOT']='0700'
            if case=='bad_pin':env['V4_DUALCORE_INTAKE_PIN']=json.dumps(dict(pin,sha256='0'*64))
            args=['--data-root',str(base/'foreign' if case=='wrong_root' else data),'--ledger-root',str(root),'--date',day,'--slot','0800']
            if case=='repair':args+=['--repair-expected-old-input-sha256','f'*64]
            if case=='dry':args+=['--dry-run']
            stream=io.StringIO()
            fake=dict(status='DRY_RUN_SELECTED' if case=='dry' else 'SUCCEEDED',production_allowed=False,orders_sent=False,buy_gate_updated=False)
            fake.update(business_date=day,slot='0800',run_id='a'*32)
            if case=='prior_failure':
                fake.update(status='FAILED',failure_class='ORIGINAL',reason='DISPATCH')
            original=dict(fake)
            with ExitStack() as stack,patch.dict(os.environ,env,clear=True),patch.object(job,'apply_research_proxy_environment',return_value={}),patch.object(
                 job,'run_scheduled_slot',return_value=fake) as invoke,patch.object(ledger,'datetime',Simulated),patch.object(
                 signer,'DATA',data),patch.object(signer,'now',return_value=Simulated.now(signer.ZONE)),redirect_stdout(stream):
                if audit:
                    audit.prepare(case,stack,env,signer,ledger)
                result=job.main(args)
            msg=json.loads(stream.getvalue())
            leg=msg.get('dualcore_freeze',{})
            done=msg['status']
            emitted=(lot.parent/'OLD28_R1.receipt.json').exists()
            assert not (lot.parent/'B1-60.csv').exists() and not (base/'foreign').exists()
            if audit:
                assert fake==original, 'dispatch result mutated'
                audit.verify(case,result,msg,root,stream.getvalue(),invoke,emitted)
                return
            assert emitted==(case=='eligible'),(case,msg)
            if case=='eligible':
                assert result==0 and leg['status']=='PIT_UNCERTIFIED' and leg['research_counts']=={'B1-60':5,'OLD28_R1':0}
                assert leg['legs']=={'OLD28_R1':'BLOCKED_NON_R1'} and invoke.call_count==1
            elif case in ('wrong_root','bad_pin'):assert leg.get('status')=='CANNOT_CONFIRM'
            elif case=='wrong_identity':assert result!=0 and done=='FAILED' and not invoke.called
            else:assert result==0 and not leg
            print(case,result,done,leg.get('status'),emitted)
        finally:os.close(fd)
if __name__=="__main__":
    for case in ('eligible','manual','dry','repair','wrong_root','wrong_identity','bad_pin'):run(case)
    print('PASS actual argument handling and lane, simulated clock and dispatch, only temporary outputs')
