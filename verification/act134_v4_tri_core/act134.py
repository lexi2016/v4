"""ACT-134 offline stage entrypoint, with separately guarded discovery and ablation."""
from collections import Counter
from datetime import datetime, timezone
import os
import sys

import numpy as np

from features import FEATURES, load_market, one_security
from inputs import CUTOFF, DISPATCH_SHA, OUTPUT, PURGE, WORK, digest, save_json, sources


def network_guard():
    accesses = Counter()

    def guard(event, _args):
        if event.startswith("socket."):
            accesses[event] += 1
            raise PermissionError("ACT-134 offline runner denies socket access")
    sys.addaudithook(guard)
    return accesses


def preflight():
    """Verify physical source loading and feature viability without routing or PnL."""
    evidence = {}
    pins = sources(mandatory_only=True)
    market = load_market(pins, 1, evidence)
    last_signal = market.row(market.signal_stop)
    spot = np.linspace(0, len(market.codes) - 1, 12, dtype=int)
    samples = []
    for symbol in spot:
        q = market.cube[symbol, :last_signal]
        values = one_security(q)
        samples.append({"ts_code": market.codes[symbol],
                        "finite_by_feature": dict(zip(FEATURES, np.isfinite(values).sum(axis=0).tolist(), strict=True))})
    feature_counts = {feature: sum(sample["finite_by_feature"][feature] for sample in samples)
                      for feature in FEATURES}
    if not all(feature_counts.values()):
        raise RuntimeError("Predeclared feature sample produced an unwarmed feature")
    signal_max = market.sessions[market.signal_stop - 1].date()
    observed = {"pool_rows": len(market.pool_symbols), "evaluation_sessions": len(market.sessions),
                "pool_symbols": len(market.codes), "max_decoded_date": CUTOFF.isoformat(),
                "maximum_signal_input_date": signal_max.isoformat(),
                "purge_dates": [x.date().isoformat() for x in market.sessions[-PURGE:]]}
    return {"status": "PASS_BOUNDED_FEATURE_SOURCE_PREFLIGHT", "dispatch_sha256": DISPATCH_SHA,
            "regime_routing": "NOT_RUN", "pnl": "NOT_RUN", "stage2_blind_run_count": 0,
            "observed": observed, "samples": samples, "physical_projection": evidence}


def main():
    verb = sys.argv[1] if len(sys.argv) == 2 else ""
    if os.environ.get("ACT134_SANDBOX_VERB") != verb:
        raise RuntimeError("Use the macOS network-denied launch entrypoint")
    network = network_guard()
    if verb == "selftest":
        from selftest import run
        run(WORK)
    elif verb == "preflight":
        receipt = preflight()
        receipt["created_utc"] = datetime.now(timezone.utc).isoformat()
        receipt["post_2021_rows_read_in_stage1"] = sum(
            row["post_2021_rows_read"] for row in receipt["physical_projection"].values())
        receipt["purge_gap_trading_days"] = PURGE
        receipt["socket_attempts"] = sum(network.values())
        assert receipt["post_2021_rows_read_in_stage1"] == receipt["socket_attempts"] == 0
        save_json(WORK / "STAGE1_FEATURE_PREFLIGHT.json", receipt)
        print(receipt["status"], receipt["observed"], flush=True)
    elif verb in ("stage1", "stage2"):
        from stage_runner import stage1, stage2
        (stage1 if verb == "stage1" else stage2)(network)
    else:
        raise SystemExit("Unknown ACT134 offline verb")


if __name__ == "__main__":
    main()
