# HKC W20 R06 · 2026-12-14

WATCH_ONLY / NO_GO. Research candidate only. See TOMBSTONE.md and summary.json. The prior R04 source and notes remain at 820d14300352cb004889662ccddb80ae063dd117. The archived rounds.csv covers R01–R04 only.

## DEV final audit

Three arms were locked before execution. H60 and H80 retain the daily RS buffer. MONTH takes the most recent eligible signal per issuer over the month, rechecks eligibility and RS at the last service close, then enters, exits and trims at the next month's first service open. No daily turnover budget or rolling expiry in MONTH. The calendar and 100-share execution units are research proxies. Static exclusions keep the other trades fixed. The R03 COMBO is a stored comparator.

The macOS Seatbelt run used the existing R07 allowlist, R09 PIT archive and PANEL_PYTHON. See dev/run.sh and the external evidence manifest. For audit only, checks/ledger.py consumes the isolated run ledger. checks/verdict.py takes five ordered run roots R01 R02 R03 R04 R06 and reads their DEV ledgers. The strategy family is retired. Do not launch further variants.

## Isolated 2026 HK research

The local runner flow6/daily.py accepts the dedicated HK flow root, slot and approved freeze.json digest. It checks the local HK configuration, financial evidence, scripts, calendar and HKT clock. Only the scheduled 0820 slot stages official HKEX titles, scans at most 35 issuers and starts the network-denied embedding subprocess. Minute-only records stamped 08:20 are quarantined. Historical financial statements and the IPO registry are checked separately from in-window events. Mandatory evidence gaps or non-clear lock flags remove the issuer. A maximum of 8 catalyst and 5 + 5 pure technical rows are kept.

On 15 Dec the roster is 14 Dec, explicitly isolated. 0842 verifies HK057 original launch, first attempt, receipt and signed inputs before accepting the separate card. 1130 and 1430 track the Sina list and accepted card. 1615 appends one dated ledger shard and recheck list only with a valid card and reconciled V4 prices. Read only dated successful slot directories. Hidden staging and failed directories are excluded. Never retry a missed or failed slot manually. Five blind sessions start on 15 Dec. Monitoring ends at the 2026 data boundary.

For offline tests use PANEL_PYTHON -B -m unittest -v test_flow from flow6 in a network-denied sandbox. Selected calendar tests are listed in the external receipt. The inherited V5 and R3 candidates have not been installed by R06. This branch carries no private model, panel copies, user config, natural receipts or production change.
