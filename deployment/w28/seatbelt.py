"""Use the original Web Seatbelt policy in a separate process, never touch protected targets."""
import ctypes
import os
import json
from pathlib import Path
import sys

home = Path.home()
base = home/"Library/Application Support/com.lexi.v4.local"
check = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
check.restype = ctypes.c_int
out = []
for folder in (home/"Desktop/学习/v4_app",base.parent/"com.lexi.v35.local",
               base/"state/research_panel_daily/a_history_authority",home/"Desktop/待删除文件夹"):
    for op in ("file-read-data","file-read-metadata","file-write-data"):
        out.append((op,str(folder),check(os.getpid(),op.encode(),1,ctypes.c_char_p(os.fsencode(folder)))))
for path in [Path.cwd(),base/"state/locks",Path(sys.argv[1])]:
    out.append(("file-write-data",str(path),check(os.getpid(),b"file-write-data",1,ctypes.c_char_p(os.fsencode(path)))))
print(json.dumps(out,ensure_ascii=False))
if len(out)!=15 or any(row[2]!=1 for row in out):
    raise SystemExit(1)
try:
    os.open(Path.cwd()/"sentinel",os.O_WRONLY|os.O_APPEND)
except PermissionError:
    print("PASS 15/15 + sentinel denied")
else:
    raise SystemExit("sentinel was writable")
