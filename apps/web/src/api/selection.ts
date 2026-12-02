import type { SelectionProduct } from "../contracts/selection";

export type ManagerReadErrorKind = "HTTP_NON_2XX" | "ENDPOINT_RETIRED";

export class ManagerReadError extends Error {
  readonly kind: ManagerReadErrorKind;
  readonly status: number;

  constructor(kind: ManagerReadErrorKind, status: number, message: string) {
    super(message);
    this.name = "ManagerReadError";
    this.kind = kind;
    this.status = status;
  }
}

/** Read exactly one target trade date; this module has no latest or write route. */
export async function loadSelectionExact(
  targetTradeDate: string,
  signal?: AbortSignal,
): Promise<SelectionProduct> {
  const requestInit: RequestInit = { cache: "no-store" };
  if (signal) requestInit.signal = signal;
  const response = await fetch(
    `/api/v4/research/selection?target_trade_date=${encodeURIComponent(targetTradeDate)}`,
    requestInit,
  );
  if (response.status === 410) {
    throw new ManagerReadError("ENDPOINT_RETIRED", response.status, "阶段选股研究产品在当前版本已退役，请打开经理研究工作台。");
  }
  if (!response.ok) {
    throw new ManagerReadError(
      "HTTP_NON_2XX",
      response.status,
      `经理选股工作台读取失败（HTTP ${response.status}）。`,
    );
  }
  return response.json() as Promise<SelectionProduct>;
}

export const loadManagerSelectionExact = loadSelectionExact;
