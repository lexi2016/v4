"""Create one HK-only namespace per day. Run under network denial."""
from pathlib import Path
import json
import re
import sys

from cases import FIELDS,sha
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'notice'))
from offline import model_from
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from common import local_search

def run(home,model_file,path):
    rows=[json.loads(x) for x in path.read_bytes().splitlines()]
    if (len(rows)!=20 or len({x['case_id'] for x in rows})!=20 or len({x['trade_date'] for x in rows})!=1
            or any(set(x)!=FIELDS or not re.fullmatch(r'HK\.\d{5}',x['code']) for x in rows)):
        raise ValueError("not HKC cases")
    topic='lesson'
    model,revision=model_from(model_file)
    panel=local_search.namespace(home,'HKC','HK','mistake_'+rows[0]['trade_date'].replace('-',''))
    result=local_search.index(panel,[dict(project='HKC',market='HK',code=x['code'][3:],topic=topic,
              text=json.dumps(x,ensure_ascii=False),case_id=x['case_id'],case_source=sha(path.read_bytes())) for x in rows],
              model,revision,{topic:'香港港股通 错题 漏选 建仓波 反转K 排雷 催化 流动性'})
    print(len(rows),revision,result)
if __name__=='__main__':
    run(*map(Path,sys.argv[1:]))
