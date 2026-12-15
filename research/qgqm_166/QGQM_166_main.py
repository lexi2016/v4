import sys, json, time, resource, platform
import QGQM_166_fit as f
import numpy as np
import pandas as pd
from pathlib import Path
if __name__=='__main__':
    mode=sys.argv[1]
    if mode=='run':
        assert not Path(f.P+'READ_AUDIT.json').exists()
        start=time.monotonic()
        d=f.load()
        cal=f.market(d)
        g=None
        for j in range(1,4):
            g=f.window(d,cal,j,g)
            print('W',j,'done',round(time.monotonic()-start,2),flush=True)
        Path(f.P+'FIT_RESOURCE.json').write_text(json.dumps(dict(seconds=time.monotonic()-start,
            maxrss_darwin_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            python=platform.python_version(),numpy=np.__version__,pandas=pd.__version__),indent=2))
    elif mode=='test':
        rng=np.random.default_rng(44)
        cal=pd.DataFrame(dict(pressure=rng.random(500),jump=rng.random(500),ret=rng.normal(size=500)))
        tags,ok=f.labels(cal,rng)
        assert not ok[-3:].any() and not tags[-3:].any()
        g=np.repeat(np.arange(6),10)
        tau,w=f.shrink(np.ones(60),np.ones(60),g,np.ones(60,bool))
        assert not tau.any() and not w.any()
        x=rng.normal(size=(60,11))
        M,res,_=f.residual(rng.normal(size=60),x,np.ones(60,bool))
        assert abs(res@x).max()<1e-9
        ev=np.arange(400)%4==0
        h=rng.normal(size=400)
        b,_,_,good=f.huber(2*ev+3*h+rng.normal(size=400)*.01,h,ev,~ev)
        assert good and abs(b-2)<.01
        import QGQM_166_eval as evl
        assert np.allclose(evl.ranks(np.zeros((10,10)))[0,:4],[.1,.3,.5,.2928968253968254])
        assert evl.perms(g).shape==(200,3,60)
        assert np.allclose(evl.holm([.005,.02,.6]),[.015,.04,.6])
        print('PASS calendar, collapse, orthogonality, Huber')
    else:
        assert mode=='verify'
        import QGQM_166_eval as ev
        ev.evaluate()
