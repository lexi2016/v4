"""Independent importer. Only pre-pinned year partitions, no provider reader or price database."""
from .io import END, INPUT, PIT, ROOT, pd, pq, record, save, table, verified

FIELDS = {
    "st": ["is_st_bao", "st_flag", "risk_bits", "risk_disagreement"],
    "trade": ["trade_status", "status_disagreement", "same_day_suspend_resume"],
    "industry": ["industry"],
    "mv": ["total_mv", "circ_mv", "float_share", "source_id", "arithmetic_warning"],
}
KEY = ["trade_date", "ts_code"]


def import_partition(name, spec):
    src, _, year = name.partition("_")
    assert src in ("status", "industry", "mv", "derived")
    if year:
        assert 2015 <= int(year) <= int(END[:4])
    layers = ["st", "trade"] if src == "status" else ["mv" if src == "derived" else src]
    file = pq.ParquetFile(spec["path"], pre_buffer=False)
    for group in range(file.num_row_groups):
        stats = file.metadata.row_group(group).column(file.schema.names.index("trade_date")).statistics
        assert stats.has_min_max and stats.null_count == 0 and stats.max <= END.replace("-", "")
        assert not year or stats.min[:4] == stats.max[:4] == year
    verified(spec)
    cols = KEY + sum([FIELDS[k] for k in layers], [])
    raw = file.read(columns=cols, use_threads=False).to_pandas()
    assert raw.trade_date.str.fullmatch(r"\d{8}").all()
    assert raw.trade_date.max() <= END.replace("-", "")
    raw = raw.loc[raw.ts_code.str.match(r"^\d{6}\.(SH|SZ)$", na=False)]
    assert not raw.duplicated(KEY).any()
    result = []
    for layer in layers:
        data = raw[KEY + FIELDS[layer]].copy()
        if layer == "mv":
            data["derived"] = src == "derived"
        item = table(layer + "_" + (year or "derived"), data, PIT)
        item.update(layer=layer, source=name, rows=len(data), min_date=data.trade_date.min(),
                    max_date=data.trade_date.max(), days=data.trade_date.nunique())
        if layer == "mv":
            item["warnings"] = int(data.arithmetic_warning.sum())
        if layer == "st":
            unknown = data.loc[(data.ts_code == "000995.SZ") & data.st_flag.isna()]
            item["withheld"] = [len(unknown), unknown.trade_date.min() if len(unknown) else None,
                                unknown.trade_date.max() if len(unknown) else None]
        result.append(item)
    return result


def build():
    PIT.mkdir(exist_ok=True)
    assert not list(PIT.iterdir())
    files = []
    for name, spec in INPUT["slices"].items():
        files.extend(import_partition(name, spec))
        print(name, files[-1]["rows"], files[-1]["max_date"], flush=True)
    assert sum(x.get("warnings", 0) for x in files) == 7
    assert sum(x["rows"] for x in files if x["source"] == "derived") == 13
    assert {x["layer"] for x in files} == set(FIELDS)
    manifest = dict(registry=INPUT["registry"]["sha256"], files=files, max_date=max(x["max_date"] for x in files),
                    open_count_gt_20211231=0, quotes=False, reader_import=False)
    assert manifest["max_date"] == "20211231"
    save(PIT / "manifest.json", manifest)
    print(record(PIT / "manifest.json"))


if __name__ == "__main__":
    build()
