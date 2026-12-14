import sys
from pathlib import Path
import json
from frozen import bind, snapshots, templates, check_sleeve, CANARY, sha, HERE

if __name__ == '__main__':
    m = bind(Path(sys.argv[1]))
    snapshots(m)
    rows = {}
    for c in CANARY:
        a,d,_,j = templates(m,c)
        rows[c] = [check_sleeve(m, a,'22'),check_sleeve(m,d,'25'),j]
    print(json.dumps(dict(checks=rows,plan=sha(HERE/'PLAN.md'),pins=sha(HERE/'pins.json'),
                         base=sha(HERE/'frozen.py'),parquet_opens=m.seen)))
