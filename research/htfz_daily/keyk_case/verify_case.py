"""Reconcile derived tables and the exported chart without querying another source."""
import csv,json
from collections import defaultdict
from ..io import ROOT,read,sha,save


def table(phase,name):
    with (ROOT/phase/(name+'.csv')).open(encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def audit(chart,phase):
    def data(n):
        return table(phase,n)
    p=ROOT/phase
    bars=chart['b']
    for file,key in [('seal','signatures'),('evaluation','files')]:
        for n,h in read(p/(file+'.json'))[key].items():
            assert sha(p/n)==h,n
    pairs,keys,waves,legs,points=map(data,['all_pairs','keys','h60','trends','pullbacks'])
    assert chart['p']==points and chart['w']==waves and chart['m']==legs
    assert len(bars)==len(data('daily')) and len(set(x[0] for x in bars))==len(bars)
    assert all(r[0]==z['day'] and r[7]==z['stage'] for r,z in zip(bars,data('daily'),strict=True))
    byday=defaultdict(list)
    for x in pairs:
        byday[x['day']].append(x)
        i=int(x['i'])
        k=i-int(x['age'])
        assert bars[k][0]==x['anchor'] and 1<=i-k<=10
        assert all(bars[n][4]>=bars[n-1][4] for n in range(k+1,i)) and bars[i][4]<bars[i-1][4]
        broken=min(y[3] for y in bars[k+1:i+1])<bars[k][3]
        assert x['state']==('BREAK' if broken else 'HOLD' if bars[i][5]<bars[k][5] else 'HEAVY')
    assert all(max(q['anchor'] for q in byday[z['day']])==z['anchor'] for z in points)
    clean=[k for k in keys if k['status']=='HOLD' and k['full10']=='True']
    conflicts=[]
    for d,rows in byday.items():
        if len(set(q['state']=='HOLD' for q in rows))==2:
            conflicts.append(dict(day=d,anchors=' | '.join(q['anchor']+' '+q['state'] for q in rows)))
    flags=['K_before','K_exact','K_after','HOLD_before','HOLD_exact','HOLD_after']
    full=[w for w in waves if w['prior20_complete']=='True']
    expected=[int(r['i']) for r in points if r['independent']=='True']
    assert all(b-a>=60 for a,b in zip(expected,expected[1:]))
    for x in points:
        i=int(x['i'])
        if x['result'] in ('YES','NO'):
            future=bars[i+1:i+61]
            assert len(future)==60 and all(not y[6] and y[5] for y in future)
            assert (x['result']=='YES')==(2*round(max(r[2] for r in future)*100)>=3*round(future[0][1]*100))
    lead=[]
    for leg in legs:
        j=next(i for i,b in enumerate(bars) if b[0]==leg['confirmed'])
        a=[x for x in points if x['state']=='HOLD' and leg['start']<=x['day'] and j-20<=int(x['i'])<j]
        lead.append(dict(start=leg['start'],confirmed=leg['confirmed'],peak=leg['peak'],stop=leg['stop'],
             k=leg['K_to_confirmation'][:10],hold=leg['hold_to_confirmation'][:10],
             recent=' | '.join(x['day'] for x in a)))
    return dict(phase=phase,main=len(legs),with_k=sum(bool(x['k']) for x in lead),
        with_hold=sum(bool(x['hold']) for x in lead),near_hold=sum(bool(x['recent']) for x in lead),
        complete10=len(clean),broken_later=sum(bool(k['first_break']) for k in clean),
        complete_prior=len(full),h60=len(waves),conflicts=len(conflicts),
        exact={k:sum(bool(x[k]) for x in waves) for k in flags},
        complete={k:sum(bool(x[k]) for x in full) for k in flags}),conflicts,lead


if __name__=='__main__':
    from .run import write_csv
    doc=(ROOT/'delivery/000547_keyk.html').read_text()
    charts=json.loads(doc.split('id="payload">')[1].split('</script>')[0])
    report=[]; conflict=[]; leads=[]
    for phase,chart in zip(('study','later'),charts,strict=True):
        r,c,l=audit(chart,phase)
        report.append(r);conflict.extend(c);leads.extend(l)
    save(ROOT/'evidence/verify.json',report)
    write_csv(ROOT/'delivery/anchor_conflicts.csv',conflict)
    write_csv(ROOT/'delivery/main_waves.csv',leads)
    print(report)
