"""Build a small code-only fixture for the installed Native launcher. No jobs or paths touched outside this run."""
from project import *
BASE=HERE/'box/native'
ADDON=BASE/'unit'
ENTRY=ADDON/'launch/plan_r21_d1_research_display_addon.py'
MODULES=ADDON/'v4_core/runner'
def put(p,b):
    assert p.is_relative_to(BASE) and p.resolve()==p
    p.parent.mkdir(parents=True,exist_ok=True)
    with p.open('xb') as f:f.write(b)

def build():
    prior=json.loads(before(30))
    reg=json.loads((FOLDER/'30').read_bytes())
    owner=reg['roles'][OWNER]
    app=Path(owner['addon_root'])
    assert app==Path(os.environ['N']).parent and app.is_relative_to(V) and app.resolve()==app
    assert digest(before(28))==jobs[3]['V4_DYNAMIC_D1_ADDON_ENTRY_SHA256']
    put(ENTRY,before(28))
    helper=app.parent/'hk_1735_slot.py'
    assert helper.resolve()==helper and digest(helper.read_bytes())==jobs[3]['V4_HK1735_ENTRY_SHA256']
    put(BASE/helper.name,helper.read_bytes())
    binding=owner['binding']
    for name,ref in binding['modules'].items():
        filename=Path(name.replace('.','/')+'.py')
        p=app/filename
        assert p.resolve()==p and p.parent==app/'v4_core/runner'
        i={'workflow_owner.py':4,'plan_native_owner.py':3}.get(filename.name)
        raw=(FOLDER/str(i)).read_bytes() if i else p.read_bytes()
        assert digest(raw)==ref['sha256']
        put(ADDON/filename,raw)
    for section,leaf in [('formal_hourly_archive','formal_hourly_archive.py'),('stage_a_handoff','stage_a_shared_handoff.py')]:
        p=app/'v4_core/runner'/leaf
        assert p.resolve()==p and digest(p.read_bytes())==binding[section]['module_sha256']
        put(MODULES/leaf,p.read_bytes())
    owner['addon_root']=str(ADDON)
    # Stage stays exactly as loaded here. The joint Stage change is a separate transaction test.
    assert before(30)==REG.read_bytes()
    proj={'schema':prior['schema'],'roles':{n:reg['roles'][n] for n in (OWNER,MAIN)}}
    put(BASE/'two.json',wire(proj))
    print('fixed activated-path role SHA',sha(json.loads((FOLDER/'30').read_bytes())['roles'][OWNER]))
    print('fixture role SHA',sha(owner),'formal',sha(reg['roles'][MAIN]))
if __name__=='__main__':build()
