import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { templates } from "./fixtures";
import { acme, mockApi, renderRoute, REVIEWER_PERMISSIONS, signedInRoutes, user } from "./render";

const key = {
  id: "key_01J00000000000000000000001",
  name: "ERP",
  mode: "live",
  prefix: "dx_live_ab12",
  scopes: ["extractions:write", "extractions:read", "templates:read"],
  created_at: "2026-09-28T10:00:00Z",
  created_by: "Ada Lovelace",
  last_used_at: null,
  revoked_at: null,
};

const endpoint = {
  id: "whk_01J00000000000000000000001",
  url: "https://erp.example.com/hooks",
  description: "ERP",
  events: [
    "extraction.completed",
    "extraction.needs_review",
    "extraction.failed",
    "extraction.approved",
  ],
  enabled: true,
  is_default: true,
  consecutive_failures: 0,
  disabled_at: null,
  disabled_reason: null,
  previous_secret_expires_at: null,
  created_at: "2026-09-28T10:00:00Z",
  updated_at: "2026-09-28T10:00:00Z",
};

const delivery = {
  id: "whd_01J00000000000000000000001",
  endpoint_id: endpoint.id,
  extraction_id: "ext_01J00000000000000000000001",
  kind: "endpoint",
  url: endpoint.url,
  event: "extraction.completed",
  event_id: "evt_01J00000000000000000000001",
  status: "failed",
  attempts: 6,
  next_attempt_at: null,
  last_attempt_at: "2026-09-28T16:00:00Z",
  last_status_code: 500,
  last_error: "HTTP 500",
  response_ms: 120,
  resend_of: null,
  created_at: "2026-09-28T10:00:00Z",
  delivered_at: null,
};

describe("API keys", () => {
  it("creates a key, shows it once and revokes one", async () => {
    let keys: Record<string, unknown>[] = [key];
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/api-keys": () => Response.json(keys),
        "POST /api/internal/org/api-keys": () => {
          const created = {
            ...key,
            id: "key_new",
            name: "CI",
            mode: "test",
            prefix: "dx_test_zz99",
            scopes: ["extractions:read"],
          };
          keys = [created, ...keys];
          return Response.json(
            { ...created, key: "dx_test_zz99secretsecretsecretsecret" },
            { status: 201 },
          );
        },
        [`DELETE /api/internal/org/api-keys/${key.id}`]: () => {
          keys = keys.map((item) =>
            item.id === key.id ? { ...item, revoked_at: "2026-09-29T10:00:00Z" } : item,
          );
          return Response.json({ status: "ok" });
        },
      }),
    );
    await renderRoute("/o/acme/api-keys");
    expect(await screen.findByText("dx_live_ab12…")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Create key" }));
    const dialog = await screen.findByRole("dialog", { name: "Create an API key" });
    await userEvent.type(within(dialog).getByLabelText("Name"), "CI");
    await userEvent.click(within(dialog).getByLabelText("Test"));
    await userEvent.click(within(dialog).getByRole("checkbox", { name: /extractions:write/ }));
    await userEvent.click(within(dialog).getByRole("checkbox", { name: /templates:read/ }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Create key" }));
    expect(await screen.findByLabelText("New API key")).toHaveTextContent(
      "dx_test_zz99secretsecretsecretsecret",
    );
    expect(await api.find("POST", "/api/internal/org/api-keys")[0]?.json()).toEqual({
      name: "CI",
      mode: "test",
      scopes: ["extractions:read"],
    });
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByText("dx_test_zz99secretsecretsecretsecret")).not.toBeInTheDocument();

    const row = (await screen.findByText("dx_live_ab12…")).closest("tr") as HTMLElement;
    await userEvent.click(within(row).getByRole("button", { name: "Revoke" }));
    const confirm = await screen.findByRole("dialog", { name: "Revoke API key" });
    await userEvent.click(within(confirm).getByRole("button", { name: "Revoke" }));
    expect(await screen.findByText(/^Revoked/)).toBeInTheDocument();
  });
});

