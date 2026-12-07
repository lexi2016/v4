"""V4 W4 white-box research CLI. Each phase has one entry point."""
import argparse
import json
from pathlib import Path

from whitebox_data import smoke


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("smoke", "is", "oos"))
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--smoke-receipt", type=Path)
    parser.add_argument("--sandbox-proof", type=Path)
    parser.add_argument("--lock", type=Path)
    parser.add_argument("--lock-sha")
    parser.add_argument("--custody-attempt", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.phase == "smoke":
        result = smoke(args.manifest, args.out)
        print(json.dumps({"status": result["status"],
                          "effective_denominator_rate": result["effective_denominator_rate"]}), flush=True)
        return
    from whitebox_rounds import run_is, run_oos

    if args.phase == "is":
        if args.smoke_receipt is None or args.sandbox_proof is None:
            parser.error("IS requires --smoke-receipt and --sandbox-proof")
        run_is(args.manifest, args.out, args.smoke_receipt, args.sandbox_proof)
    else:
        if None in (args.lock, args.lock_sha, args.custody_attempt):
            parser.error("OOS requires --lock, --lock-sha and --custody-attempt")
        run_oos(args.manifest, args.out, args.lock, args.lock_sha, args.custody_attempt)


if __name__ == "__main__":
    main()
