"""Daily research slate and paired, immutable pre-trade ledger. No live accounts."""
import argparse, io, csv, json, re, sys
from core import HERE, budget, pins, pd, P, sha
FLAGS=dict(RESEARCH_ONLY=True,FIT=0,orders_sent=False,buy_gate_updated=False,production_allowed=False,market='A')
def pair(rows,cutoff,regime):
    if not rows:return []
    if regime not in ('R1','R2','R3','R4','R5'):raise ValueError('regime')
    if {r['leg'] for r in rows}!=({'B','O'} if regime=='R1' else {'B'}):raise ValueError('legs')
    for r in rows:
        if not all(isinstance(r.get(k),str) and r[k].strip() for k in ('phase','wave','position')):
            raise ValueError('missing structure')
        if r['date']!=cutoff or not re.fullmatch(r'6\d{5}\.SH|[03]\d{5}\.SZ',r['code']):
            raise ValueError('date/market')
    x=pd.DataFrame(rows)
    if x.duplicated(['leg','code']).any() or x.duplicated(['leg','rank']).any():raise ValueError('duplicates')
    x['original']=1.
    x['shadow']=budget(x)
    x['delta']=x.shadow-1.
    x['role']=x.leg.map({'B':'B1-60','O':'OLD28_R1'})
    return x.to_dict('records')
def render(doc):
    rows=doc['rows']
    header=f"# {doc['day']} 双轨影子演练" if doc['mode']=='RECOVERY' else f"# {doc['day']} 双轨影子"
    lines=[header,'',f"信号日 {doc['d1']} ｜ {doc['mode']} ｜ {doc['regime']} ｜ OLD28_R1 {doc['OLD28_R1']} ｜ 仅研究 ｜ 未下单",
           '',"倍数相对各腿等额预算。价量采用截至信号收盘的连续复权日线。","","|模型|代码|原版|R09G|四阶段|波型与起点|平衡K及前导关键K|","|---|---|---:|---:|---|---|---|"]
    for r in rows:
        lines.append('|{role}|{code}|{original:.1f}|{shadow:.1f}|{phase}|{wave}|{position}|'.format(**r))
    stream=io.StringIO()
    fields='day d1 mode leg rank code original shadow delta S W K phase wave position cost_bp horizon state source_sha256'.split()
    writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
    writer.writeheader()
    for r in rows:
        writer.writerow({**doc,**r,'cost_bp':75,'horizon':20,'state':'DRILL_ONLY' if doc['mode']=='RECOVERY' else 'PENDING_H20','source_sha256':doc['index']['sha256']})
    return {'shadow.json':json.dumps(doc,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)+'\n',
            'comparison.md':'\n'.join(lines)+'\n','race.csv':stream.getvalue()}
def publish(doc):
    folder=HERE/('drill' if doc['mode']=='RECOVERY' else 'daily')/doc['day']
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',doc['day']) or folder.resolve()!=folder:raise ValueError('unsafe path')
    files=render(doc)
    folder.mkdir(parents=True,exist_ok=True)
    from hashlib import sha256
    files['SEALED.sha256']=''.join(sha256(v.encode()).hexdigest()+'  '+k+'\n' for k,v in files.items())
    fresh=False
    for k,v in files.items():
        dest=folder/k
        if dest.is_symlink():raise ValueError('unsafe destination')
        if dest.exists():
            if dest.read_bytes()!=v.encode():raise ValueError('immutable collision')
        else:
            with dest.open('xb') as f:f.write(v.encode())
            fresh=True
    return 'SEALED' if fresh else 'NOOP_SAME'
def run(recovery=None):
    from snapshot import daily,axis,slate,cards
    now=daily.now()
    day=now.date().isoformat()
    if day[:4]!=axis[-1][:4]:raise ValueError('calendar unavailable')
    if day not in axis:return 'NOOP_NON_SESSION'
    if recovery is None and (now.hour,now.minute)<(8,30):return 'NOOP_NOT_DUE'
    rec,rows,info=slate(day,recovery)
    paired=pair(cards(rows,info),rec['d1'],rec['regime'])
    if not paired:return 'NOOP_EMPTY'
    daily.checked(rec['index'])
    return publish(dict(**rec,**FLAGS,rows=paired,pins=pins,rule='R09G_B_only',horizon=20,roundtrip_bp=75))
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--recovery',type=P)
    try:
        state=run(parser.parse_args().recovery)
    except Exception as exc:
        print(json.dumps(dict(**FLAGS,state='BLOCKED',error=type(exc).__name__,detail=str(exc)[:350]),ensure_ascii=False),file=sys.stderr)
        return 2
    print(json.dumps(dict(**FLAGS,state=state)))
    return 0
if __name__=='__main__':sys.exit(main())
