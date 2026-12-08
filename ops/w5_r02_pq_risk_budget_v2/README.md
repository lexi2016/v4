# V4 W5-R02 PQ risk budgets

Research-only replay of the signed R09 score and rank stream. The package lives under offline `ops`. It has an explicit run directory and installs no service or scheduled job.

## Entry points

Use the project's `PANEL_PYTHON` with `-B`. In the run directory, place `SOURCE_BINDINGS.json` with the four absolute source locations for this research execution. The `r07`, `r08` and `r09` keys point to signed run directories. The `r01` key points to the signed shadow contract file. The runner binds the original source SHA-256 values and stores the binding fingerprint in the frozen spec. The two current phase receipts, partial failures and post-review locks are retained in the run directory.

```sh
"$PANEL_PYTHON" -B ops/w5_r02_pq_risk_budget_v2/run.py prepare --root "$W5_R02_OUTPUT"
"$PANEL_PYTHON" -B ops/w5_r02_pq_risk_budget_v2/run.py is --root "$W5_R02_OUTPUT"
```

The IS entry point uses macOS Seatbelt, executes the regression tests and signed 10-session smoke, and locks the seven-account result. A separate reviewer assesses the completed lock. Record the independent review with its identity, disposition and exact lock hash under `control/PRE_DIAGNOSTIC_REVIEW.json`. When the review passes, the custody entry point validates the full signed R09 manifest fingerprint against its original claim and completion receipt. It then delegates the exclusive single historical diagnostic attempt to the frozen launcher.

```sh
"$PANEL_PYTHON" -B ops/w5_r02_pq_risk_budget_v2/diagnostic_custody.py --root "$W5_R02_OUTPUT"
"$PANEL_PYTHON" -B ops/w5_r02_pq_risk_budget_v2/delivery.py --root "$W5_R02_OUTPUT"
```

`delivery.py` requires the signed input, independent review and a successful one-pass diagnostic receipt. It verifies the resulting ten-member ZIP locally and writes a separate ZIP SHA-256 receipt. Failure receipts and retired candidate locks are kept as evidence. The research uses local signed assets and inherits the static proxy eligibility caveats.
