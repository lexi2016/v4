"""Launch one sealed source binding followed by exactly one OOS evaluator process."""

import json
import os
from pathlib import Path
import subprocess
import sys

from bind_oos_incumbents import LOCK, OOS, PRIOR_OOS_MANIFEST, REVIEW
from bind_is_incumbents import ROOT, W2, digest, load


def profile_after_lock(lock_sha):
    review = load(REVIEW)
    base_profile = ROOT / "control/is.bound.sandbox.sb"
    if (digest(LOCK) != lock_sha or review.get("lock_sha256") != lock_sha
            or review.get("approved") is not True
            or review.get("launcher_code_sha256") != digest(Path(__file__))
            or review.get("is_profile_sha256") != digest(base_profile)):
        raise ValueError("Independent approval for the exact IS lock is required")
    if any((OOS / marker).exists() for marker in ("OOS_BINDING_ATTEMPT_USED.json", "OOS_ANALYSIS_ATTEMPT_USED.json")):
        raise FileExistsError("OOS one-pass custody already consumed")
    pins = W2 / "W2_R10_CUSTODY_SOURCE_PINS.json"
    metadata = load(pins)
    assert metadata["cutoff"] == "2026-12-04"
    paths = {pins, PRIOR_OOS_MANIFEST}
    paths.update(Path(item["path"]) for item in metadata["base_files"])
    for key in ("b1_year_shards", "pft_year_shards"):
        assert set(metadata[key]) == set(map(str, range(2008, 2027)))
        paths.update(Path(item["path"]) for item in metadata[key].values())
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing direct post-lock source file: {path}")
    profile = ROOT / "control/oos.sandbox.sb"
    base = base_profile.read_text(encoding="utf-8")
    with profile.open("x", encoding="utf-8") as out:
        out.write(base)
        for path in sorted(paths):
            out.write(f'(allow file-read-data (literal {json.dumps(str(path), ensure_ascii=False)}))\n')
        target = json.dumps(str(OOS), ensure_ascii=False)
        out.write(f"(allow file-read-data (subpath {target}))\n(allow file-write* (subpath {target}))\n")
        closed = json.dumps(str(ROOT / "is"), ensure_ascii=False)
        out.write(f"(deny file-write* (subpath {closed}))\n")
    return profile


def launch(sha):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "OMP_NUM_THREADS": "4",
           "OPENBLAS_NUM_THREADS": "4", "VECLIB_MAXIMUM_THREADS": "4"}
    executable = str(Path(sys.executable))
    control = ROOT / "control"
    profile = profile_after_lock(sha)
    command = ["/usr/bin/time", "-l", "/usr/bin/sandbox-exec", "-f", str(profile), executable, "-B"]
    phases = (
        ("BIND_INCUMBENTS_OOS.log", [str(control / "bind_oos_incumbents.py"), sha]),
        ("ONE_PASS_OOS.log", [str(ROOT / "research/run_loop.py"), "oos",
                              "--manifest", str(OOS / "OOS_INPUTS_BOUND.json"), "--out", str(OOS / "full"),
                              "--lock", str(LOCK), "--lock-sha", sha,
                              "--custody-attempt", str(OOS / "OOS_ANALYSIS_AUTHORIZATION.json")]),
    )
    for name, arguments in phases:
        with (OOS / name).open("x", encoding="utf-8") as log:
            subprocess.run(command + arguments, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)


if __name__ == "__main__":
    launch(sys.argv[1])