describe("webhooks", () => {
  it("adds an endpoint and shows its secret, rotates it and sends a test event", async () => {
    let endpoints: (typeof endpoint)[] = [];
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/webhooks": () => Response.json(endpoints),
        "POST /api/internal/org/webhooks": () => {
          endpoints = [endpoint];
          return Response.json({ ...endpoint, secret: "whsec_first" }, { status: 201 });
        },
        [`POST /api/internal/org/webhooks/${endpoint.id}/rotate-secret`]: {
          secret: "whsec_second",
          previous_secret_expires_at: "2026-09-29T10:00:00Z",
        },
        [`POST /api/internal/org/webhooks/${endpoint.id}/test`]: Response.json(
          { ...delivery, kind: "test", event: "webhook.test", status: "pending" },
          { status: 202 },
        ),
        "GET /api/internal/org/webhooks/deliveries": {
          data: [],
          has_more: false,
          next_cursor: null,
        },
      }),
    );
    await renderRoute("/o/acme/webhooks");
    expect(await screen.findByText(/No endpoints yet/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add endpoint" }));
    const dialog = await screen.findByRole("dialog", { name: "Add an endpoint" });
    await userEvent.type(within(dialog).getByLabelText("URL"), endpoint.url);
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "extraction.approved" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Add endpoint" }));
    expect(await screen.findByLabelText("Signing secret")).toHaveTextContent("whsec_first");
    expect(await api.find("POST", "/api/internal/org/webhooks")[0]?.json()).toEqual({
      url: endpoint.url,
      description: null,
      events: ["extraction.completed", "extraction.needs_review", "extraction.failed"],
    });
    await userEvent.click(screen.getByRole("button", { name: "Done" }));

    expect(await screen.findByText("Default")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Rotate secret" }));
    const confirm = await screen.findByRole("dialog", { name: "Rotate signing secret" });
    await userEvent.click(within(confirm).getByRole("button", { name: "Rotate" }));
    expect(await screen.findByLabelText("Signing secret")).toHaveTextContent("whsec_second");

    await userEvent.click(screen.getByRole("button", { name: "Send test event" }));
    expect(await screen.findByText(/Test event queued/)).toBeInTheDocument();
  });

  it("shows the delivery log with the response and resends", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/webhooks": [endpoint],
        "GET /api/internal/org/webhooks/deliveries": {
          data: [delivery],
          has_more: false,
          next_cursor: null,
        },
        [`GET /api/internal/org/webhooks/deliveries/${delivery.id}`]: {
          ...delivery,
          payload: { id: "evt_01J00000000000000000000001", type: "extraction.completed" },
          response_snippet: "upstream exploded",
        },
        [`POST /api/internal/org/webhooks/deliveries/${delivery.id}/resend`]: Response.json(
          { ...delivery, id: "whd_new", status: "pending", attempts: 0 },
          { status: 202 },
        ),
      }),
    );
    await renderRoute("/o/acme/webhooks");
    await userEvent.click(await screen.findByRole("tab", { name: "Delivery log" }));
    await userEvent.click(await screen.findByRole("button", { name: "extraction.completed" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("upstream exploded")).toBeInTheDocument();
    expect(within(dialog).getByText(/Response \(HTTP 500\) in 120 ms/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Resend" }));
    expect(await within(dialog).findByText(/Sent again/)).toBeInTheDocument();
    expect(
      api.find("POST", `/api/internal/org/webhooks/deliveries/${delivery.id}/resend`),
    ).toHaveLength(1);
  });
});

