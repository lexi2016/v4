import { describe, expect, it } from "vitest";
import { getManagerHkStageRows, MANAGER_STAGE_ID, validateManagerStageSelection } from "../contracts/managerStageSelection";

describe("manager HK stage read contract", () => {
  it("reads the aliased HK lane with a verified total larger than the returned page", () => {
    const date = "20261202";
    const row = { symbol: "00700.HK", rank: 1, market: "HK_CONNECT" };
    const hk = {
      market: "HK_CONNECT", status: "READY", selection_status: "READY",
      selected_rows: 60, returned_rows: 1, rows: [row],
    };
    const response = { trade_date: date, stage_id: MANAGER_STAGE_ID, status: "READY", markets: { HK: hk } };
    expect(validateManagerStageSelection(response, date)).toBeNull();
    expect(getManagerHkStageRows(response)).toEqual([row]);
    const wrongCount = { ...response, markets: { HK: { ...hk, returned_rows: 2 } } };
    expect(validateManagerStageSelection(wrongCount, date)).not.toBeNull();
    expect(getManagerHkStageRows(wrongCount)).toEqual([]);
  });
});
