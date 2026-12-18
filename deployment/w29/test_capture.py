import sys,os,urllib.request,json,hashlib,datetime,urllib.error
from pathlib import Path
from unittest.mock import patch
base=Path.cwd()
sys.path.insert(0,str(Path(os.environ["J"])/"components/hk_rollup_shared"))
import shared_data
shared_data.__path__.insert(0,str(base/"main/components/hk_rollup_shared/shared_data"))
from shared_data import public_fupan as f
assert Path(f.__file__).is_relative_to(base)
folder=base/"evidence"/datetime.datetime.now().strftime("capture-%H%M%S")
folder.mkdir()
opener=urllib.request.urlopen
def capture(req,**kw):
    global code
    with_context="duanxianxia.com" in req.full_url
    if with_context:
        ctx=kw["context"]
        assert ctx.check_hostname and ctx.verify_mode==2
    response=opener(req,**kw)
    code=response.status
    return response
results={}
with patch.object(urllib.request,"urlopen",capture):
    for kind,path,args in (*f._REQUESTS,("jiuyangongshe","",dict(url="https://www.jiuyangongshe.com/action/2026-12-18"))):
        params=dict(args,path=path)
        if kind not in {"qingxu","jiuyangongshe"}:params.update(date="2026-12-18")
        try:raw=f._default_fetcher(kind,params)
        except urllib.error.HTTPError as exc:raw=exc.read();code=exc.code
        ok=code==200
        if ok and kind!="jiuyangongshe":
            doc=json.loads(raw)
            ok=doc["result"]=="success" and any(doc.get(k) for k in ("html","series","dates"))
        out=folder/(kind+".raw")
        out.write_bytes(raw);out.chmod(0o400)
        results[kind]=dict(status=code,bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),valid=ok)
        print(kind,results[kind],flush=True)
receipt=folder/"receipt.json"
receipt.write_text(json.dumps(dict(local_time=datetime.datetime.now().astimezone().isoformat(),source_day="20261218",requests=results,natural=False),indent=2))
receipt.chmod(0o400)
print(receipt,hashlib.sha256(receipt.read_bytes()).hexdigest())
assert all(r['valid'] for r in results.values())
