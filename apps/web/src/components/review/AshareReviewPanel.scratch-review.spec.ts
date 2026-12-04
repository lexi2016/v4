// @vitest-environment-options {"url":"http://127.0.0.1:18875/"}
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/vue";
import { flushPromises } from "@vue/test-utils";
import { afterEach, expect, it, vi } from "vitest";

import AshareReviewPanel from "./AshareReviewPanel.vue";

const original = "原预案";
const rowKey = "1".repeat(64);
const archiveSHA = "2".repeat(64);
const closePublicationId = "3".repeat(64);
const first = { archiveDate: "20261203", publicationPin: "a".repeat(64) };
const other = { archiveDate: "20261202", publicationPin: "b".repeat(64) };
const review = {
  market: "A", trade_date: first.archiveDate, status: "READY",
  production_allowed: false, buy_gate_updated: false, orders_sent: false,
  prior_plan_rows: [{ id: "row-1", tomorrow_scenario: original }],
  review_surface: { tier: "V3_RICH_READY", status: "READY", trade_date: first.archiveDate },
} as const;

function deferredResponse() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((finish) => { resolve = finish; });
  return { promise, resolve };
}

function draftResponse(query: URLSearchParams, value = original, revision: string | null = null) {
  return Response.json({
    scope: "SCRATCH_A_REVIEW_TEXT_EDIT", publication_id: query.get("publication_id"), date: query.get("date"),
    archive_sha256: archiveSHA, close_publication_id: closePublicationId,
    RESEARCH_ONLY: true, production_allowed: false, buy_gate_updated: false, orders_sent: false,
    entries: { [rowKey]: { section: "prior_plan_rows", row_index: 0, field: "tomorrow_scenario",
      original, value, revision } },
  });
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("keeps a newly loaded draft and its save lock when an earlier save for the same pin completes late", async () => {
  const requestA = deferredResponse();
  const requestB = deferredResponse();
  const writes: { signal: AbortSignal | null | undefined; query: URLSearchParams }[] = [];
  vi.stubGlobal("fetch", vi.fn((input: string, init: RequestInit) => {
    const query = new URL(input, window.location.href).searchParams;
    if (init?.method !== "PUT") return Promise.resolve(draftResponse(query));
    writes.push({ signal: init.signal, query });
    return writes.length === 1 ? requestA.promise : requestB.promise;
  }));
  const view = render(AshareReviewPanel, { props: { review, ...first } });
  const formId = "scratch-review-prior-plan-rows-0";
  const field = () => within(screen.getByTestId(formId)).getByRole<HTMLInputElement>("textbox", { name: "明日情景" });

  await screen.findByTestId(formId);
  await fireEvent.update(field(), "旧请求的草稿");
  await fireEvent.submit(screen.getByTestId(formId));
  expect(field().disabled).toBe(true);
  await view.rerender({ review, ...other });
  await screen.findByTestId(formId);
  await view.rerender({ review, ...first });
  await screen.findByTestId(formId);
  await waitFor(() => expect(field().value).toBe(original));
  expect(writes[0].signal?.aborted).toBe(true);

  await fireEvent.update(field(), "新请求的草稿");
  await fireEvent.submit(screen.getByTestId(formId));
  expect(writes).toHaveLength(2);
  requestA.resolve(draftResponse(writes[0].query, "旧请求的草稿", "2026-12-04T13:00:00+00:00"));
  await flushPromises();
  expect(field().value).toBe("新请求的草稿");
  expect(field().disabled).toBe(true);
  expect(screen.queryByTestId("scratch-review-status")).toBeNull();

  requestB.resolve(draftResponse(writes[1].query, "新请求的草稿", "2026-12-04T13:01:00+00:00"));
  await screen.findByText("已保存隔离编辑");
  expect(field().value).toBe("新请求的草稿");
  expect(field().disabled).toBe(false);
});
