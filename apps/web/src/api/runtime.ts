import type { TaskStatusResponse } from "../contracts/runtime";
import { assertPublicationPin, pinnedUrl, type PublicationPin } from "./publicationPin";


export async function loadTaskStatus(
  date: string | undefined,
  signal?: AbortSignal,
  pin?: PublicationPin,
): Promise<TaskStatusResponse> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  const url = pinnedUrl(`/api/v4/tasks/status${query}`, pin);
  const response = await fetch(url, { signal });
  if (!response.ok) throw new Error("task status request failed");
  const result: TaskStatusResponse = await response.json();
  assertPublicationPin(result, pin);
  return result;
}
