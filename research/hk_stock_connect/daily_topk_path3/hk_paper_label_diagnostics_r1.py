"""Read-only H1 calibration and pre-registered H5 endpoint arithmetic."""
from __future__ import annotations

import argparse
import json
import math
from decimal import Decimal
from pathlib import Path

from hk_topk_binding_r1 import canonical, digest, is_sha, require

SAMPLE = "CALIBRATION_CASE_ONLY"
ACTIVE_ROOT = Path(__file__).resolve().parents[1]


def read_artifact(path, pin):
    location = path.resolve(strict=True)
    require(location.is_relative_to(ACTIVE_ROOT) and "2024_plus" not in location.parts
            and location.stat().st_size <= 5_000_000, "input outside scoped evidence or byte cap")
    blob = location.read_bytes()
    require(is_sha(pin) and digest(blob) == pin, "pinned calibration bytes mismatch")
    return json.loads(blob)


def h1_decomposition(entry, high, close, previous_raw_close):
    p0, high, close = (Decimal(str(value)) for value in (entry, high, close))
    require(all(x.is_finite() and x > 0 for x in (p0, high, close)) and high >= max(p0, close),
            "inconsistent H1 price evidence")
    mfe = (high / p0 - 1) * 100
    rid = (close / p0 - 1) * 100
    result = {"prefix":"H1_DIAGNOSTIC_ONLY","entry_benchmark_HKD":float(p0),
              "H1_MFE_pct":float(mfe),"rID_pct":float(rid),"Giveback_H1_pp":float(mfe-rid),
              "previous_D_raw_close_HKD":None,"rON_pct":None,
              "raw_D_close_to_H1_close_pct":None,"corporate_action_adjusted_rON_pct":None}
    if previous_raw_close is not None:
        prior = Decimal(str(previous_raw_close))
        require(prior.is_finite() and prior > 0, "invalid previous raw close")
        ron = (p0 / prior - 1) * 100
        compounded = ((1 + ron/100) * (1 + rid/100) - 1) * 100
        result.update(previous_D_raw_close_HKD=float(prior),rON_pct=float(ron),
                      raw_D_close_to_H1_close_pct=float(compounded))
    return result


def complete_cohort_increment(frozen_codes, frozen_top5, net_h5_rows):
    """One registered EOD cohort. Fixed membership and no complete-case substitution."""
    cohort, picks = set(frozen_codes), set(frozen_top5)
    require(len(cohort)==len(frozen_codes) and len(picks)==len(frozen_top5) and len(picks)<=5
            and picks<=cohort and set(net_h5_rows)<=cohort, "invalid frozen cohort/pick identity")
    valid = {code:value for code,value in net_h5_rows.items()
             if type(value) in (int,float) and math.isfinite(value)}
    result = {"cohort_N":len(cohort),"Top5_N":len(picks),"complete_N":len(valid),
              "market_reference_net_H5_pct":None,"Top5_reference_net_H5_pct":None,
              "increment_reference_net_H5_pp":None,"status":"CANNOT_CONFIRM"}
    if cohort and len(picks)==5 and set(valid) == cohort:
        market = math.fsum(valid[code] for code in sorted(cohort))/len(cohort)
        top5 = math.fsum(valid[code] for code in sorted(picks))/len(picks)
        result.update(market_reference_net_H5_pct=market,Top5_reference_net_H5_pct=top5,
                      increment_reference_net_H5_pp=top5-market,status="MATURE_COMPLETE_COHORT")
    return result


def calibration(prior, observations, eod, prior_pin, observations_pin, eod_pin):
    require(eod["mode"]=="SAMPLE" and eod["ledger_sha256"]==prior_pin,
            "02643 quote evidence does not bind prior raw close sample")
    prior_index = {(row["ticker"],row["scan_date"],row["engine"]):row for row in prior}
    require(len(prior_index)==len(prior) and len(observations)==len(prior), "sample rows differ or repeat")
    result = []
    used = set()
    for row in observations:
        key = row["ticker"],row["scan_date"],row["engine"]
        require(key not in used and row["observation_scope"]==SAMPLE and row["eligible_for_formal_statistics"] is False
                and row["days_observed"]==1 and len(row["observations"])==1, "calibration scope or maturity mismatch")
        used.add(key)
        candidates = [q for q in eod["quotes"] if (q["ticker"],q["date"])==(key[0],row["d1_date"])]
        require(len(candidates)==1, "H1 raw witness missing or repeated")
        quote = candidates[0]
        require(quote["status"]=="TRADED" and row["entry_benchmark_HKD"]==quote["open"]
                and all(row["observations"][0][f"{field}_HKD"]==quote[field] for field in ("open","high","low","close"))
                and row["observations"][0]["source_sha256"]==quote["source_sha256"], "H1 quote witness mismatch")
        prior_close = prior_index[key]["close_D"]
        output = h1_decomposition(quote["open"],quote["high"],quote["close"],prior_close)
        h1 = row["H1_diagnostic"]
        require(math.isclose(output["H1_MFE_pct"],h1["mfe_pct"],rel_tol=1e-12)
                and math.isclose(output["rID_pct"],h1["ret_raw_pct"],rel_tol=1e-12), "H1 diagnostic parity mismatch")
        require(set(row["fixed_close"])=={"2","3","5"}
                and all(x["status"]=="IMMATURE" for x in row["fixed_close"].values())
                and {(x["h"],x["theta_pct"]) for x in row["target_grid"]}=={(h,t) for h in (2,3,5) for t in (2,5)}
                and len(row["target_grid"])==6 and all(x["maturity_status"]=="IMMATURE" for x in row["target_grid"]),
                "sample contains a mature or invalid later horizon")
        result.append({**output,"ticker":key[0],"signal_date":key[1],"engine":key[2],"H1_date":row["d1_date"],
                       "H1_MAE_pct":h1["mae_pct"],"H1_reference_net_pct":h1["reference_net_ret_pct"],
                       "prior_D_close_basis":"PINNED_HK012A_SAMPLE_LEDGER_RAW_READER_FLOAT",
                       "H1_quote_source_sha256":quote["source_sha256"],
                       "fixed_close_H2_H3_H5":"IMMATURE","six_H2_H3_H5_target_cells":"IMMATURE"})
    return {"schema":"hk012c_r1_h1_diagnostics.v1","status":SAMPLE,"eligible_for_formal_statistics":False,
            "prior_ledger_sha256":prior_pin,"observations_sha256":observations_pin,"h1_eod_sha256":eod_pin,
            "rows":result,"RESEARCH_ONLY":True,"T0":None,"effect_samples":0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prior-ledger","observations","eod"):
        parser.add_argument(f"--{name}",type=Path,required=True)
        parser.add_argument(f"--{name}-sha256",required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args(argv)
    output = args.output.resolve()
    try:
        require(output.parent==Path(__file__).resolve().parent and "2024_plus" not in output.parts,
                "diagnostic output outside implementation")
        files=((args.prior_ledger,args.prior_ledger_sha256),(args.observations,args.observations_sha256),
               (args.eod,args.eod_sha256))
        result=calibration(*(read_artifact(*pair) for pair in files),*(pair[1] for pair in files))
        with output.open("xb") as handle:
            handle.write(canonical(result))
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError) as exc:
        print(f"CALIBRATION_BLOCKED {exc}")
        return 3
    print(f"{result['status']} rows={len(result['rows'])} formal=0")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
