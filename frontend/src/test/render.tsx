import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render } from "@testing-library/react";
import { vi } from "vitest";

import type { components } from "@/api/schema";
import { createAppRouter, createQueryClient } from "@/router";

/** Render the real route tree at `path` with a fresh QueryClient (no retries in tests). The path's
 * fragment (email-link tokens) is also put on window.location, where the app reads it. */
export async function renderRoute(path: string) {
  window.history.replaceState(null, "", path);
  const queryClient = createQueryClient();
  queryClient.setDefaultOptions({ queries: { retry: false } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  await router.load();
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...view, router, queryClient };
}

export function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function apiError(code: string, message: string, status = 400) {
  return jsonResponse({ error: { code, message, request_id: "req_test" } }, status);
}

type Handler = (request: Request) => Response | Promise<Response>;

/**
 * Stub `fetch` with routes keyed "METHOD /path". A plain value is returned as JSON, a Response is
 * cloned, a function gets the request. Every request is recorded (cloned) in `calls`; unmocked routes answer 404.
 */
export function mockApi(routes: Record<string, unknown>) {
  const calls: Request[] = [];
  const fetchMock = vi.fn(async (request: Request) => {
    calls.push(request.clone());
    const route = routes[`${request.method} ${new URL(request.url).pathname}`];
    if (route === undefined) {
      return apiError("not_found", `unmocked ${request.method} ${request.url}`, 404);
    }
    if (route instanceof Response) {
      return route.clone(); // a body can be read once; every call gets a fresh copy
    }
    return typeof route === "function" ? (route as Handler)(request) : jsonResponse(route);
  });
  vi.stubGlobal("fetch", fetchMock);
  const find = (method: string, path: string) =>
    calls.filter((call) => call.method === method && new URL(call.url).pathname === path);
  return { calls, find };
}

type User = components["schemas"]["UserOut"];

export const meta = {
  name: "DocExtract",
  version: "0.1.0",
  edition: "community",
  deployment_mode: "selfhost",
  plugins: ["ee"],
  oidc_providers: [],
};

export const user: User = {
  id: "usr_01J00000000000000000000000",
  email: "ada@example.com",
  name: "Ada Lovelace",
  email_verified: true,
  totp_enabled: false,
  has_password: true,
  is_platform_admin: false,
};

export function session(signedIn: User | null = null) {
  return { user: signedIn, csrf_token: "csrf-from-session" };
}

export const acme = {
  id: "org_01J00000000000000000000000",
  slug: "acme",
  name: "Acme Accounting",
  role: "owner",
  permissions: ["org:read", "org:update", "members:manage"],
};

/** Routes a signed-in user with one organization needs to reach its overview. */
export function signedInRoutes(overrides: Record<string, unknown> = {}) {
  return {
    "GET /api/internal/meta": meta,
    "GET /api/internal/auth/session": session(user),
    "GET /api/internal/orgs": [{ id: acme.id, slug: acme.slug, name: acme.name, role: acme.role }],
    "GET /api/internal/org": acme,
    ...overrides,
  };
}
