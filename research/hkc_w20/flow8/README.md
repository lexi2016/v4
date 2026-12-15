# HKC W20 R08

This is an HK-only research release. Keep the original R06 freeze, including all economic parameters. The two permitted engineering migrations are pinned in engine_pins.json. Verify flow6.sha256 or flow7.sha256 from research/hkc_w20 before running any scheduled job. The original HKC owner retains all raw snapshots, immutable failed batches and rollback copies. The R08 owner should reassess this checkout after the blind period. Keep it while any scheduler depends on it.

The three unified patches apply to the previous HK-only publisher and receiver scripts. The publisher writes two immutable local files and the final atomic marker. HK057 validates source, session, clocks, row coverage, hashes and output layout without a Drive client. After local verification, backup.py archives the three paired inputs and three outputs separately and records individual acknowledgements. Failure leaves a pending record. A remote acknowledgement never counts as a local receipt.

The R07 receipt and execution clocks now accept the same inclusive HKT interval from 16:10:00 through 16:35:00. R08 retains the 12/15 failed slots. Recovery verified 20 unique closes against V4, 20 records of 14 keys each, 20 matching HK-only embeddings and two read-only exports. Missing authenticated cards leave official performance unknown. No natural credit was granted.

SOP 2.2 applies to the shadow only. It uses a stock-only roster, either turnover average, a separate B2 branch, volume-confirmed lows and short-history proxies. At the 12/15 close, 27 technical candidates yielded 23 for overnight review and four lockup holds. No automatic promotion is permitted.

## Validation

Run unittest discovery under PANEL_PYTHON with -B in flow6, flow7 and flow8, setting W6 to the R06 evidence root and making the local HK057 application and V5 tools importable for the pair test. The 6, 20 and 8 tests passed. The offline pair test needs the local 12/15 preparation log and uses a virtual clock for temporary files only. The 12/16 calendar dry run passed. Natural evidence remains outstanding. No trading, route change, fitting or sealed data access.
