"""Test the two approved PREP code paths and native physical store in a private fixture.
No launch jobs, quotes or actual-date writes to operational paths.
"""
from project import *
import tempfile,runpy,importlib.util,subprocess
def data(root,action,role):
    base=ACTIVE[1 if role=='stage' else 2]
    sys.path.insert(0,str(base))
    from ops import run_stage_center_nodes as node
    from stage_center.candidate_input import read_candidate_input,CandidateInputError
    mod='ops._run_stage_center_nodes_parts.node_entry'
    f=RUN/'backend'/role/'ops/_run_stage_center_nodes_parts/node_entry.py'
    assert f.read_bytes()==(FOLDER/('10' if role=='stage' else '6')).read_bytes()
    spec=importlib.util.spec_from_file_location(mod,f)
    engine=importlib.util.module_from_spec(spec)
    sys.modules[mod]=engine
    spec.loader.exec_module(engine)
    cfg=json.loads((FOLDER/('21' if role=='stage' else '26')).read_bytes())
    assert cfg["candidate_acquisition_root"]==cfg["preselection_source_root"]==str(T/'data')
    cfg.update(candidate_acquisition_root=str(root),preselection_source_root=str(root))
    d='20261214'
    if action=='seed':
        fixture=runpy.run_path(str(base/'tests/test_strict_stage_acquisition_v4.py'))
        pools=fixture['REQUIRED_A_STAGE_POOL_IDS']
        fixture['_write_pool_set'](root,d,pool_ids=(pools[0],pools[3]),symbols_by_pool={
            pools[0]:[f'A.{n:06d}' for n in range(1,205)],pools[3]:['A.000001','A.600001']})
    os.environ['V4_RELEASE_ID']=jobs[1 if role=='stage' else 2]['V4_RELEASE_ID']
    if role=='precapture' and action!='publish_wrong':
        from infrastructure import a_auction_final as ap
        assert pl[2]['ProgramArguments'][-2:]==['--node','PRECAPTURE_A_0925']
        auction=root/'auction'
        auction.mkdir(exist_ok=True)
        cfg['a_auction_root']=str(auction)
        edge=ap.auction_clocks(d)[0]
        def consume():
            return ap.precapture_final_a_opening(cfg,d,now=lambda:edge,providers=(),sleep=lambda t:None)
        if action=='empty':
            try:consume()
            except (CandidateInputError,FileNotFoundError):pass
            else:raise AssertionError('empty current')
            assert not list(auction.iterdir())
            print(json.dumps(dict(role=role,no_current='REJECTED')))
            return
        x=read_candidate_input(root,d)
        h=x.current_sha256
        from dataclasses import replace
        for n in (400,401,514):
            variant=replace(x,codes=tuple(f'A.{i:06d}' for i in range(1,n+1)))
            try:ap._scope(variant,d)
            except ValueError as e:assert n>400 and str(e)=='AUCTION_CANDIDATE_UNBOUND'
            else:assert n==400
        out=consume()
        assert out['status']==ap.BLIND and out['reason']=='BLOCKED_AUTHENTIC_PROVIDER'
        assert out['candidate_current_sha256']==h and tuple(out['requested_codes'])==tuple(x.codes)
        assert out['write_performed'] and not consume()['write_performed']
        assert all(out[k] is False for k in ('production_allowed','buy_gate_updated','orders_sent'))
        assert len(x.codes)==205 and read_candidate_input(root,d,expected_current_sha256=h).codes==x.codes
        try:read_candidate_input(root,d,expected_current_bytes_sha256='0'*64)
        except CandidateInputError:pass
        else:raise AssertionError('changed current accepted')
        print(json.dumps(dict(role=role,sha=h,state=out['status'],reason=out['reason'],count=len(x.codes),
                              scope_400='PASS',scope_401_514='REJECTED',bad_sha='REJECTED',replay_writes=0)))
        return
    reply=node.materialize_candidate(cfg,d)
    if action=='publish_wrong':
        assert reply['status']=='CANNOT_CONFIRM' and 'evidence identity mismatch' in reply['error']
        print(json.dumps(dict(role=role,wrong_publisher='REJECTED',sha=read_candidate_input(root,d).current_sha256)))
        return
    state=reply['status']
    if action=='empty':
        assert state=='CANNOT_CONFIRM',reply
        assert not (root/'current'/d/'A_SHARE_STAGE_ACQUISITION_UNIVERSE_V3/current.json').exists()
        print(json.dumps(dict(role=role,state=state,error=reply.get('error','')[:83])))
        return
    assert state in ('READY','NOOP_ALREADY_VERIFIED'),str(reply)[:440]
    h=reply['current_bytes_sha256']
    x=read_candidate_input(root,d,expected_current_bytes_sha256=h)
    assert x.current_sha256==x.current_bytes_sha256==h and x.strict_schema=='v3'
    assert len(x.codes)==len(set(x.codes))==205 and 'A.600001' in x.codes and x.run_id==reply['run_id']
    try:read_candidate_input(root,d,expected_current_bytes_sha256='0'*64)
    except CandidateInputError:pass
    else:raise AssertionError('changed current accepted')
    print(json.dumps(dict(role=role,state=state,count=len(x.codes),sha=h,bad_sha='REJECTED')))
def test():
    with tempfile.TemporaryDirectory(dir=HERE/'box') as folder:
        def check(action,role,child):
            base=Path(folder)/child
            base.mkdir(exist_ok=True)
            p=subprocess.run([sys.executable,'-B',__file__,action,role,str(base)],cwd=RUN,capture_output=True,text=True,timeout=60)
            if p.returncode:
                print(p.stderr[-820:],flush=True)
                raise RuntimeError(action+' '+role)
            print(p.stdout.strip(),flush=True)
            return json.loads(p.stdout)
        for role in ('stage','precapture'):check('empty',role,'empty-'+role)
        first=check('seed','stage','common')
        assert check('publish_wrong','precapture','common')['sha']==first['sha']
        for k in ('precapture','stage'):
            row=check('consume',k,'common')
            assert first['sha']==row['sha']
        print('ISOLATED SYNTHETIC PREP and precapture reader; no real providers or launchd')
if __name__=='__main__':
    if len(sys.argv)==1:test()
    else:
        action,role,folder=sys.argv[1:]
        root=Path(folder)
        assert root.resolve()==root and root.parent.parent==HERE/'box' and root.parent.name.startswith('tmp')
        data(root,action,role)
