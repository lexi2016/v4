# A-share workbench formula groups

The scheduler launch plist uses the current runtime role pin. Its daemon sets the manifest digest after checking that role. The original formula adapter indexed a static digest that was absent in that mode. In the role-bound flow the adapter now verifies the live role, app, release ID, path and digest against the launch binding. It retains static digest checks for the original flow.

Isolated tests used the real scheduler verifier with only its process start timestamp stubbed, the accepted daily product and a stub at the calculation boundary. The original code failed before calculation. The adapter reached that boundary and rejected nine invalid bindings. These tests do not attest an execution of the formulas, a publication, or next-day continuity.

A separate test called the original child environment builder at 15:40, 16:10, 16:30 and 16:40. It started isolated Python probes in place of dispatch. All four inherited digests matched. All four missing-digest controls exited 3. No workloads were started.
