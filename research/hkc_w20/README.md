# HKC W20 R02

WATCH_ONLY / NO_GO. No fitting or trading. Independent review limits are in summary.json.

* ops/radar.py extends the HK032 08:31 calendar through 2027-12-31. The HK057 calendar digest, daily official closure evidence and exact dated mainland exchange Southbound rosters are mandatory. Existing V5 is separately limited to 2026. No R3 or 08:39 edits. Run test_radar.py offline only with reviewed local fixtures. Natural evidence starts separately on 2026-12-15.
* card/bounded.py locks the signed 2026-12-14 HK pool and the 2026 YTD window through Dec 11. Legacy acquisition is disabled. matched.py permits only hash-matched capped segments. audit_card.py, equivalence.py, notices.py and summarize.py produce observations. Neither complete 250-bar coverage nor original formula equivalence is certified. Run test_boundary.py offline.
* dev/cost_bridge.py diagnoses the previous C before the three frozen experiments. The macOS sandbox launcher dev/run.sh requires the HK-only R07 environment, R09 PIT and baseline files and a fresh output root W. Use canary then full. Independent accounting and control comparisons are in recount.py. The run bundle includes the frozen plan, input hashes, logs, holdings and results. No sealed history, model fitting, stock-level stops or deployment.
