"""Small, data-only projections served by the existing revalidating asset mounts."""
from hashlib import sha256
import json
import re
from ops.minute_store import atomic, check, wire, stamp, raw, digest, HOME, SAFETY
from ops.minute_scope import read

STATIC = HOME / "candidates/v4-034-research-feed-web-20261208-3e523bda/static"


def svg(doc):
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 388" width="960" height="388">',
           '<title>全市场分钟线 · 收盘核对</title><rect width="960" height="388" fill="#101b2c"/>',
           '<g font-family="PingFang SC, sans-serif" fill="#ebf4ff">',
           '<text x="36" y="54" font-size="27">全市场分钟线　/　收盘核对</text>']
    for x,label in zip((36,202,362,477,592,702),("市场","交易日","应收","实收","隔离","分钟行数")):
        out.append(f'<text x="{x}" y="103" font-size="16" fill="#a8bbd2">{label}</text>')
    for lane,y in (("A",153),("HK",231)):
        item = doc["markets"].get(lane)
        label = "沪深北 A 股" if lane=="A" else "港股通"
        out.append(f'<text x="36" y="{y}" font-size="20">{label}</text>')
        if item is None:
            out.append(f'<text x="202" y="{y}">待采集</text>')
            continue
        for x,k in zip((202,362,477,592,702),("day","expected","received","quarantined","rows")):
            color = "#ffba76" if k=="quarantined" and item[k] else "#73e0c9"
            out.append(f'<text x="{x}" y="{y}" font-size="21" fill="{color}">{item[k]}</text>')
        out.append(f'<text x="202" y="{y+24}" font-size="13" fill="#a8bbd2">SHA-256　{item["sha256"]}</text>')
    out.extend([f'<text x="36" y="309" font-size="16">更新于 {doc["updated_at"]}　｜　仅供研究　｜　未复权</text>',
                '<text x="36" y="350" font-size="15" fill="#a8bbd2">应收按各市场正式日线面板合格名单统计，隔离含缺行、异常和无成交标的。</text></g></svg>'])
    return "".join(out).encode()


def validate(root, key, item):
    check(item["lane"] == key and key in ("A","HK") and re.fullmatch("[0-9]{8}",item["day"])
          and all(re.fullmatch("[a-f0-9]{64}",item[k]) for k in ("identity","sha256")), "SUMMARY_KEY")
    folder = root/item["day"]/key/item["identity"]
    full = read(folder/(item["sha256"]+".json"),item["sha256"])
    check(all(full[k]==item[k] for k in ("lane","day","expected","identity","rows","received","status"))
          and item["expected"]==item["received"]+item["quarantined"]
          and len(full["quarantine"])==item["quarantined"] and item["received"]>0
          and all(type(item[k]) is int for k in ("expected","received","quarantined","rows")), "SUMMARY_TOTAL")
    symbols=[s for part in full["parts"] for s in part["symbols"]]
    check(len(symbols)==len(set(symbols))==item["received"] and not set(symbols).intersection(full["quarantine"])
          and sum(part["rows"] for part in full["parts"])==item["rows"],"SUMMARY_MEMBERS")
    for part in full["parts"]:
        pin = part["sha256"]
        check(re.fullmatch("[a-f0-9]{64}",pin) and digest(folder/(pin+".parquet"))==pin, "BLOCK_SHA")


def projections_current(static, doc):
    check(doc["sha256"] == sha256(wire(doc["markets"])).hexdigest(), "INDEX_DRIFT")
    for rel, body in (("dist/assets/market-minutes.json", wire(doc)),
                      ("panel/market-minutes.svg", svg(doc))):
        path = static / rel
        if not path.is_file() or path.stat().st_size != len(body) or raw(path) != body:
            return False
    return True


def publish(root, results, static=STATIC):
    p = root/"manifest.json"
    old = json.loads(raw(p)) if p.exists() else None
    markets = dict(old["markets"]) if old else {}
    if old:
        check(old["sha256"] == sha256(wire(markets)).hexdigest(),"INDEX_DRIFT")
    for item in results:
        lane = item["lane"]
        prev = markets.get(lane)
        if prev:
            check(item["day"]>=prev["day"],"NO_REGRESSION")
            if item["day"]==prev["day"]:
                check(item["identity"]==prev["identity"] and item["received"]>=prev["received"],"OWNER_DRIFT")
        markets[lane] = item
    check(bool(markets), "NO_VALID_RESULTS")
    for key,item in markets.items():
        validate(root,key,item)
    doc = old if not results else dict(schema="v4.market_minutes.v1",markets=markets,updated_at=stamp(),**SAFETY,
               sha256=sha256(wire(markets)).hexdigest())
    body = wire(doc)
    check(len(body)<8192,"OVERSIZED_SUMMARY")
    if static==STATIC:
        check(static.resolve() == static and static.is_dir(),"STATIC_PATH")
        identity = json.loads(raw(static/"identity.json"))
        for rel in ("dist/assets/market-minutes.json","panel/market-minutes.svg"):
            check(rel not in identity["files"],"SIGNED_FRONTEND_FILE")
    if results:
        atomic(p,body)
    atomic(static/"dist/assets/market-minutes.json",body)
    atomic(static/"panel/market-minutes.svg",svg(doc))
    return doc
