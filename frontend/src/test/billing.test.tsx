import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { templates } from "./fixtures";
import {
  acme,
  apiError,
  meta,
  mockApi,
  recordUploads,
  renderRoute,
  REVIEWER_PERMISSIONS,
  signedInRoutes,
} from "./render";

const billingMeta = { ...meta, billing: { enabled: true, provider: "fake" } };

const limits = (
  members: number | null,
  custom: number | null,
  retention: number,
  concurrency: number,
) => ({
  members,
  custom_templates: custom,
  retention_days: retention,
  concurrency,
  requests_per_min: null,
  uploads_per_min: null,
});

const plans = [
  {
    key: "starter",
    name: "Starter",
    tier: 1,
    monthly_price_usd: "19.00",
    annual_price_usd: "190.00",
    included_pages: 1000,
    topup_pages: 1000,
    topup_price_usd: "20.00",
    features: ["custom_templates", "webhooks"],
    limits: limits(3, 3, 30, 5),
    monthly: true,
    annual: true,
  },
  {
    key: "growth",
    name: "Growth",
    tier: 2,
    monthly_price_usd: "79.00",
    annual_price_usd: "790.00",
    included_pages: 5000,
    topup_pages: 5000,
    topup_price_usd: "75.00",
    features: ["custom_templates", "webhooks", "auto_classify"],
    limits: limits(10, null, 90, 10),
    monthly: true,
    annual: true,
  },
  {
    key: "scale",
    name: "Scale",
    tier: 3,
    monthly_price_usd: "299.00",
    annual_price_usd: "2990.00",
    included_pages: 25000,
    topup_pages: 25000,
    topup_price_usd: "280.00",
    features: ["custom_templates", "webhooks", "auto_classify", "byo_storage", "priority_queue"],
    limits: limits(25, null, 180, 25),
    monthly: true,
    annual: true,
  },
];

const freePlan = {
  plan: "free",
  plan_name: "Free",
  features: [],
  limits: limits(1, 0, 7, 2),
};

const freeBilling = {
  provider: "fake",
  plan: freePlan,
  subscription: null,
  credits: {
    balance: 49,
    period_start: "2026-09-15T09:00:00Z",
    period_end: "2026-10-15T09:00:00Z",
    included_pages: 50,
    used_pages: 1,
    lots: [
      {
        kind: "grant",
        pages: 50,
        remaining: 49,
        expires_at: "2026-10-16T09:00:00Z",
        note: "Free plan",
        created_at: "2026-09-15T09:00:00Z",
      },
    ],
  },
  plans,
  addons: [],
};

const starterBilling = {
  ...freeBilling,
  plan: {
    plan: "starter",
    plan_name: "Starter",
    features: plans[0]?.features ?? [],
    limits: limits(3, 3, 30, 5),
  },
  subscription: {
    status: "active",
    interval: "month",
    plan: "starter",
    scheduled_plan: null,
    current_period_start: "2026-09-20T10:00:00Z",
    current_period_end: "2026-10-20T10:00:00Z",
    cancel_at_period_end: false,
  },
  credits: { ...freeBilling.credits, balance: 1000, included_pages: 1000, used_pages: 0, lots: [] },
};

const ledger = {
  items: [
    {
      id: "cre_01J00000000000000000000002",
      type: "reserve",
      pages: -1,
      document_id: "ext_01J00000000000000000000001",
      run: 1,
      template_test_id: null,
      reference: null,
      note: null,
      expires_at: null,
      created_at: "2026-09-16T09:00:00Z",
    },
    {
      id: "cre_01J00000000000000000000001",
      type: "grant",
      pages: 50,
      document_id: null,
      run: null,
      template_test_id: null,
      reference: "plan:free:2026-09-15T09:00:00Z",
      note: "Free plan",
      expires_at: "2026-10-16T09:00:00Z",
      created_at: "2026-09-15T09:00:00Z",
    },
  ],
  next_cursor: null,
};

function billingRoutes(billing: unknown, overrides: Record<string, unknown> = {}) {
  return signedInRoutes({
    "GET /api/internal/meta": billingMeta,
    "GET /api/internal/org": { ...acme, plan: freePlan },
    "GET /api/internal/org/billing": billing,
    "GET /api/internal/org/billing/ledger": ledger,
    ...overrides,
  });
}

