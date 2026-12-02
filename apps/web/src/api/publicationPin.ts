export type PublicationPin = string | null | undefined;

export function publicationPin(catalog: { publication_id?: unknown; source_scope?: string }): PublicationPin {
  if (catalog.publication_id === undefined && catalog.source_scope !== "COMMITTED_PUBLICATION_REFERENCES") return undefined;
  return typeof catalog.publication_id === "string" && /^[a-f0-9]{64}$/.test(catalog.publication_id)
    ? catalog.publication_id
    : null;
}

export function pinnedUrl(url: string, pin: PublicationPin): string {
  if (pin === null) throw new Error("数据发布版本 CANNOT_CONFIRM");
  if (pin === undefined) return url;
  return `${url}${url.includes("?") ? "&" : "?"}publication_id=${encodeURIComponent(pin)}`;
}

export function assertPublicationPin(body: unknown, pin: PublicationPin): void {
  if (pin !== undefined && (pin === null || !body || typeof body !== "object" ||
      !("publication_id" in body) || body.publication_id !== pin)) {
    throw new Error("数据发布版本不一致，未展示该响应。");
  }
}

export interface PublicationCatalog {
  publication_id?: unknown;
  source_scope?: string;
  default_date?: unknown;
  dates?: unknown;
}

export async function loadPublicationCatalog(
  transport: typeof fetch = fetch,
  signal?: AbortSignal,
  manager?: { date: string; runId: string },
): Promise<PublicationCatalog> {
  const selector = manager ? `?${new URLSearchParams({ date: manager.date, manager_run_id: manager.runId })}` : "";
  const response = await transport(`/api/v1/runs/date-list${selector}`, { cache: "no-store", signal });
  if (!response.ok) throw new Error("数据发布版本目录读取失败。");
  const body: unknown = await response.json();
  if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error("数据发布版本目录不可确认。");
  return body as PublicationCatalog;
}
