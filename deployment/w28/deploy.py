"""Retired one-shot deployment. Never replay its old PID, image or launchctl steps."""
import importlib.util
from pathlib import Path
import plistlib
import sys

job = Path.home() / "Library/LaunchAgents/com.lexi.v4core.r21-isolated-18874.plist"
argv = plistlib.loads(job.read_bytes())["ProgramArguments"]
manifest = Path(argv[argv.index("--manifest") + 1])
repo = manifest.parent / "source"
spec = importlib.util.spec_from_file_location("repo_freeze_guard", repo / "ops/repo_freeze_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
with guard.exclusive():
    guard.check()
    if sys.argv[1:] != ["check"]:
        raise PermissionError("NO_CUTOVER_POLICY=ACTIVE")
    print("NOOP retired deployment, maintenance gate open")
