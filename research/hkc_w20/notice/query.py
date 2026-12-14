"""Ad hoc local semantic query, isolated by issuer or by project knowledge."""
import sys
from offline import Path, json, np, model_from, checked, FOCUS
if __name__=='__main__':
    root,manifest,code,query=sys.argv[1:]
    assert code in [*FOCUS,'KB'] and 0<len(query)<=500
    base=Path(root)
    result=json.loads(checked(base/'result.json'))
    vectors=np.load(base/'dense.npy',allow_pickle=False)
    model,revision=model_from(Path(manifest))
    assert result['revision']==revision and vectors.shape==(len(result['hits']),1024)
    score=vectors@model.encode(query,normalize_embeddings=True,show_progress_bar=False)
    top=[(int(i),float(score[i])) for i in np.argsort(-score) if result['hits'][i]['code']==code][:5]
    print(json.dumps([dict(hit=result['hits'][i],cosine=v,review=True) for i,v in top],ensure_ascii=False))
