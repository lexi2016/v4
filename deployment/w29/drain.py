"""Only match Python entrypoints, never shell text that mentions them."""
import re
import subprocess
from pathlib import Path

MODULES={"ops.run_v4_macos_scheduler","ops.run_v4_macos_scheduler_daemon",
         "ops.macos_research_panel_daily","ops.run_stage_center_nodes"}
SCRIPTS={"stage7_slot_supervisor.py","run_stage_center_nodes.py","plan_a_workbench_export_early.py",
         "export_align.py","macos_research_panel_daily.py","run_v4_macos_scheduler_daemon.py"}

def matches(command):
    m=re.match(r"^(?:/[^\n]*?/)?(?:Python|python(?:3(?:\.\d+)?)?)(?:\s+|$)", command)
    if not m:
        return False
    args=command[m.end():].lstrip()
    while args.startswith("-"):
        flag,_,args=args.partition(" ")
        args=args.lstrip()
        if flag=="-m":
            return args.split(" ",1)[0] in MODULES
        if flag in {"-","-c"}:
            return False
        if flag in {"-X","-W"}:
            args=args.partition(" ")[2].lstrip()
    return any(re.match(r"^(?:/[^\n]*?/)?"+re.escape(s)+r"(?:\s|$)",args) for s in SCRIPTS)


def active():
    # macOS comm is the process executable, not a string supplied to sh -c.
    rows=subprocess.check_output(["ps","-axo","pid=,comm="],text=True).splitlines()
    pids=[p[0] for line in rows if len(p:=line.strip().split(None,1))==2 and
          re.fullmatch(r"Python|python(?:3(?:\.\d+)?)?",Path(p[1]).name)]
    if not pids:
        return []
    details=subprocess.check_output(["ps","-ww","-p",",".join(pids),"-o","pid=,command="],text=True)
    return [p[0] for row in details.splitlines() if len(p:=row.strip().split(None,1))==2 and matches(p[1])]