describe("settings", () => {
  const settings = {
    processing: {
      default_template: "invoice",
      review_mode: "auto",
      escalation: true,
      classify_fallback: "default_template",
      classify_templates: null as string[] | null,
    },
    retention: { days: 30, default_days: 30, max_days: 3650, allow_forever: true },
  };

  it("saves processing settings and retention", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/settings": settings,
        "GET /api/internal/templates": templates,
        "PATCH /api/internal/org/settings": async (request: Request) => {
          const body = (await request.json()) as { retention_days?: number | null };
          return Response.json(
            "retention_days" in body
              ? {
                  ...settings,
                  retention: { ...settings.retention, days: body.retention_days ?? null },
                }
              : { ...settings, processing: { ...settings.processing, review_mode: "always" } },
          );
        },
      }),
    );
    await renderRoute("/o/acme/settings?tab=processing");
    await screen.findByRole("option", { name: "Receipt" });
    await userEvent.selectOptions(screen.getByLabelText("Review"), "always");
    await userEvent.click(screen.getByRole("checkbox", { name: /Escalate to stronger models/ }));
    await userEvent.click(screen.getAllByRole("button", { name: "Save" })[0] as HTMLElement);
    await waitFor(() => {
      expect(api.find("PATCH", "/api/internal/org/settings")).toHaveLength(1);
    });
    expect(await api.find("PATCH", "/api/internal/org/settings")[0]?.json()).toEqual({
      processing: {
        default_template: "invoice",
        review_mode: "always",
        escalation: false,
        classify_fallback: "default_template",
        classify_templates: null,
      },
    });

    await userEvent.click(screen.getByRole("checkbox", { name: "Keep documents forever" }));
    await userEvent.click(screen.getAllByRole("button", { name: "Save" })[1] as HTMLElement);
    await waitFor(() => {
      expect(api.find("PATCH", "/api/internal/org/settings")).toHaveLength(2);
    });
    expect(await api.find("PATCH", "/api/internal/org/settings")[1]?.json()).toEqual({
      retention_days: null,
    });
  });

  it("limits automatic classification to chosen templates", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/settings": settings,
        "GET /api/internal/templates": templates,
        "PATCH /api/internal/org/settings": settings,
      }),
    );
    await renderRoute("/o/acme/settings?tab=processing");
    await screen.findByRole("option", { name: "Receipt" });
    expect(screen.getByRole("radio", { name: "Every published template" })).toBeChecked();
    await userEvent.click(screen.getByRole("radio", { name: "Only these templates" }));
    const candidates = screen.getByRole("group", { name: "Classification candidates" });
    await userEvent.click(within(candidates).getByRole("checkbox", { name: /Receipt/ }));
    await userEvent.click(screen.getAllByRole("button", { name: "Save" })[0] as HTMLElement);
    await waitFor(() => {
      expect(api.find("PATCH", "/api/internal/org/settings")).toHaveLength(1);
    });
    const body = (await api.find("PATCH", "/api/internal/org/settings")[0]?.json()) as {
      processing: { classify_templates: string[] };
    };
    expect(body.processing.classify_templates).toEqual(
      templates.map((template) => template.key).filter((key) => key !== "receipt"),
    );
  });

  it("lets a reviewer see members but not change settings", async () => {
    mockApi(
      signedInRoutes({
        "GET /api/internal/org": { ...acme, role: "reviewer", permissions: REVIEWER_PERMISSIONS },
        "GET /api/internal/org/settings": settings,
        "GET /api/internal/templates": templates,
        "GET /api/internal/org/members": [
          {
            id: "mem_1",
            user: { id: user.id, email: user.email, name: user.name },
            role: "reviewer",
            joined_at: "2026-09-28T10:00:00Z",
          },
          {
            id: "mem_2",
            user: { id: "usr_other", email: "grace@example.com", name: "Grace" },
            role: "owner",
            joined_at: "2026-09-27T10:00:00Z",
          },
        ],
      }),
    );
    await renderRoute("/o/acme/settings?tab=members");
    expect(await screen.findByText("grace@example.com")).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: /Role of/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Leave" })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: "Audit log" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("tab", { name: "Processing" }));
    expect(await screen.findByLabelText("Review")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
  });

  it("invites a member and changes a role", async () => {
    const api = mockApi(
      signedInRoutes({
        "GET /api/internal/org/members": [
          {
            id: "mem_1",
            user: { id: user.id, email: user.email, name: user.name },
            role: "owner",
            joined_at: "2026-09-28T10:00:00Z",
          },
          {
            id: "mem_2",
            user: { id: "usr_other", email: "grace@example.com", name: "Grace" },
            role: "reviewer",
            joined_at: "2026-09-27T10:00:00Z",
          },
        ],
        "GET /api/internal/org/invitations": [],
        "POST /api/internal/org/invitations": Response.json(
          {
            id: "inv_1",
            email: "new@example.com",
            role: "developer",
            invited_by: null,
            created_at: "2026-09-28T10:00:00Z",
            expires_at: "2026-10-05T10:00:00Z",
            expired: false,
          },
          { status: 201 },
        ),
        "PATCH /api/internal/org/members/mem_2": {
          id: "mem_2",
          user: { id: "usr_other", email: "grace@example.com", name: "Grace" },
          role: "admin",
          joined_at: "2026-09-27T10:00:00Z",
        },
      }),
    );
    await renderRoute("/o/acme/settings?tab=members");
    await userEvent.selectOptions(
      await screen.findByRole("combobox", { name: "Role of grace@example.com" }),
      "admin",
    );
    await waitFor(() => {
      expect(api.find("PATCH", "/api/internal/org/members/mem_2")).toHaveLength(1);
    });
    expect(await api.find("PATCH", "/api/internal/org/members/mem_2")[0]?.json()).toEqual({
      role: "admin",
      custom_role_id: null,
    });
    await userEvent.type(screen.getByLabelText("Email"), "new@example.com");
    await userEvent.selectOptions(screen.getByLabelText("Role"), "developer");
    await userEvent.click(screen.getByRole("button", { name: "Invite" }));
    expect(await screen.findByText("Invitation sent.")).toBeInTheDocument();
    expect(await api.find("POST", "/api/internal/org/invitations")[0]?.json()).toEqual({
      email: "new@example.com",
      role: "developer",
      custom_role_id: null,
    });
  });
});
