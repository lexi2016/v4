"""Two bounded stages stream just the accepted case to an offline research chart."""
import sys
import csv
import json
from .source import study
from .extension import later
from ..io import ROOT,Path,read,sha


def rows(phase,filename):
    base=ROOT/phase
    table=base/(filename+'.csv')
    seal=read(base/'seal.json')
    proof=read(base/'evaluation.json')
    assert proof['seal']==sha(base/'seal.json')
    assert sha(table)=={**proof['files'],**seal['signatures']}[table.name]
    with table.open(encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def stream(phase):
    bars={'study':study,'later':later}[phase]()
    daily=rows(phase,'daily')
    assert all(x['d']==d['day'] for x,d in zip(bars,daily,strict=True))
    graph=[]
    for b,d in zip(bars,daily):
        graph.append([b[k] for k in ('d','o','h','l','c','v','reset')]+
                     [d[k] for k in ('stage','grade','key','why','watch','fail','v20','key_today','down_volume')])
    print(json.dumps(dict(b=graph,p=rows(phase,'pullbacks'),m=rows(phase,'trends'),w=rows(phase,'h60')),
                     ensure_ascii=False,separators=(',',':')))


def make():
    data=[json.loads(line) for line in sys.stdin]
    assert len(data)==2 and data[0]['b'][-1][0]=='2021-12-31' and data[1]['b'][0][0].startswith('2022')
    root=Path(__file__).parent
    template=(root/'chart.html').read_text()
    buf=json.dumps(data,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
    with (ROOT/'delivery'/'000547_keyk.html').open('x') as f:
        f.write(template.replace('/*JS*/',(root/'chart.js').read_text()).replace('%%DATA%%',buf))


if __name__=='__main__':
    if sys.argv[1]=='make':
        make()
    else:
        stream(sys.argv[1])
