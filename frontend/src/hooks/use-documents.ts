import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";

import { api, type DocumentDetail, type DocumentStatus, orgHeader, unwrap } from "@/api/client";

export interface DocumentFilters {
  status?: DocumentStatus[];
  template?: string;
  source?: "api" | "dashboard";
  q?: string;
  from?: string; // YYYY-MM-DD, inclusive
  to?: string; // YYYY-MM-DD, inclusive
}

export const RUNNING: readonly DocumentStatus[] = ["queued", "processing"];

function dayStart(day: string | undefined): string | undefined {
  return day ? `${day}T00:00:00Z` : undefined;
}

function dayAfter(day: string | undefined): string | undefined {
  if (!day) {
    return undefined;
  }
  const next = new Date(`${day}T00:00:00Z`);
  next.setUTCDate(next.getUTCDate() + 1);
  return next.toISOString();
}

/** The API's filter parameters (dates are UTC days, the end day included). */
export function filterParams(filters: DocumentFilters) {
  return {
    status: filters.status?.length ? filters.status : undefined,
    template: filters.template || undefined,
    source: filters.source,
    q: filters.q?.trim() || undefined,
    created_after: dayStart(filters.from),
    created_before: dayAfter(filters.to),
  };
}

export function documentsQuery(
  slug: string,
  filters: DocumentFilters,
  order: "newest" | "oldest" = "newest",
  limit = 25,
) {
  return infiniteQueryOptions({
    queryKey: ["documents", slug, filters, order, limit],
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/internal/extractions", {
          params: {
            ...orgHeader(slug),
            query: { ...filterParams(filters), order, limit, cursor: pageParam ?? undefined },
          },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
  });
}

/** One document; polls every 2 s while it is queued or processing. */
export function documentQuery(slug: string, id: string) {
  return queryOptions({
    queryKey: ["document", slug, id],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/extractions/{extraction_id}", {
          params: { ...orgHeader(slug), path: { extraction_id: id } },
        }),
      ),
    refetchInterval: (query) =>
      query.state.data && RUNNING.includes(query.state.data.status) ? 2000 : false,
  });
}

/** Signed page and original URLs: valid five minutes, refreshed after four. */
export function documentFilesQuery(slug: string, id: string, run: number, pages: number) {
  return queryOptions({
    queryKey: ["document-files", slug, id, run, pages],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/extractions/{extraction_id}/files", {
          params: { ...orgHeader(slug), path: { extraction_id: id } },
        }),
      ),
    staleTime: 4 * 60 * 1000,
    refetchInterval: 4 * 60 * 1000,
  });
}

/** `version` changes whenever the document does (status, run, result), so the log is fetched again. */
export function activityQuery(slug: string, id: string, version: string) {
  return queryOptions({
    queryKey: ["document-activity", slug, id, version],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/extractions/{extraction_id}/activity", {
          params: { ...orgHeader(slug), path: { extraction_id: id } },
        }),
      ),
  });
}

export function templatesQuery(slug: string) {
  return queryOptions({
    queryKey: ["templates", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/templates", { params: orgHeader(slug) })),
    staleTime: 60 * 1000,
  });
}

export function canReview(document: Pick<DocumentDetail, "status" | "purged_at">): boolean {
  return (
    (document.status === "completed" || document.status === "needs_review") && !document.purged_at
  );
}
