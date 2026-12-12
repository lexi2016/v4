"""Legacy V4 range reader adapter. Write only a bounded Arrow stream to stdout."""
import contextlib
import importlib.util
import sys
from types import SimpleNamespace as Namespace

from .io import INPUT, Path, ROOT, json, np, pa, read, record, verified


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def legacy_panel():
    keys = ("r08", "projection", "marketcode", "bounded", "previous_m2", "owner",
            "quotes", "cap_math", "float", "factors", "cutproof", "prev_readset")
    source = {k: verified(INPUT["old"][k]) for k in keys}
    archive = read(source["r08"])
    raw = read(source["projection"])
    assert raw["path"] == INPUT["price"] and len(raw["groups"]) == 16
    proofs = {}

    def capture(path, value):
        assert path.parent == ROOT and path.name in ("MARKET_PROOF.json", "runtime_readset_manifest.json")
        proofs[path.name] = value

    provider = source["quotes"].parent
    adapter = dict(R06=source["bounded"].parent, old=Namespace(fact=record, read=read), put=capture)
    sys.modules["governance20"] = Namespace(RUN=ROOT, R07=provider, **adapter)
    sys.modules["governance19"] = Namespace(RUN=provider, **adapter)
    sys.modules["audit18"] = Namespace(PRICE=Path(raw["path"]), BASE_MANIFEST=source["owner"],
                                      CASES=set(archive["market"]["cases"]), DEV="000547.SZ")
    reader = load(source["bounded"], "bounded18")
    eligibility = load(source["previous_m2"], "m2_19")
    market = load(source["marketcode"], "market20")

    def bounded(path, meta, footer, group, columns, datecol):
        assert 0 <= group < 16 and str(path) == raw["path"] and footer == raw["footer"]
        expected = raw["groups"][group]
        limits = reader.group_ranges(meta, group, columns, footer_start=footer["footer_start"])
        assert list(columns) == expected["columns"] and list(map(list, limits)) == expected["permitted_ranges"]
        values, audit = reader.read_group(path, meta, footer, group, columns, datecol)
        assert json.loads(json.dumps(audit)) == expected
        return values, audit

    market.read_group = bounded
    timelines, api = eligibility.load_cut(), eligibility.cap_api()
    market.load_cut = lambda: timelines
    panel, calendar, stats = market.market()
    assert stats == archive["market"] and proofs["runtime_readset_manifest.json"]["REF_observation_rows_read"] == 0
    mapped = np.full(len(panel), np.nan)
    dates = panel.trade_date.dt.strftime("%Y%m%d").to_numpy(dtype=np.int32)
    for symbol, ids in panel.groupby("ts_code", sort=False).indices.items():
        if symbol in timelines:
            shares, applied, _ = api.resolve(dates[ids], timelines[symbol])
            assert (applied <= dates[ids]).all()
            mapped[ids] = shares * 10000
    panel["legacy_shares"] = mapped
    print("IS stream", len(panel), len(calendar), "16 SHA verified groups, 0 REF groups", flush=True)
    return panel


def stream():
    with contextlib.redirect_stdout(sys.stderr):
        panel = legacy_panel()
        data = pa.Table.from_pandas(panel, preserve_index=False)
    with pa.ipc.new_stream(sys.stdout.buffer, data.schema) as writer:
        writer.write_table(data, max_chunksize=65536)


if __name__ == "__main__":
    stream()
