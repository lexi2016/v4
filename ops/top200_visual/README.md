# Top200 visual observations

This isolated observer takes date-scoped, local WebKit screenshots of existing A-share views. It cannot start a producer. A separate evidence sheet uses the W7-R10 approach and clearly identifies unconfirmed data. No business pass, publication permission, or formal TXT acceptance follows from pixel quality.

## Boundaries

Run only the six new user LaunchAgents via the same local PANEL_PYTHON and user Drive CLI. They use Monday through Friday launch times in the Mac Shanghai timezone, a pinned trading calendar, second offsets, and an exclusive day/slot claim. Skip after wake outside the designated minute. Preserve errors and partial uploads for manual resolution. No automatic reupload or readback after an acknowledged upload. Closed days and duplicate claims return 0 with a NOOP receipt. Technical failure returns 2 with a local failure receipt. Natural output is never written during --dry. WebKit communicates only with the approved read-only localhost origin. The optional evidence sheet cannot attest external issuers.

## Reproduce

From this directory run PANEL_PYTHON with -B -m unittest -v test_visual, then use node test_capture.cjs with NODE_PATH set to the managed Playwright modules. Provision with provision.py NEW_DIRECTORY NODE_EXECUTABLE CALENDAR using an isolated staging root with deps/node_modules/playwright, playwright-core and matching deps/webkit-2391. Then run visual.py 0836 --dry NEW_DIRECTORY with the same Python interpreter. Provision only generates configuration and unloaded plists. For installation use separate authorization, a private managed visual-w8r05b directory under the Hub research application support root, app containing visual.py and capture.cjs, the pinned deps directory, installed-config.json as config.json, calendar.json and logs. Load only previously absent labels after review. Verify the owner PID, arguments, intervals, paths and plist hashes without kickstarting jobs.

## Lifecycle

Top200 Hub owns the generation identified by the code digest. Consumers are Gemini and the owner. No retired label is replaced. Review on calendar rollover, contract change, or withdrawal. Keep prior evidence and any affected claim on failure. Only the owner may authorize bootout of these exact labels and subsequent retirement after checking consumers, reference counts, backups and protected paths. Worktree holds the reviewed source, with no live dependency. Logs have a fixed short record per slot and slot runs are exclusive. Review log use at 1 MiB per stream and retain daily originals, failed, partial and locked records for the owner. Review transient successful rehearsal files after three days. No automatic deletion or changes to other jobs.

## Delivery

Before any upload, if the local CLI cannot supply its identity, the observer may select the existing Drive for desktop profile pinned to the same account and the two expected folder IDs. An explicit account mismatch stops the run. Exclusive creation prevents replacement. The Google Drive file ID attribute is the initial acknowledgement. A pending ID stops the run with local evidence and no second upload. Only a terminal receipt binds the uploaded screenshots. The RUN prefix separates natural evidence from DRY evidence. The 2026 pinned calendar fails closed at year rollover.

### Transport guard

The CLI runs under the current macOS account with USER and LOGNAME derived from its UID, a pinned executable, the original keyring and configuration directory, and a sandbox rule denying removal of credentials and caches. Never invoke the unguarded CLI for a minimal-environment test. Select the pre-authorized DriveFS profile only on a pre-write transport failure. A mismatched account, name collision, uncertain create or pending ID never permits a second write. The fallback queues eligible images before waiting up to 75 seconds for their initial IDs, records partial progress and queues the final receipt only after all image IDs arrive. Exit 2 on incomplete delivery. Successful preflight does not certify a future slot.
