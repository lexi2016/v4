"""Post-review descriptive contrasts. Never feeds back to the frozen tape."""
from statistics import median
from collections import defaultdict
import json
from ..io import ROOT
from .run import write_csv


def describe(chart,phase):
    b=chart['b']
    result=[]
    for p in chart['p']:
        if p['state']!='HOLD' or p['result'] not in ('YES','NO'):
            continue
        i=int(p['i'])
        j=i-int(p['age'])
        k=b[j]
        low=min(z[3] for z in b[j-20:j])
        high=max(z[2] for z in b[j-20:j])
        rest=b[i+1:j+11]
        result.append(dict(phase=phase,anchor=k[0],day=b[i][0],hit=p['result'],locked=p['independent'],
            vol20=float(p['v20']),pull_vol=float(p['vol_ratio']),body_pct=100*(k[4]/k[1]-1),
            prior_position=(b[j-1][4]-low)/(high-low) if high>low else None,
            change_pct=100*(b[i][4]/b[i-1][4]-1),
            close_position=(b[i][4]-k[3])/(k[2]-k[3]),
            lost=any(z[3]<k[3] for z in rest),above=any(z[4]>k[2] for z in rest),follow_days=len(rest)))
    return result


def summary(rows):
    groups=defaultdict(list)
    for r in rows:
        groups[r['phase'],'all',r['hit']].append(r)
        if r['locked']=='True':
            groups[r['phase'],'locked',r['hit']].append(r)
    for (p,mode,outcome),rs in groups.items():
        fields=['vol20','pull_vol','body_pct','prior_position','change_pct','close_position']
        med={f:round(median(r[f] for r in rs),4) if all(r[f] is not None for r in rs) else None for f in fields}
        obs=[r for r in rs if r['follow_days']]
        yield dict(phase=p,scope=mode,hit=outcome,n=len(rs),**med,follow_n=len(obs),
                   lost=sum(r['lost'] for r in obs),above=sum(r['above'] for r in obs))


if __name__=='__main__':
    doc=(ROOT/'delivery/000547_keyk.html').read_text()
    charts=json.loads(doc.split('id="payload">')[1].split('</script>')[0])
    rows=[r for p,c in zip(('study','later'),charts,strict=True) for r in describe(c,p)]
    write_csv(ROOT/'delivery/hold_details.csv',rows)
    write_csv(ROOT/'delivery/hold_groups.csv',list(summary(rows)))
