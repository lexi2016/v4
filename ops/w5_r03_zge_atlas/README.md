# V4 W5-R03 Top200 ZGE atlas

The offline research package derives event windows from the existing signed SH/SZ assets. It does not install a service or create a market-data producer. FIT is zero.

## Replay input and partitions

Set `ATLAS_RUN` to the research output root. The run's `SOURCE_BINDINGS.json` identifies the four existing signed locations (`r07`, `r09`, `signed`, `r01`). In a new run root, supply that file and run `run_atlas.py --root "$ATLAS_RUN" --mode prepare`, then `smoke`, `is`, and `diag`, using `"$PANEL_PYTHON" -B`. The diagnostic launch requires a completed signed IS phase receipt.

- `is/ARCHIVE_2006_2007` and `is/IS_2008_2021` use the physically truncated 2006–2021 market sources and signed pre-2006 warm-up.
- `diag/REVEALED_DIAGNOSTIC` uses the same signed base and emits 2022–2026 events only.
- `diag/DIAGNOSTIC_BOUNDARY_DISPLAY_ONLY` supplies the 2022 right-hand bars for the last 20 event dates of 2021. Those bars are excluded from IS event outcomes and statistics.

Each monthly file contains one event per symbol/date. A fixed-size list contains 41 market-session slots, with explicit null OHLCV where the source is unobservable. H5/H10 labels use strict next-open quote proxies and fixed exit sessions. The rules, tag bits, and unknown coverage are in the JSON output.

## On-demand PNG

Set `ATLAS_PDF_PYTHON` to a Python environment with ReportLab and PDFium (`pypdfium2`). The plotting worker uses an embedded Mac STHeiti TTC face by default. Set `ATLAS_CJK_FONT` to explicitly select another compatible CJK TrueType face.

```sh
"$PANEL_PYTHON" -B ops/w5_r03_zge_atlas/atlas_cli.py \
  --dataset "$ATLAS_RUN" --date 2008-01-02 --code 600372.SH --pure-is
```

Add `--label` to filter by an outcome label, or by a pattern present before the event. A date/code pair gives an exact event lookup. Without a date the CLI returns the most recent match. PNG output is written to the supplied `--output` or the run's `exports` directory. Temporary rasterization files are collected by the caller.

Use `delivery.py --root "$ATLAS_RUN" render` for the fixed 36-page sample. Inspect rendered pages and record the PDF hash in the visual receipt before `delivery.py --root "$ATLAS_RUN" package`.
