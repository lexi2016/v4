"""Real BGE query and negative isolation checks, on this run only."""
import sys,socket,errno,json
from pathlib import Path
if not __debug__:raise RuntimeError('assertions required')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'notice'))
from dual import core,model_from
def denied():
    try:
        with socket.socket() as s:
            s.settimeout(.2)
            s.connect(('127.0.0.1',1))
    except OSError as e:
        if e.errno not in (errno.EPERM,errno.EACCES):raise
        print('sandbox deny network loopback',e.errno,flush=True)
        return
    raise RuntimeError('network permitted')
def check(root,manifest,slot):
    denied()
    model,revision=model_from(manifest)
    def search(query,code,project='HKC',market='HK',name=slot):
        return core.search(root,project,market,name,model,revision,query,code)
    for args in [('HKC','A',slot),('V4','HK',slot),('HKC','HK','../other')]:
        try:search('test','KB',*args)
        except ValueError:continue
        raise RuntimeError('scope escaped')
    for code,query,topic in [('09678','購回股份交易日','buyback'),('02333','海外稅收政策補貼','event'),
                             ('01879','配售股份價格折讓','placing'),('KB','解禁代表股東已清倉嗎','memo')]:
        ranked=search(query,code)
        assert all(x['item']['code']==code for x in ranked)
        topics=[x['item']['topic'] for x in ranked[:3]]
        print(code,topics,round(ranked[0]['score'],5))
        assert topic in topics
    assert not search('test','UNKNOWN')
    print('PASS scope negative 3, queries 4 and missing issuer 1')
if __name__=='__main__':check(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
