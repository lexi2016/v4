"""Local PDF evidence and mixed dense/character retrieval. No network or data discovery."""
import hashlib,json,re
from pathlib import Path
import numpy as np
import pypdfium2 as pdf

PROJECTS={'HKC':'HK','V4':'A','HTFZ':'A','QGQM':'A'}

def safe(path):
    if not path.is_absolute() or path.resolve()!=path or path.is_symlink():
        raise ValueError('noncanonical path')
    if path.is_file() and path.stat().st_nlink!=1:raise ValueError('linked file')
    return path

def namespace(root,project,market,slot):
    if PROJECTS.get(project)!=market or market is None or not re.fullmatch('[a-z0-9_]+',slot):
        raise ValueError('wrong namespace')
    safe(root)
    p=safe(root/project/slot)
    p.mkdir(parents=True,exist_ok=False)
    (p/'scope.json').write_text(json.dumps(dict(project=project,market=market)))
    return p

def pages(path,limit):
    with pdf.PdfDocument(safe(path)) as doc:
        for i in range(min(limit,len(doc))):
            page=doc[i]
            layer=page.get_textpage()
            try:yield i+1,layer.get_text_bounded().replace('\r','')
            finally:layer.close();page.close()

def window(text,pattern,size=156):
    line=re.sub(r'\s+','',text)
    hit=re.search(pattern,line)
    if hit:
        start=max(0,hit.start()-size//4)
        return line[start:start+size]

def fields(text,templates):
    return {k:m.groupdict() for k,v in templates.items() if (m:=re.search(v,text))}

def grams(s):
    s=re.sub(r'\W+','',s.casefold())
    return {s[i:i+2] for i in range(len(s)-1)}

def index(out,rows,model,revision,queries):
    scope=json.loads(safe(out/'scope.json').read_bytes())
    if out.parent.name!=scope['project'] or PROJECTS[scope['project']]!=scope['market']:raise ValueError('scope')
    if not rows or any(row['project']!=scope['project'] or row['market']!=scope['market'] for row in rows):
        raise ValueError('mixed corpus')
    texts=[r['text'] for r in rows]+list(queries.values())
    vectors=model.encode(texts,batch_size=8,normalize_embeddings=True,show_progress_bar=False)
    if vectors.shape!=(len(texts),1024) or not np.isfinite(vectors).all():raise ValueError('BGE shape')
    dense=vectors[:len(rows)]
    lex=[grams(r['text']) for r in rows]
    scores=vectors[len(rows):]@dense.T
    ranking={}
    for j,(key,query) in enumerate(queries.items()):
        q=grams(query)
        for i,r in enumerate(rows):
            if r['topic']!=key:continue
            cosine=float(scores[j,i])
            sparse=len(q&lex[i])/max(1,len(q|lex[i]))
            ranking.setdefault(r['code'],{}).setdefault(key,[]).append(
                dict(row=i,score=.75*cosine+.25*sparse,cosine=cosine,jaccard=sparse))
    for group in ranking.values():
        for items in group.values():items.sort(key=lambda a:-a['score'])
    with (out/'dense.npy').open('xb') as f:np.save(f,dense,allow_pickle=False)
    raw=json.dumps(dict(scope=scope,revision=revision,queries=queries,rows=rows,ranking=ranking),ensure_ascii=False)
    with (out/'index.json').open('x') as f:f.write(raw)
    sha={x:hashlib.sha256((out/x).read_bytes()).hexdigest() for x in ('dense.npy','index.json','scope.json')}
    (out/'sha.json').write_text(json.dumps(sha))
    return sha

def search(root,project,market,slot,model,revision,query,code,k=5):
    """Retrieve within one issuer or the project's KB. Match the model revision."""
    if PROJECTS.get(project)!=market or market is None or not re.fullmatch('[a-z0-9_]+',slot):
        raise ValueError('namespace')
    out=safe(root/project/slot)
    pins=json.loads(safe(out/'sha.json').read_bytes())
    names={'dense.npy','index.json','scope.json'}
    if set(pins)!=names:raise ValueError('manifest')
    for name in names:
        if hashlib.sha256(safe(out/name).read_bytes()).hexdigest()!=pins[name]:raise ValueError('checksum')
    obj=json.loads((out/'index.json').read_bytes())
    scope={'project':project,'market':market}
    if obj['scope']!=scope or obj['revision']!=revision or json.loads((out/'scope.json').read_bytes())!=scope:
        raise ValueError('wrong project or revision')
    rows=obj['rows']
    if any(r['project']!=project or r['market']!=market for r in rows):raise ValueError('foreign row')
    dense=np.load(out/'dense.npy',allow_pickle=False)
    if dense.shape!=(len(rows),1024) or not np.isfinite(dense).all():raise ValueError('shape')
    q=grams(query)
    vector=model.encode([query],normalize_embeddings=True,show_progress_bar=False)[0]
    ranked=[]
    for i,r in enumerate(rows):
        if r['code']!=code:continue
        g=grams(r['text'])
        score=.75*float(dense[i]@vector)+.25*len(g&q)/max(1,len(g|q))
        ranked.append(dict(score=score,item=r))
    return sorted(ranked,key=lambda hit:-hit['score'])[:k]
