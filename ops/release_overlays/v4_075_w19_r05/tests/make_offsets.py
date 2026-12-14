from pathlib import Path
import gzip,json,hashlib
a=Path('assets');b=gzip.decompress((a/'research.json.gz').read_bytes())
pos=b.index(b'"items":[',b.index(b'"zsxq_hourly":{'))+9
offsets=[]
for row in json.loads(b)['zsxq_hourly']['items']:
 raw=json.dumps(row,ensure_ascii=False,separators=(',',':')).encode()
 assert b[pos:pos+len(raw)]==raw
 offsets.append([pos,len(raw)])
 pos+=len(raw)+1
out=json.dumps(offsets,separators=(',',':')).encode()
target=a/'offsets.json'
if not target.exists():target.write_bytes(out);target.chmod(0o400)
assert target.read_bytes()==out
print(len(offsets),len(out),hashlib.sha256(out).hexdigest())
