import { queryOptions, useQuery } from "@tanstack/react-query";

import { api, orgHeader, rememberCsrfToken, unwrap } from "@/api/client";

export const sessionQuery = queryOptions({
  queryKey: ["session"],
  queryFn: async () => {
    const state = unwrap(await api.GET("/api/internal/auth/session"));
    rememberCsrfToken(state.csrf_token);
    return state;
  },
  staleTime: 60 * 1000,
});

/** The signed-in user (or null) and the CSRF token. Loaded before any page renders. */
export function useSession() {
  return useQuery(sessionQuery);
}

export const myOrgsQuery = queryOptions({
  queryKey: ["orgs"],
  queryFn: async () => unwrap(await api.GET("/api/internal/orgs")),
});

export function currentOrgQuery(slug: string) {
  return queryOptions({
    queryKey: ["org", slug],
    queryFn: async () => unwrap(await api.GET("/api/internal/org", { params: orgHeader(slug) })),
    retry: false,
  });
}

const LAST_ORG_KEY = "docextract.lastOrg";

export function rememberOrg(slug: string) {
  try {
    localStorage.setItem(LAST_ORG_KEY, slug);
  } catch {
    // storage unavailable (private mode): the first organization is used instead
  }
}

export function lastOrg(): string | null {
  try {
    return localStorage.getItem(LAST_ORG_KEY);
  } catch {
    return null;
  }
}
