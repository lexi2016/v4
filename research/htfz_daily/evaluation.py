"""Immutable account -> forward audit, with no writable account object in the evaluator."""
from .exposures import prepare, r02_structure, risk_table, signal_distribution
from .io import ARCHIVE, ROOT, pd, read, save, sha, table
from .outcomes import waves, seed_diagnostics, opportunity_set, blockade


def data(name):
    return pd.read_parquet(ARCHIVE / (name + ".parquet"))


def execute(v):
    sealed = read(ARCHIVE / "sealed.json")["files"]
    assert all(sha(ARCHIVE / k) == digest for k, digest in sealed.items())
    keys, censuses = waves(v)
    result = {"waves": censuses, "risks": {}, "industry": {}, "distribution": {}, "block": {}}
    print("waves sealed", len(keys), flush=True)
    decisions = seed_diagnostics(v)
    valid = decisions[decisions.result == "CONFIRM"]
    assert ((valid.a < valid.b) & (valid.b < valid.finish) & (valid.finish - valid.a).between(3, 6)).all()
    lookup = valid.groupby(["i", "finish"]).a.min().to_dict()
    books = read(ARCHIVE / "accounts.json")
    pairs = set()
    for tag in books:
        lots = data(tag + "_lots")
        pairs.update(zip(lots.i, lots.decision))
        if "_A_" in tag:
            result["block"][tag] = blockade(v, tag, decisions, keys, data)
    print("post-seal anchor counts complete", len(decisions), flush=True)
    result["free"] = opportunity_set(v, keys, data)
    print("independent 75bp checks complete", flush=True)
    result["coverage"] = prepare(v)
    legacy = r02_structure(v, pairs)
    for tag in books:
        lots = data(tag + "_lots")
        result["risks"][tag], result["industry"][tag] = risk_table(v, tag, lots, lookup, legacy)
        if "_A_" in tag:
            result["distribution"][tag] = signal_distribution(v, tag, data(tag + "_ranking"))
    save(ARCHIVE / "diagnosis.json", result)
    assert all(sha(ARCHIVE / k) == digest for k, digest in sealed.items())
    files = {f.name: sha(f) for f in ARCHIVE.iterdir() if f.is_file() and f.name not in sealed}
    save(ARCHIVE / "evaluation.json", dict(files=files, lock=sha(ROOT / "checks/evaluation.lock.json")))
