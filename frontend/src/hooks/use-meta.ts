import { queryOptions, useQuery } from "@tanstack/react-query";

import { api, unwrap } from "@/api/client";

export const metaQuery = queryOptions({
  queryKey: ["meta"],
  queryFn: async () => unwrap(await api.GET("/api/internal/meta")),
  staleTime: 5 * 60 * 1000,
});

/** Instance facts (version, edition, deployment mode) — available before login. */
export function useMeta() {
  return useQuery(metaQuery);
}
