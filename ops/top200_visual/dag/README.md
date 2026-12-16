# TOP200 Hub W8 evening research

The installed Hub uses the existing frozen A-only calendar, card evaluator and close reader. The two weekday schedules are 19:00 and 08:25 for the card, 20:00 and 08:30 for the plan. All times use Asia/Shanghai. The 16:30–17:05 manual transition on 16 December requires the verified G4DAY input for the prior session and the explicit 20261217 target. It only binds facts. Older generations remain under the staging root in `.v2_generations`.

The W8 issuer and morning verifier share `inputs/v5-222/YYYY-MM-DD.plan.json`. Read the marker last. Apply the signed overnight review as an exclusion overlay and retain the original digest. Missing or incomplete V5 evidence stops issuance or review. The W6 authority still requires its independent three pins. The V5-222 plan carries no W6, production, or order authority.

The candidate requires the deployed Hub runtime modules. Test from an isolated non-production directory with PANEL_PYTHON, a new HUB_DAG_TEST_ROOT, and the existing network-denied profile. The 16 fixture cases cover the transition origins, day binding, digest, partial notices, late and incomplete inputs, evening plan readback, gate evidence, W6 isolation and incremental review. Actual market inputs and launchd firing require distinct evidence. The restore test uses a private fixture and mocks service calls.

The dated migration utility is for this deployment only. Its restore command checks the installed hashes, keeps superseded bridge registrations offline, and preserves newer source generations. Do not repeat deployment or apply an old transition package. The 12/16 legacy archive retains the source paths and restore manifest.
