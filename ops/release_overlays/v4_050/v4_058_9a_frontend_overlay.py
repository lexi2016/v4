"""Build the verified 9A asset from the exact previous bundle and a date-bound projection.

The projection is a local input because it contains research data. This command
only writes to a new output file. It does not install or activate the asset.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import json

def pin(raw, expected):
    if sha256(raw).hexdigest() != expected:
        raise ValueError("Unexpected input bytes")
    return raw

def build(asset, projection, projection_sha256):
    old = pin(asset.read_bytes(),"38705b6fca0b47d95cb104658087c4d03ec38048d6f6fc1957f56ac4c386394b")
    bundle = old.decode("utf-8")
    verified_projection = pin(projection.read_bytes(), projection_sha256).decode("utf-8").strip()
    bound = json.loads(verified_projection)
    if not isinstance(bound.get("date"), str) or not isinstance(bound.get("a_pool", {}).get("hit_count"), int):
        raise ValueError("Projection has no date or claimed source-pool hit count")
    helper = "const exactClosePoolProjection=" + verified_projection + ";\n" + Path(__file__).with_name("v4_058_9a_source_pool.js").read_text()
    replacements=[
        ('async function we(){const C=r.date,y=r.publicationId,',
         helper+'\nasync function we(){const C=r.date,y=r.publicationId,'),
        ('throw new Error("收盘复盘日期或来源不可确认");u.value=De}catch(Te)',
         'throw new Error("收盘复盘日期或来源不可确认");let verified=De;try{verified=await fillExactClosePool(De,C,y)}catch(gap){verified={...De,source_pool_projection_gap:String(gap.message||gap)}}if(!se&&W===F&&r.date===C&&r.publicationId===y)u.value=verified}catch(Te)'),
        ('"已接入来源池汇总（"+t(fe.value)+"）"',
         '(u.value?.source_pool_projection_gap?"原生来源池（扩展汇总待核）":"已接入来源池汇总")+"（"+t(fe.value)+"）"'),
        ('function Mt(){const O=Ct();me.value=!1,U.value=!1,se.value=!1,w.value="",F.value=!1,ce.value=!0,Ue(O,{view:"a-top200",stage:null})}',
         '''let closeNavigation=0,returnPool=null;
async function Mt(){
  const request=++closeNavigation, original=window.location.href, pin=R.value;
  let date=Ct();
  if(typeof pin==="string"){
    try{
      const response=await fetch(_t("/api/v4/research/a-share/top200-hit",pin),{cache:"no-store"});
      if(!response.ok)throw new Error("最新收盘榜单待核");
      const data=await response.json();vt(data,pin);
      const latest=data.latest_available_date;
      if(!/^[0-9]{8}$/.test(latest)||data.requested_date!==latest||
        !data.dates?.some(row=>row.date===latest&&row.stocks?.length===200))throw new Error("最新收盘榜单待核");
      if(!date||date>latest||new URL(original).searchParams.get("view")!=="a-top200")date=latest;
    }catch(error){if(request===closeNavigation&&window.location.href===original)w.value=error.message;return;}
  }
  if(request!==closeNavigation||window.location.href!==original||R.value!==pin)return;
  if(!ce.value)returnPool={date:_.value,fixed:g.value};
  me.value=!1;U.value=!1;se.value=!1;w.value="";F.value=!1;
  Ue(date,{view:"a-top200",stage:null});ce.value=!0;
}'''),
        ('function ss(){ce.value=!1,Ye(),xt(b.value)}',
         '''function ss(){closeNavigation++;ce.value=!1;
  if(returnPool){g.value=returnPool.fixed;Ue(returnPool.date,{view:null,stage:b.value});returnPool=null;}
  Ye();xt(b.value);
}'''),
    ]
    for before,after in replacements:
        assert bundle.count(before)==1,before[:75]
        bundle=bundle.replace(before,after,1)
    start=bundle.index("async function we(){const C=r.date,y=r.publicationId,")
    end=bundle.index("function Ne(C){",start)
    bundle=bundle[:start]+'''let closePoolPendingKey=null,closePoolDeliveredKey=null;
async function we(){
  const date=r.date,pin=r.publicationId;
  const key=typeof pin==="string"?pin+":"+date:null;
  if(key&&(key===closePoolPendingKey||key===closePoolDeliveredKey))return;
  closePoolPendingKey=key;
  closePoolDeliveredKey=null;
  const seq=++F,current=()=>!se&&seq===F&&r.date===date&&r.publicationId===pin;
  i.value=!0;c.value="";u.value=null;
  try{
    let data=closeLatestSnapshot&&closeLatestSnapshot.publication_id===pin&&closeLatestSnapshot.requested_date===date
      ? closeLatestSnapshot:null;
    if(!data){
      const response=await fetch(_t("/api/v4/research/a-share/top200-hit?date="+encodeURIComponent(date),pin),{cache:"no-store"});
      if(!response.ok)throw new Error("收盘复盘来源待核（HTTP "+response.status+"）");
      data=await response.json();
    }
    if(!current())return;
    vt(data,pin);
    if(data.schema_version!=="v4.research.a_share_pool_top200.v1"||data.requested_date!==date||!Array.isArray(data.dates))
      throw new Error("收盘复盘日期或来源不可确认");
    try{data=await fillExactClosePool(data,date,pin);}catch(gap){data={...data,source_pool_projection_gap:String(gap.message||gap)};}
    if(current()){
      u.value=data;
      closePoolDeliveredKey=data.source_pool_projection_gap?null:key;
    }
  }catch(error){if(current())c.value=error instanceof Error?error.message:"收盘复盘读取失败";}
  finally{
    if(seq===F)closePoolPendingKey=null;
    if(current()){
      i.value=!1;await ms();m.value?.scrollIntoView?.({block:"start",behavior:"instant"});
    }
  }
}
'''+bundle[end:]
    anchors=[
        ('if(!date||date>latest||new URL(original).searchParams.get("view")!=="a-top200")date=latest;',
         'if(!date||date>latest||new URL(original).searchParams.get("view")!=="a-top200")date=latest;\n      if(request===closeNavigation&&R.value===pin)closeLatestSnapshot=data;'),
    ]
    for before,after in anchors:
        assert bundle.count(before)==1
        bundle=bundle.replace(before,after,1)
    content=("let closeLatestSnapshot=null;\n"+bundle).encode()
    return content


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset", type=Path)
    parser.add_argument("projection", type=Path)
    parser.add_argument("projection_sha256")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    content = build(args.asset, args.projection, args.projection_sha256)
    with args.output.open("xb") as f:
        f.write(content)
    print(sha256(content).hexdigest())

if __name__ == "__main__":
    main()