describe("billing", () => {
  it("shows the plan, credits, plans for sale and the credit history", async () => {
    mockApi(billingRoutes(freeBilling));
    await renderRoute("/o/acme/billing");

    expect(await screen.findByRole("heading", { name: "Billing" })).toBeInTheDocument();
    expect(await screen.findByText("Free plan")).toBeInTheDocument();
    expect(screen.getByLabelText("Pages left")).toHaveTextContent("49");
    expect(screen.getByText(/1 of 50 included pages used/)).toBeInTheDocument();
    expect(screen.getByText(/Development billing/)).toBeInTheDocument();
    const scale = screen.getByLabelText("Scale plan");
    expect(within(scale).getByText("$299")).toBeInTheDocument();
    expect(within(scale).getByText("25,000 pages")).toBeInTheDocument();
    expect(within(scale).getByText("Your own storage bucket")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "Annually" }));
    expect(within(screen.getByLabelText("Scale plan")).getByText("$2,990")).toBeInTheDocument();
    expect(screen.getAllByText(/2 months free/)).toHaveLength(3);

    expect(await screen.findByText("Reserved")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Document, run 1" })).toHaveAttribute(
      "href",
      "/o/acme/documents/ext_01J00000000000000000000001",
    );
    expect(screen.getByText("+50")).toBeInTheDocument();
  });

  it("starts a checkout for a first subscription", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", {
      assign,
      origin: window.location.origin,
      href: window.location.href,
    });
    const api = mockApi(
      billingRoutes(freeBilling, {
        "POST /api/internal/org/billing/checkout": {
          url: "http://localhost/billing/fake/checkout?token=t",
        },
      }),
    );
    await renderRoute("/o/acme/billing");
    await userEvent.click(await screen.findByRole("button", { name: "Choose Growth" }));
    await waitFor(() => {
      expect(assign).toHaveBeenCalledWith("http://localhost/billing/fake/checkout?token=t");
    });
    const [request] = api.find("POST", "/api/internal/org/billing/checkout");
    expect(await request?.json()).toEqual({ plan: "growth", interval: "month" });
    vi.unstubAllGlobals();
  });

  it("upgrades at once and schedules downgrades for the renewal", async () => {
    let state: unknown = starterBilling;
    const api = mockApi(
      billingRoutes(undefined, {
        "GET /api/internal/org/billing": () => Response.json(state),
        "POST /api/internal/org/billing/change-plan": async (request: Request) => {
          const body = (await request.json()) as { plan: string };
          state = {
            ...starterBilling,
            plan: { ...starterBilling.plan, plan: body.plan, plan_name: "Growth" },
            subscription: { ...starterBilling.subscription, plan: body.plan },
          };
          return Response.json(state);
        },
      }),
    );
    await renderRoute("/o/acme/billing");
    expect(await screen.findByText(/Renews on/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Your plan" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Buy 1,000 pages for $20" })).toBeEnabled();

    await userEvent.click(screen.getByRole("button", { name: "Upgrade to Growth" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent(/applies now/);
    await userEvent.click(within(dialog).getByRole("button", { name: "Upgrade now" }));
    expect(await screen.findByText("Growth plan")).toBeInTheDocument();
    expect(api.find("POST", "/api/internal/org/billing/change-plan")).toHaveLength(1);

    await userEvent.click(screen.getByRole("button", { name: "Downgrade to Starter" }));
    expect(await screen.findByRole("dialog")).toHaveTextContent(/starts at the next renewal/);
  });

  it("shows a scheduled downgrade and a cancellation that can be undone", async () => {
    mockApi(
      billingRoutes({
        ...starterBilling,
        subscription: {
          ...starterBilling.subscription,
          scheduled_plan: "starter",
          plan: "growth",
          cancel_at_period_end: true,
        },
        plan: { ...starterBilling.plan, plan: "growth", plan_name: "Growth" },
        "POST /api/internal/org/billing/resume": starterBilling,
      }),
    );
    await renderRoute("/o/acme/billing");
    expect(
      await screen.findByText(/Changes to the Starter plan at the next renewal/),
    ).toBeInTheDocument();
    expect(screen.getByText(/returns to the Free plan/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Keep my plan" })).toBeInTheDocument();
  });

  it("is in the navigation only with billing, for those who may read it", async () => {
    mockApi(billingRoutes(freeBilling));
    await renderRoute("/o/acme");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(await within(nav).findByRole("link", { name: "Billing" })).toBeInTheDocument();

    mockApi(signedInRoutes());
    await renderRoute("/o/acme");
    const plain = await screen.findAllByRole("navigation", { name: "Main" });
    expect(
      within(plain.at(-1) ?? document.body).queryByRole("link", { name: "Billing" }),
    ).toBeNull();

    mockApi(
      billingRoutes(freeBilling, {
        "GET /api/internal/org": { ...acme, permissions: REVIEWER_PERMISSIONS, plan: freePlan },
      }),
    );
    await renderRoute("/o/acme");
    const reviewer = await screen.findAllByRole("navigation", { name: "Main" });
    expect(
      within(reviewer.at(-1) ?? document.body).queryByRole("link", { name: "Billing" }),
    ).toBeNull();
  });
});

describe("plan limits in the dashboard", () => {
  it("links an upload refused for credits to Billing", async () => {
    recordUploads();
    mockApi(
      billingRoutes(freeBilling, {
        "GET /api/internal/templates": templates,
        "POST /api/internal/extractions": apiError(
          "insufficient_credits",
          "Not enough page credits for this document.",
          402,
        ),
      }),
    );
    await renderRoute("/o/acme/upload");
    const input = await screen.findByLabelText("Files to upload");
    await userEvent.upload(input, new File(["%PDF-1.7"], "big.pdf", { type: "application/pdf" }));
    expect(
      await screen.findByText("Not enough page credits for this document."),
    ).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "Buy pages or upgrade" })).toHaveAttribute(
      "href",
      "/o/acme/billing",
    );
    vi.unstubAllGlobals();
  });

  it("disables what the Free plan doesn't include", async () => {
    mockApi(
      billingRoutes(freeBilling, {
        "GET /api/internal/org/templates": [],
        "GET /api/internal/org/webhooks": [],
      }),
    );
    await renderRoute("/o/acme/templates");
    expect(await screen.findByRole("button", { name: "New template" })).toBeDisabled();
    expect(screen.getByText(/Custom templates come with paid plans/)).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "See plans" })).toHaveAttribute(
      "href",
      "/o/acme/billing",
    );

    await renderRoute("/o/acme/webhooks");
    expect(await screen.findByText(/Webhooks come with paid plans/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Add endpoint" }).at(-1)).toBeDisabled();
  });
});
