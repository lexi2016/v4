# HKC W20 R03 · HK research only

WATCH_ONLY / NO_GO. Three DEV arms, no fitting, no live changes. See summary.json. R02 source is frozen at b344b0eb4e8a02cd86a867ecd8f62dd2c878f3ba. The evidence bundle includes the pre-registered rules, both timing checks, results, contribution tables and independent ledger. R02 BUFFER is reused. No market gate or BGE inputs enter the DEV replay.

## Reproduction

* Use the existing HK-only R07 pins and R09 historical PIT archive. Set B to R07 root, A to R09, W to a new isolated output with dev/stats, and DEV, BARS, Y, J, PROXY, PANEL_PYTHON as in the verified R07 intake. Run bash dev/run.sh canary then full. Never run without the macOS sandbox. Use bash checks/check_j.sh after replay. Run checks/ledger.py on dev/stats via PANEL_PYTHON. dev/concentration.py accepts the R02 stats path, an output directory and tags BUFFER F1. PREVIOUS run outputs must be kept separate. The 100-share unit and settlement-service clock are proxies. Leave-outs keep other trades and weights fixed.
* notice/acquire.py is optional public staging only. Use the R02 top100_r02.csv, R01 hkex.json, a fresh staging root with pdf subdirectory and stage as arguments. The frozen revision requires the original inventory JSON and PDF bytes pinned in notice/batch.json. Transport failures and unrelated staged PDFs cannot authorize ingestion. For the actual offline experiment use the local model environment with sentence-transformers, pypdfium2 and CPU torch. Execute the following from this directory. Use absolute resolved paths. HF and model downloads are disabled. No account inference or service changes.

```sh
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' "$BGE_PYTHON" -B notice/offline.py "$STAGED" "$POOL" "$MODEL_MANIFEST" "$NEW_OUTPUT" six
"$PANEL_PYTHON" -B notice/evaluate.py "$NEW_OUTPUT"
/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)' "$BGE_PYTHON" -B notice/query.py "$NEW_OUTPUT" "$MODEL_MANIFEST" 03310 '基石投資者解禁股份數目和日期'
```

* Use canary in place of six with a separate output first. query.py also accepts KB for three curated project lessons. Text rules extract candidates before cosine ranking. Read issuer, date, table unit, page, share class and legal terms before use. No-hit is UNKNOWN. No OCR, complete annual coverage or sell-pressure inference.
* Do not install patches. For isolated verification apply ops/r3.patch with patch -p1 to an isolated copy of the W18 R3 verifier (SHA 22a05d05f5927f6e649c838d26198f1922344433a13bf27c89a5131b5dd3a5df). Set CANDIDATE to its temporary directory, WITNESS to the verified R3 fixture root and PYTHONPATH to the candidate, ops and existing V5 tools roots. Use PANEL_PYTHON -B ops/check_r3.py separately with 2026-12-14 and 2026-12-15. Test dates are synthetic. V5 marker diff targets v5_hk_catalyst.py SHA f9caa01982e8372a292c3bb0ba27f9846913e8855bdedbde2dc546c969294e2d. Both candidates need hk_sessions.py. Run unittest test_calendar test_pages from ops under network denial. No release step. The provisional 2027 HK window requires HKEX dated event screening and two exactly dated rosters before research output. It cannot establish Southbound eligibility. Event ambiguity may suppress valid observations. Future natural acceptance is separate.
