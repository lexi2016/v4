"""Exercise the actual collector's strict transport in an isolated, write-once store."""
from pathlib import Path
from unittest.mock import patch
import datetime,hashlib,io,json,os,ssl,sys,tempfile,urllib.error,urllib.request
w=Path.cwd()
j=Path(os.environ["J"])
sys.path.insert(0,str(j/"components/hk_rollup_shared"))
import shared_data
if not os.environ.get("POST_INSTALL"):
    shared_data.__path__.insert(0,str(w/"main/components/hk_rollup_shared/shared_data"))
from shared_data import public_fupan as f
sys.path[:0]=[str(j),str(j/"upstreams")]
from domains.d1_review_source_producer import _parse_dxx_board
day="20261218"
raw=w/"evidence/public-195014"
class Response(io.BytesIO):
    def __init__(self,body,status,url):
        super().__init__(body)
        self.status,self.url=status,url
    def geturl(self):return self.url

def fake(codes, bad=None, redirect=None):
    remaining=iter(codes)
    def fetch(req,**options):
        if "duanxianxia.com" in req.full_url:
            assert options["context"].check_hostname and options["context"].verify_mode==ssl.CERT_REQUIRED
        if redirect and redirect[0] in req.full_url:
            body = (raw/"plate.raw").read_bytes()
            if "jiuyangongshe" in req.full_url:
                body = (raw/"jiuyangongshe.raw").read_bytes()
            return Response(body, 200, redirect[1])
        if req.full_url==f._EMOTION_URL:
            status=next(remaining)
            if status==200:return Response(b'{"result":"success","series":[1]}',200,req.full_url)
            raise urllib.error.HTTPError(req.full_url,status,"error",{},io.BytesIO(b"denied"))
        kind="jiuyangongshe" if req.data is None else next(k for k,path,base in f._REQUESTS
             if req.full_url.endswith(path) and k.encode() in req.data)
        if bad==(kind,403):raise urllib.error.HTTPError(req.full_url,403,"error",{},io.BytesIO(b"forbidden"))
        return Response((raw/(kind+".raw")).read_bytes(),bad[1] if bad and bad[0]==kind else 200,req.full_url)
    return fetch

def sandbox(fetch,ok):
    with tempfile.TemporaryDirectory(dir=w/"cases") as tmp,patch.object(urllib.request,"urlopen",fetch):
        try:r=f.capture_public_fupan(tmp,day,sleeper=lambda _:None)
        except (ValueError,urllib.error.HTTPError):
            assert not ok and not f._latest_path(Path(tmp)).exists()
            return
        assert ok and r["status"]==ok
        bundle=f.read_public_fupan(tmp,day)
        assert ("qingxu.json" in bundle["files"])==(ok=="READY")
        assert f.capture_public_fupan(tmp,day)["already_exists"]
        victim=Path(tmp)/r["files"]["plate.json"]["relative"]
        victim.write_bytes(b"broken")
        try:f.read_public_fupan(tmp,day)
        except ValueError:pass
        else:raise AssertionError("core drift")
if "--network" not in sys.argv:
    sandbox(fake([200]),"READY")
    sandbox(fake([403,200]),"READY")
    sandbox(fake([403,403]),"OPTIONAL_DEGRADED")
    for codes,bad in [([403,500],None),([401],None),([403,403],("amount",206)),
                      ([403,403],("strong",403)),([403,403],("jiuyangongshe",204))]:
        sandbox(fake(codes,bad),None)
    for source in ["getChartByQingxu", "getFupanByYidong", "www.jiuyangongshe.com"]:
        for destination in ["https://unrelated.invalid/path", "https://duanxianxia.com/unapproved"]:
            sandbox(fake([403,403],redirect=(source,destination)),None)
    print("PASS 6 cross-origin or moved-path 200 rejections")
    print("PASS healthy 7, one 403 then recovery, sustained 403, other HTTP blocked, hash drift, idempotency")
else:
    folder=w/"evidence"/("public-final-"+datetime.datetime.now().strftime("%H%M%S"))
    folder.mkdir()
    actual=urllib.request.urlopen
    statuses=[];endpoints=[]
    def observe(req,**kwargs):
        if "duanxianxia.com" in req.full_url:
            ctx=kwargs["context"]
            assert ctx.verify_mode==ssl.CERT_REQUIRED and ctx.check_hostname
        try:r=actual(req,**kwargs)
        except urllib.error.HTTPError as error:
            assert error.geturl()==req.full_url
            endpoints.append(error.geturl())
            statuses.append(error.code)
            raise
        assert r.geturl()==req.full_url
        endpoints.append(r.geturl())
        statuses.append(r.status)
        return r
    with patch.object(urllib.request,"urlopen",observe):
        r=f.capture_public_fupan(folder,day)
    bundle=f.read_public_fupan(folder,day)
    assert all(hashlib.sha256(blob).hexdigest()==r['files'][k]['sha256'] for k,blob in bundle['files'].items())
    board,stocks=_parse_dxx_board(json.loads(bundle['files']['plate.json'])['html'],day)
    assert board and stocks
    if r["status"]=="OPTIONAL_DEGRADED":
        assert statuses.count(200)==6 and statuses.count(403)==2 and len(statuses)==8
        assert r["qingxu"]["data_status"]=="CANNOT_CONFIRM" and "qingxu.json" not in bundle['files']
        assert r["core_http_status"]==dict.fromkeys(f._CORE,200)
    else:assert r["status"]=="READY" and statuses.count(200)==7
    path=folder/"capture.json"
    path.write_text(json.dumps(dict(receipt=r,http=statuses,endpoints=endpoints,boards=len(board),stocks=len(stocks),natural=False,
                                   store_scope="ISOLATED",verified=True),indent=2))
    path.chmod(0o400)
    print("PASS live TLS",statuses,r["status"],len(board),len(stocks),path,hashlib.sha256(path.read_bytes()).hexdigest())
