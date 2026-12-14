"""Separate close attribution for 12/14. No outcome data imported into the screen."""
import sys
from pathlib import Path
from datetime import date
from funnel import window,load,dump,sha
import card,journal
if not __debug__:raise RuntimeError('debug required')
def replay(root,out):
    w=window(date(2026,12,14))
    facts=load(root/'final14/facts.json')
    titles=load(root/'final14/titles.json')
    screen=load(root/'review14.json')
    ipo=card.ipo_check(w,screen['selected'])
    c=card.build(screen,facts,w.cutoff.isoformat(),'RETROSPECTIVE_ONLY',ipo)
    out.mkdir()
    dump(out/'ipo.json',ipo)
    dump(out/'card.json',c)
    src=load(root/'at1615.json')
    data=(root/'at1615.bin').read_bytes()
    assert src['sha']==sha(data) and src['received'].startswith('2026-12-14T16:15:')
    top=journal.check(data,w,'1615')
    x=journal.report(w,top,screen,c,titles,facts,out,'事后回放',set('HK.'+i for i in '03310 00668 02768 01511 03355 01879'.split()))
    print(x['matched'],x['liquid'],x['original_hits'],[(r['code'],r['tier']) for r in c['watch']])
if __name__=='__main__':replay(*map(Path,sys.argv[1:]))
