import type { ReviewEnvelope } from "../contracts/review";
import { assertExactResponseDate } from "../app_shell/formatters";
import { assertPublicationPin, pinnedUrl, type PublicationPin } from "./publicationPin";

export async function loadReview(
  date: string, signal?: AbortSignal, pin?: PublicationPin, dateLabel = "复盘", ownerLive = false,
): Promise<ReviewEnvelope> {
  const query = new URLSearchParams({ date });
  if (ownerLive) query.set("owner_live", "true");
  const url = pinnedUrl(`/api/v4/review?${query}`, pin);
  const response = signal ? await fetch(url, { signal }) : await fetch(url);
  if (!response.ok) throw new Error("所选日期复盘读取未完成。");
  const payload: ReviewEnvelope = await response.json();
  assertPublicationPin(payload, pin);
  assertExactResponseDate(payload, date.replaceAll("-", ""), ["trade_date"], dateLabel);
  const marketA = payload?.market_reviews?.A;
  if (!marketA || !payload.market_reviews.HK ||
      ![marketA.big_picture, marketA.mainlines, marketA.core_stocks, marketA.observation_pool,
        marketA.next_day_trigger_tree, marketA.quality_gate].every(Array.isArray) ||
      payload.production_allowed !== false || payload.buy_gate_updated !== false || payload.orders_sent !== false) {
    throw new Error("所选日期复盘接口合同未通过。");
  }
  return payload;
}
