"""One-way handoff from the IS-only market adapter to a sealed, single execution."""
import importlib
import resource
import sys
import time

from .io import ARCHIVE, ROOT, PIT, INPUT, Path, gate_required, read, save, sha
from .panel import bind_layers, consume


def stage(name, frame):
    ticket = ROOT / "checks" / (name + ".lock.json")
    stop = time.monotonic() + 2400
    while not ticket.exists():
        if time.monotonic() > stop:
            raise TimeoutError(name)
        time.sleep(1)
    settings = read(ticket)
    for module, digest in settings["files"].items():
        assert sha(Path(__file__).with_name(module)) == digest
    assert settings["manifest"] == sha(PIT / "manifest.json")
    assert settings["gate"] == sha(ROOT / "checks" / "gate.json")
    marker = ARCHIVE / (name + "_start.json")
    save(marker, dict(stage=name, config=sha(ticket), source=INPUT["owner"]))
    job = importlib.import_module("." + name, __package__)
    job.execute(frame)
    print("complete", name, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, flush=True)


def main():
    gate_required()
    assert not (ARCHIVE / "accounts_start.json").exists()
    market = bind_layers(consume(sys.stdin.buffer))
    print("market", market.shape, "eligible", market.elig.sum(), "industry gaps", market.missing_industry,
          "RSS", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, flush=True)
    stage("accounts", market)
    stage("evaluation", market)


if __name__ == "__main__":
    main()
