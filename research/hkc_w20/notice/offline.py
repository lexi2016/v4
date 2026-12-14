"""Local BGE-M3 retrieval over HKEX evidence only. Run with networking disabled."""
import os,sys,time,json,hashlib,re,resource
from pathlib import Path
start=time.monotonic()
os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',TOKENIZERS_PARALLELISM='false')
if not __debug__:raise RuntimeError('validation requires assertions')
from acquire import membership, selected, FOCUS, HOST, digest
from extract import pages, TOPICS
import numpy as np

def checked(path):
    if path.is_symlink() or path.resolve()!=path or not path.is_file():raise ValueError(path.name)
    return path.read_bytes()

def model_from(manifest):
    raw=checked(manifest)
    assert digest(raw)=='2a8c59cae923884f7933d423862da1a0a04c1f25d19b70b2c1ccf3298fdf1c9d'
    meta=json.loads(raw)
    folder=manifest.parent/'models/bge-m3'/meta['revision']
    for row in meta['files']:
        p=folder/row['filename']
        assert p.resolve()==p and p.stat().st_size==row['size']
        with p.open('rb') as f:assert hashlib.file_digest(f,'sha256').hexdigest()==row['sha256']
    import torch
    torch.set_num_threads(4)
    from sentence_transformers import SentenceTransformer
    model=SentenceTransformer(str(folder),device='cpu',local_files_only=True,trust_remote_code=False)
    return model,meta['revision']

def collect(root,pool,codes):
    scope=membership(pool)
    bound=json.loads(checked(Path(__file__).resolve().with_name('batch.json')))
    rows=[]; docs=[]; durations={}
    for code in codes:
        t=time.monotonic()
        assert code in scope
        inventory=checked(root/(code+'.json'))
        assert digest(inventory)==bound[code+'.json']
        report=json.loads(inventory)
        assert report['code']==code
        for r in report['rows']:
            assert r['code']==code and '2026-01-01'<=r['date']<'2026-12-14T08:30:00'
            if not selected(r['title']):continue
            url=r['url']
            assert re.fullmatch(re.escape(HOST)+r'/listedco/listconews/sehk/2026/\d{4}/2026\d+_c\.pdf',url)
            path=root/'pdf'/url.split('/')[-1]
            raw=checked(path)
            assert digest(raw)==bound['pdf/'+path.name]
            assert raw.startswith(b'%PDF') and len(raw)<40000000
            doc=dict(**r,sha=digest(raw),size=len(raw))
            hits=list(pages(path,doc))
            docs.append(dict(**doc,hits=len(hits)))
            rows.extend(hits)
        durations[code]=time.monotonic()-t
    return rows,docs,durations

def main(root,pool,manifest,out,stage):
    assert __debug__ and stage in ('canary','six')
    codes=FOCUS[:1] if stage=='canary' else FOCUS
    rows,docs,times=collect(root,pool,codes)
    issues=Path(__file__).resolve().with_name('errors.json')
    assert digest(checked(issues))==ISSUE_SHA
    rows.extend(dict(code='KB',topic='memo',**r) for r in json.loads(issues.read_bytes()))
    loaded=time.monotonic()
    model,revision=model_from(manifest)
    ready=time.monotonic()
    def embed(texts):
        v=model.encode(texts,batch_size=4,normalize_embeddings=True,show_progress_bar=False)
        assert v.shape==(len(texts),1024) and np.isfinite(v).all()
        return v
    vectors=embed([r['text'] for r in rows])
    q=dict(**TOPICS,memo='解禁成交是否代表清倉')
    query=embed(list(q.values()))
    scores=query@vectors.T
    ranked={}
    for code in [*codes,'KB']:
        ranked[code]={}
        for topic,score in zip(q,scores):
            if (topic=='memo')!=(code=='KB'):continue
            order=[int(i) for i in np.argsort(-score) if rows[i]['code']==code and rows[i]['topic']==topic]
            if topic=='lock':
                order.sort(key=lambda i:'rows' not in rows[i]['facts'])
            ranked[code][topic]=[dict(index=i,cosine=float(score[i])) for i in order] or 'UNKNOWN'
    out.mkdir(exist_ok=False)
    np.save(out/'dense.npy',vectors,allow_pickle=False)
    results=dict(revision=revision,documents=docs,hits=rows,ranking=ranked,parse_s=times,
                 model_load_s=ready-loaded,encode_search_s=time.monotonic()-ready,total_s=time.monotonic()-start,
                 peak_rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    (out/'result.json').write_text(json.dumps(results,ensure_ascii=False,indent=2))
    print(len(docs),len(rows),results['total_s'],results['peak_rss'])

ISSUE_SHA='cb610b65fd0f46ed8ba947d5ac924b9b6a43e33f9a794228b91cd2eb4e74824e'
if __name__=='__main__':main(*map(Path,sys.argv[1:5]),sys.argv[5])
