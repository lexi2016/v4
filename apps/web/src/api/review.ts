import type { ReviewEnvelope } from "../contracts/review";
import { assertPublicationPin, pinnedUrl, type PublicationPin } from "./publicationPin";

export async function loadReview(date: string, signal?: AbortSignal, pin?: PublicationPin): Promise<ReviewEnvelope> {
  const url = pinnedUrl(`/api/v4/review?date=${encodeURIComponent(date)}`, pin);
  const response = signal ? await fetch(url, { signal }) : await fetch(url);
  if (!response.ok) throw new Error("所选日期复盘读取未完成。");
  const payload: ReviewEnvelope = await response.json();
  assertPublicationPin(payload, pin);
  const marketA = payload?.market_reviews?.A;
  if (payload?.trade_date !== date.replaceAll("-", "") || !marketA || !payload.market_reviews.HK ||
      ![marketA.big_picture, marketA.mainlines, marketA.core_stocks, marketA.observation_pool,
        marketA.next_day_trigger_tree, marketA.quality_gate].every(Array.isArray) ||
      payload.production_allowed !== false || payload.buy_gate_updated !== false || payload.orders_sent !== false) {
    throw new Error("所选日期复盘接口合同未通过。");
  }
  return payload;
}
