import { queryOptions } from "@tanstack/react-query";

import { api, orgHeader, type TemplateTestRun, unwrap } from "@/api/client";

/** The organization's templates and the built-in gallery (the templates page). */
export function templateLibraryQuery(slug: string, includeArchived = false) {
  return queryOptions({
    queryKey: ["template-library", slug, includeArchived],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/org/templates", {
          params: { ...orgHeader(slug), query: { include_archived: includeArchived } },
        }),
      ),
  });
}

/** One template with its draft, latest published version and history (`builtIn`: the gallery's). */
export function templateDetailQuery(slug: string, key: string, builtIn = false) {
  return queryOptions({
    queryKey: ["template-detail", slug, key, builtIn],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/org/templates/{key}", {
          params: { ...orgHeader(slug), path: { key }, query: { built_in: builtIn } },
        }),
      ),
  });
}

export function templateVersionQuery(slug: string, key: string, version: number, builtIn = false) {
  return queryOptions({
    queryKey: ["template-version", slug, key, version, builtIn],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/org/templates/{key}/versions/{version}", {
          params: { ...orgHeader(slug), path: { key, version }, query: { built_in: builtIn } },
        }),
      ),
    staleTime: Infinity, // published versions never change
  });
}

const RUNNING: readonly TemplateTestRun["status"][] = ["queued", "processing"];

export function isTestRunning(test: Pick<TemplateTestRun, "status">): boolean {
  return RUNNING.includes(test.status);
}

/** The template's latest test runs; polls every 2 s while one is still running. */
export function templateTestsQuery(slug: string, key: string) {
  return queryOptions({
    queryKey: ["template-tests", slug, key],
    queryFn: async () =>
      unwrap(
        await api.GET("/api/internal/org/templates/{key}/tests", {
          params: { ...orgHeader(slug), path: { key } },
        }),
      ),
    refetchInterval: (query) => (query.state.data?.some(isTestRunning) ? 2000 : false),
  });
}
