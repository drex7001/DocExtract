import { queryOptions } from "@tanstack/react-query";

import { api, orgHeader, unwrap } from "@/api/client";

/** Plan, subscription, credits and the plans for sale (billing:read; 404 without billing). */
export function billingQuery(slug: string) {
  return queryOptions({
    queryKey: ["billing", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/billing", { params: orgHeader(slug) })),
  });
}
