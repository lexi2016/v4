"""Use R07's original account for all portfolios. No changes to price or ledger code."""
import hashlib
import json
import os
import resource
import sys
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

if not __debug__:raise RuntimeError('checks required')
start = time.monotonic()
root = Path(os.environ['B'])
addon = Path(__file__).resolve().parent
out = Path(os.environ['W']) / 'dev/stats'
sys.path[:0] = [str(addon), str(root/'src')]
from pit import screen
from rebuild import rebuild
from features import pre_event
from signals import build, signed_overlap
from clocks import compute, prefix
from rules20 import monthly
from rules20 import setup, holm, ARMS
from portfolio20 import account, HEAD
import pandas as pd


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(stage):
    assert __debug__ and stage in ('canary', 'full')
    pins = {p.name: sha(p) for folder in [root/'src', addon] for p in folder.iterdir()
            if p.is_file() and p.suffix in ('.py', '.json', '.sh')}
    assert pins['market.py'] == '03289c821e7d3bb9e7463ad9597909dc213bcc6f77537c2c00aef121a0b23460'
    assert sha(Path(os.environ['A'])/'stats/master.csv') == 'fa17fd34d3a403011d21161b3daf32520f73daf13bffaec6a9236d3ba0cdf5f0'
    q, old, audit = rebuild()
    base = pre_event(q)
    assert len(base) == 3134
    build(q, base)
    signed_overlap(q, old)
    ev, arrays = compute(q)
    ev_sha = hashlib.sha256(ev.to_csv(index=False, float_format='%.17g').encode()).hexdigest()
    assert ev_sha == '32b27764d284b8f500d802c185480f163858843a2bbbc1a3dbb25334d11e2d72'
    choices = pd.DataFrame(screen(ev, Path(os.environ['A'])/'pit.zip'))
    choice_sha = hashlib.sha256(choices.to_csv(index=False).encode()).hexdigest()
    audit.update(events_sha=ev_sha, choices_sha=choice_sha, pins=pins)
    setup(q,choices,out)
    q.tag = "F1"
    log = defaultdict(list)
    if stage == 'canary':
        checks = prefix(q, ev, arrays)
        assert len(checks) == 15 and not checks['diff'].any()
        checks.to_csv(out/'prefix.csv', index=False)
        account(q, arrays[2], 2, 5, 180, log)
        assert len(log['daily']) == 181 and log['fills']
        q.tag='H60'
        q.orders={t:[s for s in rows if s.s and q.rs.get(s.key)] for t,rows in q.orders.items()}
        probe=defaultdict(list)
        account(q,arrays[2],2,5,240,probe)
        assert probe['fills'] and not any(row[-1] for row in probe['daily'])
    else:
        before = json.loads((out/'canary.json').read_text())
        assert all(before[k] == audit[k] for k in ('pins', 'choices_sha', 'events_sha'))
        choices.to_csv(out/'filters.csv', index=False)
        for tag in ('BM0','F1',*ARMS):
            view = SimpleNamespace(**vars(q))
            view.tag=tag
            if tag!='BM0':
                passed = set(choices[(choices.tag == 'F1') & (choices.decision == 'PASS')].signal)
                if tag in ARMS:
                    valid=q.rs
                    passed={s for s in passed if valid[s]}
                view.orders = {t: [s for s in block if s.s and s.key in passed]
                               for t, block in q.orders.items()}
                assert sum(map(len, view.orders.values())) == len(passed)
                if tag=='MONTH':
                    view.orders=monthly(q,view.orders,out)
                    view.original=q.original
            for ticks in (5, 1):
                block = defaultdict(list)
                account(view, arrays[2], 0 if tag == 'BM0' else 2, ticks, 902, block)
                for name, records in block.items():
                    log[name].extend((tag, *x[1:]) for x in records)
        for name, cols in HEAD.items():
            pd.DataFrame(log[name], columns=('tag ticks '+cols).split()).to_csv(out/(name+'.csv'), index=False)
        from recount import verify
        verify(Path(os.environ['A']),out,ev,choices,q)
        holm(out)
        from concentration import report
        report(out,out,ARMS)
    audit.update(elapsed_s=time.monotonic()-start, rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    (out/(stage+'.json')).write_text(json.dumps(audit, default=str, indent=2))
    print(stage, audit['elapsed_s'], audit['rss'])


if __name__ == '__main__':
    main(sys.argv[1])
