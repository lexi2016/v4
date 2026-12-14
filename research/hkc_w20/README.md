# HKC W20 R04 · 2026-12-14

WATCH_ONLY / NO_GO. Root writer, separate ledger, radar and retrieval reviews. Baseline commit 00d26a6e318fcbf37e4cde560659885d885ea766. No deployment. M=3. Keep R03 COMBO as an external frozen reference. See summary.json, rounds.csv and common/README.md.

## DEV

* Use the existing HK-only R07 pins and R09 historical PIT archive. Set B to R07 root, A to R09, W to a new isolated output with dev/stats, and DEV, BARS, Y, J, PROXY, PANEL_PYTHON as in the verified R07 intake. Run bash dev/run.sh canary then full. Never run without the macOS sandbox. Use bash checks/check_j.sh after replay. Run checks/ledger.py on dev/stats via PANEL_PYTHON. dev/concentration.py accepts the R02 stats path, an output directory and tags BUFFER F1. PREVIOUS run outputs must be kept separate. The 100-share unit and settlement-service clock are proxies. Leave-outs keep other trades and weights fixed.

Only the unchanged R03 account and ledger conventions are reused. WIDE uses RS 65/35 percentiles, DELAY uses the first confirmed retrace and CAP20 uses 20% target with an 18% next-open trim. The latter is not a guaranteed mark-to-market ceiling. Use checks/rounds.py with an output dir and four ordered run roots to reconcile outputs. No market gate, individual stop, breakout-day J veto, 2026 data or text retrieval in DEV.

## HK-only retrospective radar

Run radar4/scan.py with R01 ops, an isolated output and canary then frozen. Run radar4/review.py with the same two paths for the post-observation revision. Only then place the user observation in observed1404.csv and run radar4/outcome.py on the output directory. This is a fixed 2026-01-01 to 2026-12-11 replay, with 174 sessions actually available. The universe is the 12/14 roster. Never infer a true 52-week percentile or pre-event out-of-sample validation. The long-window correction only accepts September 4 closes verified against the full-close receipt and rejects damaged high/low fields. The later positive-body undercut rule was introduced after the outcome was known. No scheduled job consumes this branch.

## Announcement sidecar

Use notice/expand.py only for staging the constrained public HKEX subset, with HKC root, R02 top100 CSV, R03 bge and stage canary/full/extra. Preserve R03 pins. extra.txt is the union of both technical scans, without HK. The HKC folder holds inventory, pdf and map.json. Use the frozen MAC runtime with HF offline, CPU torch and PDFium. See common/README.md. Run notice/dual.py with HKC, prior bge, pool, pinned local_model_manifest.json, and a fresh slot under sandbox-exec with network denied. Then run notice/crosscheck.py on prior bge and slot, notice/attach.py with HKC, prior, pool, slot, card and the exact HK calendar through D-1. Run checks/offline_smoke.py with the slot parent’s parent, model manifest and slot name in the same sandbox. Selective text coverage only. Reject optimized Python. See the evidence receipt for the final run.

## Legacy operations pending natural verification

* Keep the original until the 12/15 conditional decision. For isolated verification apply ops/r3.patch with patch -p1 to an isolated copy of the W18 R3 verifier (SHA 22a05d05f5927f6e649c838d26198f1922344433a13bf27c89a5131b5dd3a5df). Set CANDIDATE to its temporary directory, WITNESS to the verified R3 fixture root and PYTHONPATH to the candidate, ops and existing V5 tools roots. Use PANEL_PYTHON -B ops/check_r3.py separately with 2026-12-14 and 2026-12-15. Test dates are synthetic. V5 marker diff targets v5_hk_catalyst.py SHA f9caa01982e8372a292c3bb0ba27f9846913e8855bdedbde2dc546c969294e2d. Both candidates need hk_sessions.py. Run unittest test_calendar test_pages from ops under network denial. No release step. The provisional 2027 HK window requires HKEX dated event screening and two exactly dated rosters before research output. It cannot establish Southbound eligibility. Event ambiguity may suppress valid observations. Future natural acceptance is separate.
