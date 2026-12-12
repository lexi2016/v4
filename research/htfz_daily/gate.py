"""External zero drift gate. The signed receipt stores the full precision NAV."""
from .io import ROOT, INPUT, Path, read, save, sha, verified, pd
from .market import baseline_market, Native
from .ledger import Book


def main():
    ref = read(verified(INPUT["old"]["r08"]))["outcomes"]["main"]
    old = pd.read_csv(verified(INPUT["historical_nav"]), dtype={"arm": str})
    market = baseline_market()
    checks = {}
    for cost in (60, 75):
        result = Book(market, Native(market), "R08", cost, record=False).run()
        target = ref["0_" + str(cost)]
        prior = old.loc[(old.arm == "0") & (old.fee_bp == cost)].reset_index(drop=True)
        assert prior.trade_date.tolist() == result.days.date.tolist()
        diff = (prior.nav - result.days.nav).abs()
        err = abs(result.nav - target["nav"])
        filled = len(result.lots)
        placed = sum(n for k, n in result.flags.items() if k.startswith("BUY_") and k != "BUY_NO_SLOT")
        checks[cost] = dict(reference=target["nav"], reproduced=result.nav, absolute_error=err,
                            daily_csv_max_error=diff.max(), position_mismatch=int((prior.positions != result.days.positions).sum()),
                            submitted=placed, filled=filled, closed=result.flags["SELL_CLOSED"], accounting=result.max_error,
                            passed=err < 1e-12 and filled == target["full_flags"]["buys"] == 2854
                            and placed == 2889 and prior.positions.eq(result.days.positions).all())
    passed = all(x["passed"] for x in checks.values())
    files = ["io.py", "ledger.py", "market.py", "gate.py"]
    proof = dict(status="PASS" if passed else "FAIL", input_sha=sha(ROOT / "inputs.json"),
                 kernel={k: sha(Path(__file__).with_name(k)) for k in files}, checks=checks)
    print(checks)
    save(ROOT / "checks" / "gate.json", proof)
    if not passed:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
