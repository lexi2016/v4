"""Full local read-through with owner, partition and grid checks."""
from ops.minute_store import ROOT, FIELDS, digest, raw, scope, wire, sha256, session
from ops.minute_feed import validate
from ops.minute_report import validate as validate_report
from pathlib import Path
import os,json,pyarrow.parquet as pq
from itertools import groupby

def audit(root,t):
    day,lane=t['day'],t['lane']
    validate_report(root,lane,t)
    folder=root/day/lane/t['identity']
    r=json.loads(raw(folder/(t['sha256']+'.json')))
    codes,anchor=scope(day,lane)
    assert r['authority']==anchor and sha256(wire([day,lane,anchor,codes])).hexdigest()==t['identity']
    seen=set()
    sessions=session(day,lane)
    assert sessions[0]
    rows=0
    for part in r["parts"]:
        file=folder/(part["sha256"]+".parquet")
        tab=pq.ParquetFile(file).read(use_threads=False)
        assert tab.column_names==FIELDS and tab.num_rows==part['rows']
        members=[]
        for symbol,g in groupby(zip(*(c.to_pylist() for c in tab.columns)),key=lambda x:x[0]):
            assert symbol not in seen
            members.append(symbol)
            seen.add(symbol)
            rows+=len(validate([x[1:] for x in g],lane,day,sessions[1]))
        assert members==part['symbols']
    assert seen.isdisjoint(r['quarantine']) and seen|set(r['quarantine'])==set(codes)
    assert rows==r['rows']==t['rows'] and len(seen)==t['received']
    return dict(lane=lane,day=day,rows=rows,symbols=len(seen),parts=len(r['parts']),quarantine=r['quarantine'],sha256=t['sha256'])

if __name__=="__main__":
    import sys
    summaries=[json.loads(Path(p).read_bytes()) for p in sys.argv[1:]]
    assert len(summaries)==2
    print(json.dumps([audit(ROOT,r) for r in summaries]))
