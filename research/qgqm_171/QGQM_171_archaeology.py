from pathlib import Path
import os,json,re,csv,hashlib
T=Path(os.environ['ROOT171'])
root=T.parent
obs=Path(os.environ['ARCH'])
src=next(root.glob('QGQM_168*/RESTORE_MANIFEST_QGQM_168.json'))
m=json.loads(src.read_bytes())
roster=[(root,d['name']) for d in m['kept']]+[(obs,d['name']) for d in m['operations']]
assert len(set(n for _,n in roster))==len(roster)==220
archive=Path(os.environ['INPUT171'])/'archive.txt'
arc=archive.read_text()
assert hashlib.sha256(archive.read_bytes()).hexdigest()=='f7adbed11ddcabe65dfe5270b63bff9c47bd1f34b767a1a1c427cf34e838df0b'
rules=['顺配|错配|反配|交互路由','LURK|F_PP|口袋支点|潜伏','A_LOW|C_BOX_DRY|J1_H1|ACT_HOT','DNA_BP|body_pos|阳阴量','RUNNER|COOLDOWN|防卖飞|PARABOLIC|首绿|减半','同动|自参照|对数量比|供体','R2_raw|持有周期|隔夜传递']
rows=[];evidence=[];hits=[]
for number,(parent,name) in enumerate(roster+[(root,next(root.glob(f'QGQM_{k}_*')).name) for k in [169,170]]):
    folder=parent/name
    assert folder.is_dir() and not folder.is_symlink()
    files=[];tags=set();candidates=[];metrics=0;seen=0
    for base,dirs,fn in os.walk(folder):
        dirs[:]=[s for s in dirs if not re.search(r'(?i)^(?:\.git|\.venv|node_modules|inputs?|raw|_?backup.*|worktree|.*sealed.*|.*vault.*|val12|.*extra287.*|.*2017_2023.*|\.cache|__pycache__|code)$',s)]
        for s in sorted(fn):
            p=Path(base)/s
            if p.suffix.lower() not in ('.md','.json','.csv') or p.is_symlink(): continue
            seen+=1
            if re.search('(?i)extra287|sealed|val12|vault|2017_2023|secrets?|token|cookie|credentials|private|manifest.*raw|ohlcv|trades_detail|kline_data|daily_selection|pool_rows',s):continue
            if p.suffix.lower()!='.md' and not re.search('(?i)report|result|summary|receipt|audit|verdict|diagnosis|analysis|ablation|comparison|stability|metrics|统计|回执',s):continue
            if p.stat().st_size>6000000:continue
            b=p.read_bytes()
            txt=b.decode('utf-8-sig','replace')
            sha=hashlib.sha256(b).hexdigest()
            rel=p.relative_to(folder).as_posix()
            files.append((rel,sha,len(b)))
            for j,exp in enumerate(rules,1):
                mat=re.search(exp,txt,re.I)
                if mat:
                    tags.add(j)
                    if s.endswith('.md'):hits.append((number+1,j,name,rel,txt.count('\n',0,mat.start())+1))
            if re.search(r'(?i)(T\+[25]|p_value|p=|holm|MRR|mean_return|回撤)',txt):metrics+=1
            if s.lower().endswith('.md'):
                lines=txt.splitlines()
                for j,line in enumerate(lines):
                    if not re.search('(?i)结论|裁决|HOLD|PASS|FAIL|REJECT|FALSIFIED|NO_GO|T\\+[25]',line) or len(line)>800:continue
                    if re.search(r'https?:|/Users/|@|cookie|key=|token|[A-Za-z0-9]{30}',line,re.I):continue
                    candidates.append((int(bool(re.search('(?i)report|summary|结论|复盘',s))),int('%' in line),rel,j+1,line.strip()[:155]))
                    if len(candidates)>50:break
    evidence.extend((number+1,name,*file) for file in files)
    summary=max(candidates,default=(0,0,files[0][0] if files else '',0,''))
    rows.append((number+1,'168_fixed' if number<220 else 'post_168','active' if parent==root else 'observation',name,seen,len(files),metrics,
                 'REPORT_SCAN' if metrics else 'INDEX_ONLY' if files else 'NO_ALLOWED_REPORT',
                 '|'.join(map(str,sorted(tags))),arc.count(name),summary[2],summary[3],summary[4]))
def emit(name,cols,records):
    with (T/('QGQM_171_'+name+'.csv')).open('w') as o:
        w=csv.writer(o);w.writerow(cols.split());w.writerows(records)
emit('gold_inventory','id scope area directory text_seen reports quantitative_reports status lead_tags archive_exact_mentions selected_source line evidence',rows[:220])
emit('supplement','id scope area directory text_seen reports quantitative_reports status lead_tags archive_exact_mentions selected_source line evidence',rows[220:])
emit('report_index','id directory relative_path sha256 bytes',evidence)
emit('lead_index','id lead directory relative_path line',hits)
from collections import Counter
print(Counter(r[7] for r in rows[:220]),len(evidence),len(hits),sum(r[5] for r in rows[:220]),sum(r[6] for r in rows[:220]),len(arc.splitlines()))
print([r[3] for r in rows if not r[5]][:12])
