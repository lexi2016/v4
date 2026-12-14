import os,sys,runpy,json,hashlib
from pathlib import Path
from datetime import datetime
sys.path.insert(0,str(Path.cwd()))
from intake import read,env,sha
def contract():
    e=env('com.lexi.v4core.r21-plan-admitted')
    addon=Path(os.environ['Z']).parents[1]
    entry=addon/'launch/plan_r21_d1_research_display_addon.py'
    read(entry,e['V4_DYNAMIC_D1_ADDON_ENTRY_SHA256'])
    info=runpy.run_path(str(entry))
    role,_=info['_role_inventory'](e['V4_NATIVE_OWNER_ADDON_ROLE_PIN'],'native_owner_addon_runtime',addon)
    pins=role['binding']
    f=pins['formal_hourly_archive']
    profile=info['_producer_registration']({k:v for k,v in f.items() if k!='module_sha256'},e,
        'V4_NATIVE_FORMAL_MAIN_ROLE_PIN',info['_FORMAL_MAIN_ROLE'],pins['historical_handoffs']['formal'])
    os.environ['V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE']=json.dumps(profile,sort_keys=True)
    path=Path(os.environ['Z'])/'formal_hourly_archive.py'
    read(path,f['module_sha256'])
    return runpy.run_path(str(path))
if __name__=='__main__':
    mod=contract()
    h=Path(os.environ['H'])
    day='2026-12-14'
    main=Path(env('com.lexi.v4.scheduler')['V4_DATA_ROOT'])
    records=[]
    for file in sorted((main/'hourly_research'/day.replace('-','')).glob('*/summary.json')):
        s=json.loads(read(file))
        a=json.loads(read(main/s['payload_path'],s['payload_sha256']))
        slot=s['slot']
        rec=dict(slot=slot,count=len(a['articles']),main_sha=s['payload_sha256'])
        p=h/'registered_hourly_archives'/day/(slot+'.json')
        if p.exists():
            try:
                hand=json.loads(read(p))
                pin=mod['enabled_owner_pin'](day,slot)
                moment=datetime.fromisoformat(hand['handoff_at'])
                body,digest=mod['read_handoff'](h,day,slot,pin,moment)
                rec.update(replayed_at_handoff_count=len(body['articles']),digest=digest)
            except (ValueError,OSError,KeyError) as e:rec.update(error=str(e)[:120])
        records.append(rec)
    print(json.dumps(records,indent=1))
