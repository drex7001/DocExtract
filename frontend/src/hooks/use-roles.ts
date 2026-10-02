import { queryOptions } from "@tanstack/react-query";

import { api, orgHeader, unwrap } from "@/api/client";

export const rolesQuery = (slug: string) =>
  queryOptions({
    queryKey: ["roles", slug],
    queryFn: async () =>
      unwrap(await api.GET("/api/internal/org/roles", { params: orgHeader(slug) })),
  });
