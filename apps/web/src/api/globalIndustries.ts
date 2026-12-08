import { assertPublicationPin, pinnedUrl, type PublicationPin } from "./publicationPin";
import type {
  GlobalIndustryDatesResponse,
  GlobalIndustryResponse,
} from "../contracts/globalIndustries";

export async function loadGlobalIndustryDates(
  signal?: AbortSignal,
  pin?: PublicationPin,
): Promise<GlobalIndustryDatesResponse> {
  const response = await fetch(pinnedUrl(`/api/v4/research/dates${pin ? "?owner_live=true" : ""}`, pin), {
    cache: "no-store",
    signal,
  });
  if (!response.ok) throw new Error("global industry dates request failed");
  const body: GlobalIndustryDatesResponse = await response.json();
  assertPublicationPin(body, pin);
  return body;
}

export async function loadGlobalIndustries(
  researchDate: string,
  signal?: AbortSignal,
  pin?: PublicationPin,
): Promise<GlobalIndustryResponse> {
  const response = await fetch(
    pinnedUrl(`/api/v4/research/us-market?research_date=${encodeURIComponent(researchDate)}${pin ? "&owner_live=true" : ""}`, pin),
    { cache: "no-store", signal },
  );
  if (!response.ok) throw new Error("global industry request failed");
  const body: GlobalIndustryResponse = await response.json();
  assertPublicationPin(body, pin);
  return body;
}
