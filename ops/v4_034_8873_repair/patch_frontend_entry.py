"""Project the tested date-initialization fix onto the exact serving bundle."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path


PREIMAGE_NAME = "main-MKCi5m7M.js"
PREIMAGE_SHA256 = "6255b6236e1ad2b0ca1a9d19ef3ecf93694c4e9daff64be9757bb2a7bb12e13e"
OLD = (
    'const[pe,ye]=await Promise.all([fetch("/api/v1/runs/date-list").then(ke=>ke.ok?ke.json():Promise.reject(new Error("request failed"))),'
    'fetch("/api/v4/research/dates").then(ke=>ke.ok?ke.json():null).catch(()=>null)]);'
    '_.value={...pe,research_dates:[...new Set([...pe.research_dates??[],...ye?.research_dates??[]])].sort()};'
    'const _e=C.get("date"),Ne=C.get("stage"),me=C.get("view"),Oe=de!==Y&&Fn(p.value)?p.value:"",xe=ie!==le;'
)
NEW = (
    'const tradingDates=fetch("/api/v1/runs/date-list").then(ke=>ke.ok?ke.json():Promise.reject(new Error("request failed")));'
    'const supplementaryDates=fetch("/api/v4/research/dates").then(ke=>ke.ok?ke.json():null).catch(()=>null);'
    'const pe=await tradingDates;'
    '_.value={...pe,research_dates:[...new Set([...pe.research_dates??[],..._.value.research_dates??[]])].sort()};'
    'const _e=C.get("date"),Ne=C.get("stage"),me=C.get("view");'
    'const mergeResearchDates=supplementaryDates.then(ke=>{if(!Array.isArray(ke?.research_dates))return;'
    '_.value={..._.value,research_dates:[...new Set([..._.value.research_dates??[],...ke.research_dates])].sort()}});'
    'if(me==="research")await mergeResearchDates;'
    'const Oe=de!==Y&&Fn(p.value)?p.value:"",xe=ie!==le;'
)


def project(dist: Path, output: Path) -> dict:
    if dist.resolve() == output.resolve():
        raise ValueError("Output must be separate from the exact serving preimage")
    raw = (dist / "assets" / PREIMAGE_NAME).read_bytes()
    if hashlib.sha256(raw).hexdigest() != PREIMAGE_SHA256:
        raise ValueError("Serving entry preimage SHA-256 mismatch")
    old_anchor, new_anchor = OLD.encode(), NEW.encode()
    if raw.count(old_anchor) != 1:
        raise ValueError("Serving entry date anchor must occur exactly once")
    new_bundle = raw.replace(old_anchor, new_anchor)
    digest = hashlib.sha256(new_bundle).hexdigest()
    new_name = f"main-{digest[:12]}.js"
    html = (dist / "index.html").read_bytes()
    old_src = f'src="/assets/{PREIMAGE_NAME}"'.encode()
    if html.count(old_src) != 1:
        raise ValueError("Serving HTML entry must occur exactly once")
    output.mkdir(parents=True, exist_ok=True)
    (output / "assets").mkdir(exist_ok=True)
    destination = output / "assets" / new_name
    destination.write_bytes(new_bundle)
    subprocess.run(["node", "--check", str(destination)], check=True)
    html_after = html.replace(old_src, f'src="/assets/{new_name}"'.encode())
    (output / "index.html").write_bytes(html_after)
    return {"asset": str(destination), "asset_sha256": digest, "asset_preimage_sha256": PREIMAGE_SHA256,
            "index_sha256": hashlib.sha256(html_after).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(project(args.dist, args.output), ensure_ascii=False))
