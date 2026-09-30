import { queryOptions } from "@tanstack/react-query";

import { api, orgHeader, unwrap } from "@/api/client";

/** Processing and retention settings of the organization. */
export function orgSettingsQuery(slug: string) {
  return queryOptions({
    queryKey: ["org-settings", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/settings", { params: orgHeader(slug) })),
  });
}
