"""Prepare new, initially inactive plists. Loading is a separate owner action."""
import json
import os
import plistlib
import sys
from pathlib import Path
from visual import ROOT, SLOTS, need, sha, identity, save

def manifest(slot, python, root):
    return dict(Label="com.top200.w8r05b.visual."+slot,
        ProgramArguments=[python,"-I","-B",str(root/"app/visual.py"),slot],
        WorkingDirectory=str(root/"app"),ProcessType="Background",
        EnvironmentVariables={"TZ":"Asia/Shanghai","PYTHONNOUSERSITE":"1"},
        KeepAlive=False,RunAtLoad=False,Umask=0o077,
        StartCalendarInterval=[dict(Weekday=n,Hour=int(slot[:2]),Minute=int(slot[2:])) for n in range(1,6)],
        StandardOutPath=str(root/"logs"/(slot+".stdout")),StandardErrorPath=str(root/"logs"/(slot+".stderr")))

if __name__=="__main__":
    os.umask(0o077)
    dest=Path(sys.argv[1]).resolve(strict=True)
    node=Path(sys.argv[2]).resolve(strict=True)
    cal=Path(sys.argv[3]).read_bytes()
    need((dest/"deps/node_modules/playwright").is_dir(),"MISSING_WEBKIT_DEPENDENCY")
    with (dest/"calendar.json").open("xb") as stream:
        stream.write(cal)
    cfg=dict(node=str(node),account_sha256=identity(),calendar_sha256=sha(cal))
    save(dest/"config.json",dict(cfg,deps=str(dest/"deps")))
    save(dest/"installed-config.json",dict(cfg,deps=str(ROOT/"deps")))
    out=dest/"plists"
    out.mkdir()
    for slot in SLOTS:
        item=manifest(slot,sys.executable,ROOT)
        with (out/(item['Label']+'.plist')).open('xb') as stream:
            plistlib.dump(item,stream)
