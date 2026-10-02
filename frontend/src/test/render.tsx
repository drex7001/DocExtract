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

/**
 * Multipart uploads in tests. Requests are built by Node's fetch, which can't read jsdom's File or
 * FormData (and Node 24's can't parse multipart inside jsdom at all). For code that builds a FormData
 * from scratch, this stubs FormData (restored after the test) with a recorder that Node's fetch sends as
 * a urlencoded body: text fields as they are, a file as `file:<name>`. Read it back in the mocked route
 * with `await request.formData()`. `new FormData(formElement)` still needs jsdom's own FormData.
 */
export function recordUploads() {
  class RecordingFormData extends URLSearchParams {
    override append(name: string, value: string | Blob, fileName?: string) {
      super.append(name, typeof value === "string" ? value : `file:${fileName ?? "blob"}`);
    }
  }
  vi.stubGlobal("FormData", RecordingFormData);
}

type User = components["schemas"]["UserOut"];

export const meta = {
  name: "DocExtract",
  version: "0.1.0",
  edition: "community",
  deployment_mode: "selfhost",
  plugins: ["ee"],
  oidc_providers: [],
  llm: { fake: false, escalate: true },
  billing: { enabled: false, provider: null },
  ee_features: [],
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

/** An owner's permissions (backend/src/docextract/auth/permissions.py, D-024). */
export const OWNER_PERMISSIONS = [
  "analytics:read",
  "api_keys:manage",
  "audit:read",
  "billing:manage",
  "billing:read",
  "documents:delete",
  "documents:work",
  "members:manage",
  "org:delete",
  "org:read",
  "org:update",
  "security:manage",
  "templates:manage",
  "templates:read",
  "webhooks:manage",
];

export const REVIEWER_PERMISSIONS = [
  "analytics:read",
  "documents:work",
  "org:read",
  "templates:read",
];

export const acme = {
  id: "org_01J00000000000000000000000",
  slug: "acme",
  name: "Acme Accounting",
  role: "owner",
  permissions: OWNER_PERMISSIONS,
  plan: null,
};

function day(offset: number) {
  const date = new Date(Date.UTC(2026, 8, 1 + offset));
  return date.toISOString().slice(0, 10);
}

export const overview = {
  period: {
    start: "2026-09-01T00:00:00Z",
    end: "2026-10-01T00:00:00Z",
    documents: 40,
    pages: 52,
    auto_completed: 31,
    needs_review: 7,
    failed: 2,
    pages_used: 50,
    pages_included: null,
    credits_remaining: null,
    unlimited: true,
  },
  trend: Array.from({ length: 30 }, (_, offset) => ({
    date: day(offset),
    documents: offset === 29 ? 4 : 1,
    pages: 1,
    auto_completed: 1,
    needs_review: offset === 29 ? 3 : 0,
    failed: 0,
  })),
  processing_time: { runs: 40, p50_s: 10, p95_s: 45 },
  review_queue: 3,
  in_progress: 1,
};

/** Routes a signed-in user with one organization needs to reach its overview. */
export function signedInRoutes(overrides: Record<string, unknown> = {}) {
  return {
    "GET /api/internal/meta": meta,
    "GET /api/internal/auth/session": session(user),
    "GET /api/internal/orgs": [{ id: acme.id, slug: acme.slug, name: acme.name, role: acme.role }],
    "GET /api/internal/org": acme,
    "GET /api/internal/org/overview": overview,
    ...overrides,
  };
}
