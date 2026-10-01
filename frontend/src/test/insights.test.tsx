import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { acme, mockApi, renderRoute, signedInRoutes, user } from "./render";

const quality = {
  start: "2026-09-03",
  end: "2026-10-02",
  templates: [
    {
      key: "invoice",
      name: "Invoice",
      extracted: 200,
      corrected: 9,
      fields: [
        { path: "total", extracted: 20, corrected: 5 },
        { path: "vendor.name", extracted: 20, corrected: 4 },
      ],
    },
  ],
  worst_fields: [
    { path: "total", extracted: 20, corrected: 5, template: "invoice", template_name: "Invoice" },
    {
      path: "vendor.name",
      extracted: 20,
      corrected: 4,
      template: "invoice",
      template_name: "Invoice",
    },
  ],
  trend: [
    { date: "2026-10-01", extracted: 100, corrected: 4 },
    { date: "2026-10-02", extracted: 100, corrected: 5 },
  ],
};

const usage = {
  start: "2026-09-03",
  end: "2026-10-02",
  documents: 12,
  pages: 30,
  days: [{ date: "2026-10-02", documents: 12, pages: 30 }],
  by_api_key: [
    {
      key: "key_01J00000000000000000000001",
      name: "ERP (dx_live_ab12…)",
      documents: 10,
      pages: 25,
    },
    { key: "", name: "No API key (dashboard)", documents: 2, pages: 5 },
  ],
  by_template: [{ key: "invoice", name: "Invoice", documents: 12, pages: 30 }],
  by_source: [
    { key: "api", name: "API", documents: 10, pages: 25 },
    { key: "dashboard", name: "Dashboard uploads", documents: 2, pages: 5 },
  ],
};

describe("quality and usage", () => {
  it("shows corrections by template and field, the worst fields and the trend", async () => {
    const api = mockApi(signedInRoutes({ "GET /api/internal/org/quality": quality }));
    await renderRoute("/o/acme/quality");
    expect(await screen.findByRole("heading", { name: "Quality" })).toBeInTheDocument();
    expect((await screen.findAllByText("95.5 %")).length).toBeGreaterThan(0); // 191 of 200 accepted
    const worst = screen.getByRole("list", { name: "Most corrected fields" });
    expect(within(worst).getAllByRole("listitem")[0]).toHaveTextContent(
      /total.*25\.0 % corrected \(5 of 20\)/,
    );
    await userEvent.click(screen.getByRole("button", { name: "Fields" }));
    expect(screen.getByText("vendor.name", { selector: "td code" })).toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText("Period"), "90");
    await waitFor(() => {
      expect(api.calls.some((call) => call.url.includes("days=90"))).toBe(true);
    });
  });

  it("breaks usage down and exports it as CSV", async () => {
    const saved: string[] = [];
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => undefined }),
    );
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      saved.push(this.download);
    });
    mockApi(
      signedInRoutes({
        "GET /api/internal/org/usage": usage,
        "GET /api/internal/org/usage/export": new Response("﻿date,dimension\n", {
          headers: {
            "Content-Type": "text/csv",
            "Content-Disposition":
              'attachment; filename="docextract-usage-2026-09-03-2026-10-02.csv"',
          },
        }),
      }),
    );
    await renderRoute("/o/acme/usage");
    expect(await screen.findByText("30 pages · 12 documents")).toBeInTheDocument();
    const byKey = screen.getByRole("table", { name: "By API key" });
    expect(within(byKey).getByText("ERP (dx_live_ab12…)")).toBeInTheDocument();
    expect(
      within(screen.getByRole("table", { name: "By source" })).getByText("Dashboard uploads"),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "CSV" }));
    await waitFor(() => {
      expect(saved).toEqual(["docextract-usage-2026-09-03-2026-10-02.csv"]);
    });
    click.mockRestore();
    vi.unstubAllGlobals();
  });

  it("shows the processing time on the overview", async () => {
    mockApi(signedInRoutes());
    await renderRoute("/o/acme");
    expect(await screen.findByText("≤ 10 s")).toBeInTheDocument();
    expect(screen.getByText(/95 % within ≤ 45 s/)).toBeInTheDocument();
  });
});

const operatorUser = { ...user, is_platform_admin: true };

const business = {
  organizations: 3,
  by_plan: [
    { plan: "free", organizations: 1, mrr_usd: "0.00" },
    { plan: "starter", organizations: 2, mrr_usd: "38.00" },
  ],
  mrr_usd: "38.00",
  active_subscriptions: 2,
  canceled_30d: 1,
  churn_30d: "0.3333",
  created_30d: 3,
  converted_30d: 2,
  top_by_pages: [
    { id: acme.id, name: acme.name, slug: acme.slug, plan: "starter", documents: 9, pages: 900 },
  ],
  margins: [
    {
      id: acme.id,
      name: acme.name,
      slug: acme.slug,
      plan: "starter",
      revenue_usd: "19.00",
      llm_cost_usd: "12.000000",
      cost_share: "0.6316",
      flagged: true,
    },
  ],
};

const operations = {
  queues: [{ queue: "extract", ready: 2, scheduled: 1, running: 1, oldest_ready_s: 45 }],
  jobs_per_min: "3.4",
  failures_24h: [{ code: "provider_unavailable", count: 7 }],
  breakers: [
    {
      provider: "openai",
      model: "gpt-6-luna",
      state: "closed",
      forced_open: false,
      forced_reason: null,
      open_until: null,
      last_error_class: null,
      updated_at: "2026-10-02T10:00:00Z",
    },
  ],
  llm_last_hour: [
    {
      provider: "openai",
      model: "gpt-6-luna",
      calls: 40,
      errors: 2,
      fallbacks: 1,
      p50_ms: 900,
      p95_ms: 2100,
    },
  ],
  fallback_rate_24h: "0.0250",
  spend: { today_usd: "4.250000", average_7d_usd: "1.500000", spike: true },
  webhooks_24h: { succeeded: 95, failed: 5, pending: 1 },
};

