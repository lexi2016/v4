"""Single-use stages. Never read labels while deciding."""
import csv
import time
import resource
import sys
from collections import Counter
from .source import study,index_only
from .signals import tape,packets
from ..io import ROOT,save,sha,read,Path

HERE=Path(__file__).parent


def write_csv(path,rows):
    fields=dict.fromkeys(k for row in rows for k in row)
    with path.open('x',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(fields))
        w.writeheader()
        w.writerows(rows)


def signatures(paths):
    return {p.name:sha(p) for p in paths}


def run(phase,step):
    start=time.perf_counter()
    out=ROOT/phase
    source=signatures([HERE/k for k in ['signals.py','hindsight.py','README.md']])
    if phase=='study':
        bars=study()
    elif phase=='later':
        frozen=read(ROOT/'evidence/frozen.json')
        if source!=frozen['source']:
            raise ValueError('rules changed')
        from .extension import later
        bars=later()
    else:
        raise ValueError(phase)
    if step=='daily':
        daily,keys,pairs=tape(bars)
        for i in sorted(set([21,len(bars)//2,len(bars)-5]+[x['i']+1 for x in pairs[::15]])):
            assert tape(bars[:i])[0]==daily[:i]
        anon,ids=packets(bars,pairs,phase)
        for name,rows in [('daily',daily),('keys',keys),('all_pairs',pairs)]:
            write_csv(out/(name+'.csv'),rows)
        save(out/'anonymous.json',anon)
        save(out/'lookup.json',ids)
        save(out/'seal.json',dict(source=source,signatures=signatures(sorted(out.glob('*.*'))),
                 first=bars[0]['d'],last=bars[-1]['d'],rows=len(bars),observed=sum(bool(x['v']) for x in bars),
                 prefixes='PASS',k=len(keys),pairs=len(pairs),status=dict(Counter(x['status'] for x in keys))))
    elif step=='evaluate':
        from .hindsight import mapping,market_compare
        seal=read(out/'seal.json')
        assert seal['source']==source and all(sha(out/k)==v for k,v in seal['signatures'].items())
        def data(file):
            with (out/file).open(encoding='utf-8-sig') as f:
                return [dict(r,i=int(r['i'])) for r in csv.DictReader(f)]
        keys,pairs=data('keys.csv'),data('all_pairs.csv')
        samples,waves,main,sub,counts=mapping(bars,keys,pairs)
        tables={'pullbacks':samples,'h60':waves,'trends':main,'swings':sub}
        if phase=='study':
            index,proof=index_only()
            tables['market']=market_compare(bars,index,keys,pairs)
            save(out/'market_prefix.json',proof)
        strata=[]
        for independent in [True,False]:
            for group in ('HOLD','OTHER','BREAK','HEAVY'):
                cohort=[s['result'] for s in samples if (not independent or s['independent'])
                        and (s['state']!='HOLD' if group=='OTHER' else s['state']==group)]
                n=cohort.count('YES')+cohort.count('NO')
                strata.append(dict(independent=independent,group=group,total=len(cohort),valid=n,
                      unknown=len(cohort)-n,hits=cohort.count('YES'),rate=cohort.count('YES')/n if n else None))
        tables['rates']=strata
        for name,rows in tables.items():
            write_csv(out/(name+'.csv'),rows)
        save(out/'evaluation.json',dict(seal=sha(out/'seal.json'),counts=counts,
                 tables={k:len(v) for k,v in tables.items()},rates=strata,
                 files=signatures([out/(n+'.csv') for n in tables])))
    else:
        raise ValueError(step)
    print(phase,step,'OK',round(time.perf_counter()-start,3),resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__=='__main__':
    if not __debug__:
        raise RuntimeError('assertion checks required')
    run(*sys.argv[1:])