const orgDetail = {
  id: acme.id,
  name: acme.name,
  slug: acme.slug,
  plan: "starter",
  members: 2,
  pages_30d: 900,
  created_at: "2026-09-01T00:00:00Z",
  plan_overrides: {},
  subscription: null,
  billing: true,
  balance: 100,
  lots: [
    {
      kind: "grant",
      pages: 1000,
      remaining: 100,
      expires_at: "2026-10-20T00:00:00Z",
      note: "Starter plan",
    },
  ],
  documents_30d: 9,
  llm_cost_30d_usd: "12.000000",
  failed_recently: [
    {
      id: "ext_01J00000000000000000000009",
      failure_code: "provider_unavailable",
      template: "invoice",
      completed_at: "2026-10-02T09:00:00Z",
    },
  ],
  available_plans: ["free", "starter", "growth", "scale", "enterprise"],
};

function operatorRoutes(overrides: Record<string, unknown> = {}) {
  return signedInRoutes({
    "GET /api/internal/auth/session": { user: operatorUser, csrf_token: "csrf" },
    "GET /api/internal/admin/business": business,
    "GET /api/internal/admin/operations": operations,
    "GET /api/internal/admin/orgs": [
      {
        id: acme.id,
        name: acme.name,
        slug: acme.slug,
        plan: "starter",
        members: 2,
        pages_30d: 900,
        created_at: "2026-09-01T00:00:00Z",
      },
    ],
    "GET /api/internal/admin/log": { items: [], next_cursor: null },
    [`GET /api/internal/admin/orgs/${acme.id}`]: orgDetail,
    ...overrides,
  });
}

describe("operator console", () => {
  it("shows the business and operations figures, and the kill-switch", async () => {
    const api = mockApi(
      operatorRoutes({ "POST /api/internal/admin/providers/force": { ok: true } }),
    );
    await renderRoute("/admin");
    expect(await screen.findByRole("heading", { name: "Operator console" })).toBeInTheDocument();
    expect((await screen.findAllByText("$38")).length).toBe(2); // MRR and the Starter row
    expect(screen.getByText("33.3 %")).toBeInTheDocument(); // churn
    const margins = screen.getByRole("table", { name: "Margin per organization" });
    expect(within(margins).getByText("63.2 %")).toBeInTheDocument();
    expect(within(margins).getByText("$12")).toBeInTheDocument();
    expect(within(margins).getByText("Check")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "Operations" }));
    expect(await screen.findByText("Spike")).toBeInTheDocument();
    expect(screen.getByText("$4.25")).toBeInTheDocument();
    expect(screen.getByText("45 s")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Force open" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Reason"), "Incident");
    await userEvent.click(within(dialog).getByRole("button", { name: "Force open" }));
    await waitFor(() => {
      expect(api.find("POST", "/api/internal/admin/providers/force")).toHaveLength(1);
    });
    const [request] = api.find("POST", "/api/internal/admin/providers/force");
    expect(await request?.json()).toEqual({
      provider: "openai",
      model: "gpt-6-luna",
      open: true,
      reason: "Incident",
    });
  });

  it("is not there for other users", async () => {
    mockApi(signedInRoutes());
    await renderRoute("/admin");
    expect(await screen.findByText(/not found/i)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Operator console" })).toBeNull();
  });

  it("adjusts credits, re-queues and opens an organization read-only", async () => {
    const api = mockApi(
      operatorRoutes({
        [`POST /api/internal/admin/orgs/${acme.id}/credits`]: { balance: 600 },
        [`POST /api/internal/admin/orgs/${acme.id}/requeue`]: {
          requeued: ["ext_01J00000000000000000000009"],
          skipped: [],
        },
        [`POST /api/internal/admin/orgs/${acme.id}/impersonate`]: {
          slug: "acme",
          expires_at: "2026-10-02T11:00:00Z",
        },
        "GET /api/internal/org": { ...acme, read_only: true },
        "DELETE /api/internal/admin/impersonation": { ok: true },
      }),
    );
    await renderRoute(`/admin/orgs/${acme.id}`);
    expect(await screen.findByRole("heading", { name: /Acme Accounting/ })).toBeInTheDocument();
    expect(screen.getByText("100 pages left")).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Pages (+/−)"), "500");
    await userEvent.type(screen.getByLabelText("Note (the organization sees it)"), "Goodwill");
    await userEvent.click(screen.getByRole("button", { name: "Adjust credits" }));
    expect(await screen.findByText("Balance now 600 pages.")).toBeInTheDocument();
    const [adjust] = api.find("POST", `/api/internal/admin/orgs/${acme.id}/credits`);
    expect(await adjust?.json()).toEqual({ pages: 500, note: "Goodwill" });

    await userEvent.click(screen.getByRole("button", { name: "Re-queue failed documents" }));
    expect(await screen.findByText(/Re-queued 1/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "View as operator (read-only)" }));
    expect(
      await screen.findByText(/Viewing Acme Accounting as a platform operator/),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop viewing" }));
    await waitFor(() => {
      expect(api.find("DELETE", "/api/internal/admin/impersonation")).toHaveLength(1);
    });
  });
});
